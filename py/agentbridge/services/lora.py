"""LoRA：列表 / 查看栈 / 改栈 / 重建原生链。

两种后端：

| backend        | 做法 | 何时用 |
|----------------|------|--------|
| `manager`/`auto` | 改 LoraManager 节点的 `loras` 数组 | 工作流里有 LoraManager |
| `chain`          | 删掉 LoRA 节点，按栈生成原生加载器链 | 不想依赖自定义节点 |

列表有两个来源：ComfyUI-Lora-Manager 的 HTTP API（有封面/标签/收藏），
或直接扫 `models/loras`。两边都统一成 `name`（纯文件名，不带扩展名）+
`rel`（子目录\\文件.safetensors），方便跨后端切换。
"""

from __future__ import annotations

import copy
import os
import json
import re
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path

from .. import config, registry
from ..output import CliError, E_BAD_PARAM, E_NOT_FOUND, E_WF_INVALID, emit_ok

LORA_EXT = {".safetensors", ".ckpt", ".pt", ".bin"}


def register(sub, root):
    p = sub.add_parser("lora", help="LoRA：list / stack / set")
    sp = p.add_subparsers(dest="lora_action", required=True)

    a = sp.add_parser("list", help="列出 models/loras 下的 LoRA")
    a.add_argument("--grep")
    a.add_argument("--dir", action="store_true", help="只看目录（例：'MOSS Image'）")
    a.add_argument("--with-meta", action="store_true", help="带上 .metadata.json 的底模/标签")
    a.add_argument("--source", default="auto", choices=["auto", "manager", "fs"],
                   help="auto=装了 LoraManager 就用它；manager=强制用它；fs=强制扫文件")
    a.set_defaults(handler=run_list)

    b = sp.add_parser("stack", help="查看某个工作流当前的 LoRA 栈")
    b.add_argument("wf")
    b.set_defaults(handler=run_stack)

    c = sp.add_parser("set", help="改工作流的默认 LoRA 栈（写 workflows/<id>.json）")
    c.add_argument("wf")
    c.add_argument("--backend", choices=["manager", "chain", "auto"],
                   help="manager=改 LoraManager；chain=重建原生链；auto=自动判断")
    g = c.add_mutually_exclusive_group(required=False)
    g.add_argument("--stack", help='整栈替换，例："a:0.8,b:0.5"')
    g.add_argument("--add", action="append", metavar="NAME[:S]", help="加一个（同名会覆盖权重）")
    g.add_argument("--rm", action="append", metavar="NAME", help="删一个")
    g.add_argument("--clear", action="store_true", help="清空栈")
    c.set_defaults(handler=run_set)


# ---------- internal ----------

def _lora_root() -> Path:
    root = config.lora_dir()
    if not root:
        raise CliError(
            E_NOT_FOUND,
            "没有配置 LoRA 目录",
            hint="在 config.json 填 comfy_dir（会派生出 models/loras），或直接填 comfy_lora_dir。",
        )
    if not root.exists():
        raise CliError(E_NOT_FOUND, f"LoRA 目录不存在：{root}", hint="检查 config.json 的 comfy_lora_dir。")
    return root


def trigger_words(meta):
    """Accept Manager and Civitai spellings without interpreting prompt syntax."""
    if not isinstance(meta, dict):
        return []
    civitai = meta.get('civitai')
    raw = (meta.get('trained_words') or meta.get('trainedWords') or meta.get('trigger_words') or meta.get('triggerWords')
           or (civitai.get('trainedWords') if isinstance(civitai, dict) else None))
    result, seen = [], set()
    for line in raw if isinstance(raw, list) else [raw]:
        if not isinstance(line, str):
            continue
        for word in re.split(r'[,，\r\n]', line):
            word = word.strip()
            key = re.sub(r'[\s_]+', ' ', word).strip().lower()
            if key and key not in seen and len(word) <= 256 and word.isprintable():
                seen.add(key)
                result.append(word)
                if len(result) == 128:
                    return result
    return result


META_SUFFIXES = ('.metadata.json', '.civitai.info', '.json')


def metadata_files(p: Path, *, suffixes=None, strict=False):
    for suffix in META_SUFFIXES if suffixes is None else suffixes:
        mp = p.with_suffix(suffix)
        try:
            if mp.stat().st_size > 4*1024*1024 or not mp.is_file() or mp.resolve().parent != p.parent.resolve():
                continue
            meta = json.loads(mp.read_text(encoding='utf-8-sig'))
        except OSError as exc:
            if strict and (suffixes is not None or not isinstance(exc, FileNotFoundError)):
                raise
            continue
        except (ValueError, RecursionError, RuntimeError):
            continue
        if isinstance(meta, dict):
            yield suffix, meta


def _read_meta(p: Path, *, suffixes=META_SUFFIXES, strict=False) -> dict:
    result = dict(model_name=None, base_model=None, tags=[], trigger_words=[])
    for _, meta in metadata_files(p, suffixes=suffixes, strict=strict):
        civ = meta.get('civitai') if isinstance(meta.get('civitai'), dict) else meta
        model = civ.get('model') if isinstance(civ.get('model'), dict) else {}
        result['model_name'] = result['model_name'] or meta.get('model_name') or model.get('name')
        result['base_model'] = result['base_model'] or meta.get('base_model') or civ.get('baseModel')
        result['tags'] = result['tags'] or meta.get('tags') or model.get('tags') or []
        result['trigger_words'] = result['trigger_words'] or trigger_words(meta)
        if 'model_id' not in result and type(civ.get('modelId')) is int and 0 < civ['modelId'] < 2**53:
            result['model_id'] = civ['modelId']
            if type(civ.get('id')) is int and 0 < civ['id'] < 2**53:
                result['version_id'] = civ['id']
        if result['trigger_words'] and result['base_model'] and result.get('model_id'):
            break
    return result


LM_PREFIX = "/api/lm"


def manager_available() -> bool:
    """ComfyUI 里是否装了 LoraManager（看它有没有 /api/lm/loras/list）。"""
    from ..comfy import ComfyClient

    try:
        r = ComfyClient(timeout=4).get(f"{LM_PREFIX}/loras/list", page=1, page_size=1)
        return isinstance(r, dict) and "items" in r
    except Exception:
        return False


def lora_stem(name: str) -> str:
    """Manager 的 file_name 常常已去扩展名，保留版本号中的点。"""
    base = name.replace('\\', '/').rsplit('/', 1)[-1]
    return base.rsplit('.', 1)[0] if base.lower().endswith(tuple(LORA_EXT)) else base


def manager_loras(page: int = 1, size: int = 500, search: str | None = None) -> dict:
    """翻页拉全 LoraManager 的列表（它的 page_size 上限是 100）。"""
    from ..comfy import ComfyClient

    client = ComfyClient(timeout=20)
    params = {"page": max(1, int(page)), "page_size": min(max(1, int(size)), 100)}
    if search:
        params["search"] = search
    raw_items: list = []
    total = 0
    guard = 0
    while True:
        guard += 1
        r = client.get(f"{LM_PREFIX}/loras/list", **params) or {}
        raw_items.extend(r.get("items") or [])
        total = r.get("total") or len(raw_items)
        pages = r.get("total_pages") or 1
        if params["page"] >= pages or guard >= 30:
            break
        params["page"] += 1

    items = []
    for it in raw_items:
        folder = str(it.get("folder") or "").replace("/", "\\")
        fname = it.get("file_name") or ""
        stem = lora_stem(fname)
        items.append(
            {
                # name 统一成 stem（不带扩展名），和文件扫描后端保持一致
                "name": stem,
                "file": fname,
                "rel": (folder + "\\" + fname) if folder else fname,
                "dir": folder,
                "size": it.get("file_size"),
                "model_name": it.get("model_name"),
                "base_model": it.get("base_model"),
                "tags": it.get("tags") or [],
                "preview": it.get("preview_url"),
                "trigger_words": trigger_words(it),
                "note": str(it.get("notes") or "")[:2048],
                "favorite": bool(it.get("favorite")),
                "usage": it.get("usage_count"),
                "file_path": it.get("file_path"),
                "source": "lora-manager",
            }
        )
    return {"total": total or len(items), "items": items}


def manager_enabled() -> bool:
    raw = config.load().get("lora_manager", "auto")
    if raw is False:
        return False
    if raw is True:
        return True
    return manager_available()


def scan_loras(with_meta: bool = False, source: str = "auto") -> list[dict]:
    if source == "manager":
        if not manager_available():
            raise CliError("lora_manager_unavailable", "没检测到 ComfyUI-Lora-Manager")
        return manager_loras()["items"]

    managed = None
    if source == "auto" and config.load().get("lora_manager") is not False:
        try:
            if manager_available():
                managed = manager_loras()["items"]
        except Exception:
            # A missing or stale Manager must not hide local files.
            pass
    try:
        root = _lora_root()
    except CliError:
        if managed is not None:
            return managed
        raise
    items = []
    for p in sorted(root.rglob("*")):
        if not p.is_file() or p.suffix.lower() not in LORA_EXT:
            continue
        rel_path = p.relative_to(root)
        item = {
            "name": p.stem,
            "file": p.name,
            "rel": str(rel_path).replace("/", "\\"),
            "dir": str(rel_path.parent).replace("\\", "/") if str(rel_path.parent) != "." else "",
            "size": p.stat().st_size,
            "path": str(p),
        }
        if with_meta:
            item.update(_read_meta(p))
        items.append(item)
    if not managed:
        return items

    # Match paths, not stems: separate folders can contain the same filename.
    def key(row):
        return os.path.normcase(str(row["rel"]).replace("\\", "/"))

    local = {key(row): row for row in items}
    for row in managed:
        path = key(row)
        match = local.get(path)
        if match is None and not path.endswith(tuple(LORA_EXT)):
            match = local.get(path + ".safetensors")
        if match is None:
            local.setdefault(path, row)  # Manager may index additional roots.
        else:
            match.update({k: v for k, v in row.items()
                          if k not in ("rel", "file", "name", "dir", "size") and v is not None
                          and (k != 'trigger_words' or v)})
    return list(local.values())


def _lora_field(spec: dict) -> dict:
    for f in spec.get("fields", []):
        if f.get("type") == "loras":
            return f
    if spec.get("lora_backend") == "chain":
        return {"key": "lora_stack", "type": "loras", "node": "", "input": ""}
    raise CliError(
        E_WF_INVALID,
        f"工作流 {spec['id']} 没有 loras 字段",
        hint="在 workflows/<id>.json 的 fields 里加一个 type=loras、input=loras 的字段。",
    )


def current_stack(spec: dict) -> tuple[list[dict], str]:
    """当前栈：defaults 优先，其次从 graph 读。"""
    defaults = spec.get("defaults") or {}
    if "lora_stack" in defaults:
        return registry.parse_lora_specs(defaults["lora_stack"]), "defaults"

    f = _lora_field(spec)
    if not f.get("node"):
        return [], "chain（空栈）"
    graph = registry.load_graph(spec)
    node = graph.get(str(f["node"])) or {}
    raw = (node.get("inputs") or {}).get(f["input"])
    return registry.parse_lora_specs(raw), "graph"


# ---------- commands ----------

def run_list(args) -> int:
    items = scan_loras(with_meta=args.with_meta, source=args.source)
    if args.dir:
        items = [i for i in items if i["dir"].lower() == args.dir.lower()]
    if args.grep:
        g = args.grep.lower()
        items = [
            i
            for i in items
            if g in i["name"].lower()
            or g in i["rel"].lower()
            or g in str(i.get("model_name") or "").lower()
            or any(g in str(t).lower() for t in (i.get("tags") or []))
        ]

    names = [i["name"] for i in items]
    dups = sorted({n for n in names if names.count(n) > 1})

    if args.with_meta:
        human = "\n".join(
            f"{i['name']:<50} {i.get('base_model') or '':<12} tags={','.join(i.get('tags') or []) or '-'}"
            for i in items[:60]
        )
    else:
        human = "\n".join(f"{i['name']:<55} {i['dir']}" for i in items[:80])
    if len(items) > (60 if args.with_meta else 80):
        human += f"\n... 还有 {len(items) - (60 if args.with_meta else 80)} 个"
    if dups:
        human += f"\n⚠ 有重名（{dups}），要用 rel 指定具体文件。"

    emit_ok(
        {"count": len(items), "duplicates": dups, "items": items},
        human=human or "（没有匹配的 LoRA）",
        as_json=not args.human,
    )
    return 0


def run_stack(args) -> int:
    spec = registry.get(args.wf)
    entries, source = current_stack(spec)
    items = [
        {"name": e.get("name"), "strength": e.get("strength"), "clip": e.get("clipStrength"), "active": e.get("active", True)}
        for e in entries
    ]
    human = "\n".join(
        f"{'✓' if i['active'] else '✗'} {str(i['name']):<55} {i['strength']}"
        for i in items
    ) or "（空栈）"
    human += "\n\n后端：" + (spec.get("lora_backend") or "auto")
    human += f"\n来源：{source}（defaults 优先；要改就用 lora set）"
    emit_ok(
        {"workflow": spec["id"], "backend": spec.get("lora_backend") or "auto", "source": source, "count": len(items), "items": items},
        human=human,
        as_json=not args.human,
    )
    return 0


def set_stack(workflow: str, entries: list[dict], backend: str | None = None) -> dict:
    """持久改某工作流的 LoRA 栈 / 后端（走 workflow_store 事务写）。"""
    from .. import registry

    spec = registry.get(workflow)

    def mutate(data: dict) -> None:
        if backend is not None:
            if backend == "auto":
                data.pop("lora_backend", None)
            else:
                data["lora_backend"] = backend
        if backend is None or backend == "chain":
            data.setdefault("defaults", {})["lora_stack"] = registry.dump_lora_specs(entries)

    registry.update_spec_file(workflow, mutate)
    return {
        "workflow": workflow,
        "count": len(entries),
        "backend": backend or spec.get("lora_backend") or "auto",
        "written": str(registry.get_wf_file(workflow) or ""),
    }


def run_set(args) -> int:
    spec = registry.get(args.wf)
    if not any([args.clear, args.stack is not None, args.add, args.rm, args.backend]):
        raise CliError(E_BAD_PARAM, "至少给一个操作：--stack / --add / --rm / --clear / --backend")

    if args.backend:
        entries, _src = current_stack(spec)
        res = set_stack(spec["id"], entries, backend=args.backend)
        backend = res["backend"]
        note = "（auto：有 LoraManager 就改它，没有就重建链）" if backend == "auto" else ""
        emit_ok(
            {"workflow": spec["id"], "lora_backend": backend},
            human=f"{spec['id']} 的 LoRA 后端 = {backend}{note}",
            as_json=not args.human,
        )
        return 0

    _lora_field(spec)
    entries, source = current_stack(spec)

    def key(e):
        return str(e.get("name", "")).strip().lower()

    if args.clear:
        entries = []
    elif args.stack is not None:
        entries = registry.parse_lora_specs(args.stack)
    elif args.add:
        incoming = registry.parse_lora_specs(list(args.add))
        existing = {key(e) for e in entries}
        for e in incoming:
            if key(e) in existing:
                entries = [e if key(x) == key(e) else x for x in entries]
            else:
                entries.append(e)
    elif args.rm:
        drop = {str(x).strip().lower() for x in args.rm}
        entries = [e for e in entries if key(e) not in drop]

    res = set_stack(spec["id"], entries)

    emit_ok(
        {
            "workflow": spec["id"],
            "count": len(entries),
            "stack": [f"{e['name']}:{e['strength']}" for e in entries if e.get("active", True)],
            "written": res["written"],
            "note": "本次临时改栈用 run-wait --lora；持久改栈就是现在这个。",
        },
        human=f"{spec['id']} 现有 {len(entries)} 个 LoRA：\n"
        + "\n".join(f"  {e['name']}:{e['strength']}" for e in entries if e.get("active", True)),
        as_json=not args.human,
    )
    return 0


# ---------- chain backend ----------

LORA_NODE_TYPES = ("LoraLoader", "LoraLoaderModelOnly", "Lora Loader (LoraManager)")
CHAIN_PREFIX = "ab_lora_"
LORA_EXTS = (".safetensors", ".ckpt", ".pt", ".bin")
_batch_indices = ContextVar('lora_batch_indices', default=None)


@contextmanager
def batch_index():
    """One synchronous batch of dry builds. A later submit must scan again."""
    token = _batch_indices.set({})
    try:
        yield
    finally:
        _batch_indices.reset(token)


def _lora_index() -> dict[str, str]:
    """stem / rel / 文件名 → `<子目录>\\<文件>.safetensors`。"""
    root = config.lora_dir()
    batch = _batch_indices.get()
    if batch is not None and root in batch:
        return batch[root]
    idx: dict[str, str] = {}
    if not root or not root.exists():
        return idx
    for p in root.rglob("*"):
        if not p.is_file() or p.suffix.lower() not in LORA_EXTS:
            continue
        rel = str(p.relative_to(root)).replace("/", "\\")
        idx[p.stem] = rel
        idx[rel] = rel
        idx[rel.rsplit("\\", 1)[-1]] = rel
    if batch is not None:
        batch[root] = idx
    return idx


def _norm_lora(raw: str) -> str:
    return str(raw or "").replace("\\", "/").strip()


def lora_key(name: str) -> str:
    path = _norm_lora(name)
    return path.rsplit('.', 1)[0] if path.lower().endswith(LORA_EXTS) else path


def relative_lora(path: str) -> bool:
    return (isinstance(path, str) and ':' not in path and path.isprintable()
            and all(part not in ('', '.', '..') for part in _norm_lora(path).split('/')))


class LoraIndex:
    """Prefer a complete Manager path. Relocated files need a unique filename."""
    def __init__(self, files):
        self.files = list(dict.fromkeys(_norm_lora(p) for p in files if relative_lora(p)))
        self.paths = {}
        self.names = {}
        for path in self.files:
            key = lora_key(path).lower()
            self.paths.setdefault(key, []).append(path)
            self.names.setdefault(key.rsplit('/', 1)[-1], []).append(path)

    def matches(self, name):
        if not relative_lora(name):
            return []
        path = _norm_lora(name).lower()
        key = lora_key(path)
        if '/' in key:
            for prefix in ('', 'models/loras/', 'loras/'):
                if not key.startswith(prefix):
                    continue
                paths = self.paths.get(key[len(prefix):])
                if paths:
                    exact = [p for p in paths if p.lower() == path[len(prefix):]]
                    return exact or paths
        return self.names.get(key.rsplit('/', 1)[-1], [])


def manager_inventory(client):
    try:
        files = client.get('/models/loras')
    except CliError as exc:
        raise CliError(exc.code, '当前实例 LoRA 清单未核实，请检查连接后刷新') from exc
    if not (isinstance(files, list) and files and all(map(relative_lora, files))):
        raise CliError('bad_param', '当前实例 LoRA 清单未核实，请确认扫描完成后刷新')
    return LoraIndex(files)


def resolve_manager_rows(rows, index):
    result = dict(missing=[], ambiguous=[], unverified=[], remapped={})
    for i, row in enumerate(rows):
        if not row.get('active', True):
            continue
        if index is None:
            result['unverified'].append(i)
            continue
        name = row['name']
        matches = index.matches(name)
        if not matches:
            result['missing'].append(i)
        elif len(matches) > 1:
            result['ambiguous'].append(i)
        else:
            key = lora_key(name)
            path = matches[0]
            # Keep unambiguous bare names and the Manager's optional extension.
            has_ext = name.strip().lower().endswith(LORA_EXTS)
            target = path if has_ext else lora_key(path)
            if key == lora_stem(path) and '/' not in key:
                target = target.rsplit('/', 1)[-1]
            if name.replace('\\', '/') != target:
                result['remapped'][i] = target
    return result


def check_managers(graph, client, available=None, *, remap=None):
    """Verify every active Manager entry against one fresh inventory per submission batch."""
    for key, node in graph.items():
        if node['class_type'] not in registry.MANAGER_STACKS:
            continue
        inputs = node['inputs']
        value = inputs.get('loras')
        if not isinstance(value, dict) or not value.get('__value__'):
            continue
        rows = registry.parse_lora_specs(value)
        if not any(row['active'] for row in rows):
            continue
        if available is None:
            available = manager_inventory(client)
        result = resolve_manager_rows(rows, available)
        for issue, label, action in [('missing', '缺少', '请替换或停用'), ('ambiguous', '同名', '请选择完整相对路径')]:
            failed = result[issue]
            if failed:
                indexes = '、'.join(str(i + 1) for i in failed[:15])
                raise CliError('bad_param', f'管理器 #{key} {label} {len(failed)} 条 LoRA（第 {indexes} 行），{action}')
        if result['remapped']:
            if remap is None:
                raise CliError('bad_param', f'管理器 #{key} 的 LoRA 路径有变化，请重新选择完整相对路径')
            remap(inputs, rows, result['remapped'])
    return available


def resolve_lora_name(name: str, idx: dict[str, str] | None = None) -> str:
    """把纯 stem 解析成原生节点要求的 `<子目录>\\<文件名>.safetensors`。"""
    raw = str(name or "").strip()
    if not raw:
        return raw
    probe = raw.replace("/", "\\")
    table = idx if idx is not None else _lora_index()
    if probe in table:
        return table[probe]
    lowered = probe.lower()
    for ext in LORA_EXTS:
        if lowered.endswith(ext):
            probe = probe[: -len(ext)]
            break
    return table.get(probe) or table.get(probe.rsplit("\\", 1)[-1]) or raw


def rebuild_chain(graph: dict, entries: list[dict]) -> dict:
    """按拓扑重建整条 LoRA 链。

    · 只重建 `model` 边连成的链；manager / 原生 loader 都算链成员；
    · 过滤 inactive；每条链独立 `ab_lora_<chain>_<i>` 前缀；
    · `strength` / `clipStrength` 用 `is None` 判断，0.0 保留；
    · 二次重建时把已有 `ab_lora_*` 当成链成员重新生成，不会自我成环。
    """
    g = copy.deepcopy(graph)

    def link(v):
        if isinstance(v, (list, tuple)) and len(v) == 2 and isinstance(v[1], int):
            return [str(v[0]), int(v[1])]
        return None

    lora_ids = [nid for nid, n in g.items()
                if str(n.get("class_type") or "") in LORA_NODE_TYPES]
    if not lora_ids:
        return g
    idx = _lora_index()
    active = [e for e in entries if e.get("active", True)]

    prev: dict[str, str] = {}
    for lid in lora_ids:
        src = link((g[lid].get("inputs") or {}).get("model"))
        if src and src[0] in lora_ids:
            prev[lid] = src[0]
    nxt: dict[str, list[str]] = {}
    for lid, up in prev.items():
        nxt.setdefault(up, []).append(lid)

    visited: set[str] = set()
    chains: list[list[str]] = []
    for head in [l for l in lora_ids if l not in prev]:
        cur = head
        chain = []
        while cur and cur not in visited:
            visited.add(cur)
            chain.append(cur)
            candidates = [x for x in nxt.get(cur, []) if x not in visited]
            cur = candidates[0] if len(candidates) == 1 else None
        if chain:
            chains.append(chain)
    for lid in lora_ids:
        if lid not in visited:
            chains.append([lid])
            visited.add(lid)

    for ci, chain in enumerate(chains, 1):
        head = g[chain[0]]
        hins = head.get("inputs") or {}
        head_model = link(hins.get("model"))
        head_clip = link(hins.get("clip"))
        use_clip = any(link((g[l].get("inputs") or {}).get("clip")) for l in chain)

        consumers: list[tuple[str, str, int]] = []
        for nid, node in g.items():
            if nid in chain:
                continue
            for k, v in list((node.get("inputs") or {}).items()):
                src = link(v)
                if src and src[0] in chain:
                    if src[1] == 3 and node.get('class_type') == 'BridgeStudioStyleRecorder':
                        if node['inputs'].get('mode', 'auto') != 'auto':
                            raise CliError(E_WF_INVALID, '原生链没有 loaded_loras，请先将画风记录切到 auto')
                        del node['inputs'][k]
                        continue
                    consumers.append((nid, k, src[1]))

        for l in chain:
            g.pop(l, None)

        if not active:
            for nid, k, slot in consumers:
                if slot == 0:
                    g[nid]["inputs"][k] = head_model
                elif slot == 1 and use_clip:
                    g[nid]["inputs"][k] = head_clip
            continue

        prev_model = head_model
        prev_clip = head_clip
        new_ids: list[str] = []
        for i, e in enumerate(active, 1):
            nid = f"ab_lora_{ci}_{i}"
            strength = e.get("strength")
            strength = 1.0 if strength is None else float(strength)
            name = e.get("name")
            if idx and name:
                name = resolve_lora_name(name, idx)
            inputs = {"model": prev_model, "lora_name": name, "strength_model": strength}
            if use_clip:
                clip = e.get("clipStrength")
                if clip is None:
                    clip = e.get("strength")
                inputs["clip"] = prev_clip
                inputs["strength_clip"] = 1.0 if clip is None else float(clip)
            g[nid] = {
                "class_type": "LoraLoader" if use_clip else "LoraLoaderModelOnly",
                "inputs": inputs,
                "_meta": {"title": "ab_lora"},
            }
            new_ids.append(nid)
            prev_model = [nid, 0]
            if use_clip:
                prev_clip = [nid, 1]

        tail = new_ids[-1]
        for nid, k, slot in consumers:
            if slot == 0:
                g[nid]["inputs"][k] = [tail, 0]
            elif slot == 1 and use_clip:
                g[nid]["inputs"][k] = [tail, 1]
    return g


# Runtime-only fields. Compute targets from the registered graph, never from browser links.
STUDIO_PREFIX = "studio_loras_"


def _studio_slots(graph):
    def edge(value):
        if (isinstance(value, list) and len(value) == 2 and type(value[1]) is int
                and isinstance(value[0], (str, int)) and str(value[0]) in graph):
            return str(value[0]), value[1]

    def inputs(nid):
        return graph[nid].get("inputs") or {}

    def clip_inputs(sampler):
        seen, clips = set(), set()
        todo = [inputs(sampler).get(k) for k in ("positive", "negative", "conditioning")]
        while todo and len(seen) < 1024:
            ref = edge(todo.pop())
            if not ref or ref[0] in seen:
                continue
            nid = ref[0]
            seen.add(nid)
            for k, val in inputs(nid).items():
                if k == "clip" and edge(val):
                    clips.add((nid, k))
                elif k not in ("model", "vae", "image", "latent", "samples") and edge(val):
                    todo.append(val)
        return clips if not todo else None

    slots = []
    for nid, n in graph.items():
        ins = inputs(nid)
        if n.get('class_type') not in ('LoraLoader','LoraLoaderModelOnly'):
            continue
        if (not edge(ins.get('model')) or not isinstance(ins.get('lora_name'), str)
                or any(isinstance(ins.get(k), list) for k in ('strength_model','strength_clip'))):
            continue
        slots.append(dict(native=nid, model=ins['model'], clip=ins.get('clip'),
                          defaults=[dict(name=ins['lora_name'], strength=ins.get('strength_model',1),
                                         clipStrength=ins.get('strength_clip',ins.get('strength_model',1)), active=True)]))
    if slots:
        return slots[:64]
    groups = {}
    complete = True
    for nid, node in graph.items():
        data = inputs(nid)
        ref = edge(data.get('model'))
        if not ref or not (any(k in data for k in ('positive', 'conditioning')) or
                           node.get('class_type') in ('KSampler','KSamplerAdvanced','BasicGuider','CFGGuider')):
            continue
        if ref not in groups and len(groups) >= 64:
            complete = False
            continue
        g = groups.setdefault(ref, dict(model=data['model'], model_ports=[], clip_ports=set(), defaults=[]))
        g['model_ports'].append((nid, 'model'))
        if complete:
            ports = clip_inputs(nid)
            if ports is None:
                complete = False
            else:
                g['clip_ports'].update(ports)
    # A shared encoder would leak CLIP changes into other model branches.
    owners = {}
    for g in groups.values():
        for port in g['clip_ports']:
            owners[port] = owners.get(port, 0) + 1
    for g in groups.values():
        ports = g['clip_ports']
        refs = {edge(inputs(nid)[k]) for nid, k in ports}
        if complete and len(refs) == 1 and all(owners[p] == 1 for p in ports):
            nid,k = next(iter(ports))
            g['clip'] = inputs(nid)[k]
        else:
            g['clip_ports'] = set()
    return list(groups.values())


def studio_fields(graph, variant=None):
    items = []
    for i, slot in enumerate(_studio_slots(graph)):
        nid = slot.get('native') or slot['model'][0]
        source = graph[str(nid)]
        inputs = source.get('inputs') or {}
        name = inputs.get('unet_name') or inputs.get('ckpt_name') or source.get('class_type')
        key = STUDIO_PREFIX + (str(variant) + '_' if variant else '') + str(i)
        item = dict(key=key, node=key, input='loras', type='loras', virtual=True,
                    label=f'{name} · #{nid}', default_items=slot['defaults'],
                    lora_model_only=not slot.get('clip'))
        if variant:
            item['variants'] = [str(variant)]
        items.append(item)
    return items


def insert_studio_loras(graph, params, variant=None):
    slots = _studio_slots(graph)
    idx = None
    for i, slot in enumerate(slots):
        key = STUDIO_PREFIX + (str(variant) + '_' if variant else '') + str(i)
        if key not in params:
            continue
        values = params[key]
        if not isinstance(values, list) or len(values) > 128:
            raise CliError(E_BAD_PARAM, '每组最多 128 个 LoRA')
        model, clip = slot['model'], slot.get('clip')
        native = slot.get('native')
        if native:
            old = graph.pop(native)['inputs']
            model, clip = old['model'], old.get('clip')
        for j, entry in enumerate(registry.parse_lora_specs(values)):
            if not entry['active']:
                continue
            name = entry['name'].strip().replace(chr(92), '/')
            if (not name or len(name)>512 or ':' in name or any(x in ('','.','..') for x in name.split('/'))
                    or not name.isprintable()):
                raise CliError(E_BAD_PARAM, 'LoRA 需要模型目录内的相对名称')
            if idx is None:
                idx = _lora_index()
            if not name.lower().endswith(tuple(LORA_EXTS)):
                name = resolve_lora_name(name, idx)
            elif name.replace('/', chr(92)) in idx:
                name = idx[name.replace('/', chr(92))]
            new = f'bs_lora_{i}_{j}'
            while new in graph or new == native:
                new += '_'
            ins = dict(model=model, lora_name=name, strength_model=float(entry['strength']))
            if clip:
                ins.update(clip=clip, strength_clip=float(entry['clipStrength']))
            graph[new] = dict(class_type='LoraLoader' if clip else 'LoraLoaderModelOnly', inputs=ins)
            model, clip = [new,0], [new,1] if clip else None
        if native:
            for node in graph.values():
                for port, link in node['inputs'].items():
                    if isinstance(link, list) and len(link)==2 and str(link[0]) == native:
                        node['inputs'][port] = clip if link[1] == 1 else model
        else:
            for nid, port in slot['model_ports']:
                graph[nid]['inputs'][port] = model
            for nid, port in slot['clip_ports']:
                graph[nid]['inputs'][port] = clip
    return graph
