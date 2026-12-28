"""提示词：编译 / 校验 / 随机池 / 随机词生成器。

- `build` / `check` 把活交给内置 skill 脚本（`plugins/prompt/builtin/skills/`）；
- `random` / `pools` 走固定场景池；
- `gen` 走两套随机词引擎（anima = tag 串，moss = 散文）。
"""

from __future__ import annotations

import hashlib
import json
import random
import re
import subprocess
import sys
from pathlib import Path

from .. import config, registry
from ..output import CliError, E_BAD_PARAM, E_NOT_FOUND, emit_ok

SKILLS: dict[str, dict] = {
    "nsfw": {
        "name": "moss-nsfw-prompt-enhancer",
        "compile": "scripts/compile_prompt.py",
        "check": "scripts/check_caption.py",
        "desc": "MOSS 成人向：caption + items",
    },
    "anime": {
        "name": "moss-anime-prompt-enhancer",
        "compile": "scripts/compile_prompt.py",
        "check": None,
        "desc": "MOSS 二次元/SFW：画风 + 双语 + Layout",
    },
}

DEFAULT_POOLS: dict = {}

LEVELS = ["sfw", "suggestive", "explicit", "hardcore", "extreme", "any"]
TAG_CAPS = ["自动", "16", "20", "24", "28", "32", "36", "40", "48"]
BREAST_SIZES = ["不指定", "平胸", "小胸", "中等", "大胸", "巨乳", "爆乳"]


def register(sub, root):
    p = sub.add_parser("prompt", help="提示词：build / check / random / pools / preview / gen")
    sp = p.add_subparsers(dest="prompt_action", required=True)

    from . import prompt_sources
    prompt_sources.register(sp)

    b = sp.add_parser("build", help="把 draft.json 编译成提示词")
    b.add_argument("draft")
    b.add_argument("--skill", default="nsfw", choices=sorted(SKILLS))
    b.add_argument("--out", help="写到文件（默认只打印）")
    b.set_defaults(handler=run_build)

    c = sp.add_parser("check", help="校验提示词（0 ERROR 才提交）")
    c.add_argument("file", nargs="?", help="caption 文本或 draft.json")
    c.add_argument("--draft", help="draft.json（取里面的 caption）")
    c.add_argument("--text", help="直接给一段文本")
    c.add_argument("--skill", default="nsfw", choices=sorted(SKILLS))
    c.set_defaults(handler=run_check)

    r = sp.add_parser("random", help="从池里随机抽一条")
    r.add_argument("--pool", required=True)
    r.add_argument("--id", help="指定条目 id（不随机）")
    r.add_argument("--cast", help="按 cast 过滤：single / pair / trio / w2 / w3")
    r.add_argument("--character", help='替换 [CHARACTER] 占位符，如 "a woman with long black hair"')
    r.add_argument("--seed", type=int, help="随机种子")
    r.set_defaults(handler=run_random)

    l = sp.add_parser("pools", help="列出所有池")
    l.set_defaults(handler=run_pools)

    g = sp.add_parser("gen", help="本地随机引擎（需另装）。单次预览请用 prompt preview")
    g.add_argument("--level", default="sfw", choices=LEVELS)
    g.add_argument("--seed", type=int, help="-1 = 每次重抽；>=0 = 可复现")
    g.add_argument("--tag-cap", default="自动", choices=TAG_CAPS, help="tag 数量上限")
    g.add_argument("--base-prob", type=float, help="可选字段的抽取概率，0-1")
    g.add_argument("--disable", help="关掉整段，逗号分隔：pose_nsfw,special_nsfw")
    g.add_argument("--lock", help="锁定字段，逗号分隔：hair,face")
    g.add_argument("--role", help="强制角色（角色 tag）")
    g.add_argument("--roles", help="从这几个角色里抽，用 | 或逗号分隔")
    g.add_argument("--work", help="按作品 IP 限定角色")
    g.add_argument("--fav-only", action="store_true", help="只从收藏角色里抽")
    g.add_argument("--breast-size", default="不指定", choices=BREAST_SIZES)
    g.add_argument("--outfit-style", default="随机", help="服装风格：随机 / 不限 / <style>")
    g.add_argument("--no-role-pick", action="store_true", help="不抽取角色（纯词库人物）")
    g.add_argument("--scene-pick", action="store_true", help="按当前档位锁定抽取一条场景搭配")
    g.add_argument("--hair-len", help="发型长度：=锁定；random=随机")
    g.add_argument("--hair-tie", help="扎发方式")
    g.add_argument("--hair-curl", help="卷曲程度")
    g.add_argument("--hair-acc", help="发饰")
    g.add_argument("--no-appearance-follow", action="store_true", help="不让角色表覆盖外貌")
    g.add_argument("--no-hair-follow", action="store_true", help="不让角色表覆盖发型")
    g.add_argument("--weights", help="JSON 权重，可定点强制")
    g.add_argument("--extra-body", help="手写补充描述")
    g.add_argument("--batch", type=int, default=1, help="一次生成几条（上限 50）")
    g.add_argument("--unique", action="store_true", help="批次内去重")
    g.add_argument("--engine", default="anima", choices=["anima", "moss"],
                   help="anima = 本地 tag 引擎；moss = MOSS 散文/法典/景别")
    g.add_argument("--person-mode", default="自动", choices=["自动", "强制单人", "强制多人", "群交转触手"])
    g.add_argument("--output-mode", default="词条", choices=["词条", "散文"])
    g.add_argument("--comp-mode", default="默认", choices=["默认", "壁纸"])
    g.set_defaults(handler=run_gen)

    a = sp.add_parser("pool-add", help="注册自定义池")
    a.add_argument("id")
    a.add_argument("file")
    a.add_argument("--label", default="")
    a.set_defaults(handler=run_pool_add)


# ---------- internal ----------

def _runner() -> str:
    return sys.executable


def _skill(name: str) -> dict:
    sk = SKILLS.get(name)
    if not sk:
        raise CliError(E_BAD_PARAM, f"没有名为 {name} 的 skill", hint=f"可选：{', '.join(sorted(SKILLS))}")
    return sk


def _skill_dir(name: str) -> Path:
    """在 skill_dirs 里找同名 skill 目录。"""
    for base in config.skill_dirs():
        cand = base / name
        if cand.exists():
            return cand
    raise CliError(
        E_NOT_FOUND,
        f"找不到 skill：{name}",
        hint="检查 config.json 的 skill_dirs（默认空，需要时填 skill 目录），或看 SKILLS 里登记的脚本名。",
    )


def _builtin_skill_dir() -> Path:
    return Path(config.load()["_root"]) / "plugins" / "prompt" / "builtin" / "skills"


def _script(name: str, kind: str) -> Path:
    """优先用随包分发的脚本，其次用外部 skill 目录里的那份。"""
    sk = _skill(name)
    rel = sk.get(kind)
    if not rel:
        raise CliError(E_BAD_PARAM, f"skill {name} 没有 {kind} 脚本（它只支持编译，不支持校验）")

    builtin = _builtin_skill_dir() / name / Path(rel).name
    if builtin.exists():
        return builtin

    p = _skill_dir(sk["name"]) / rel
    if not p.exists():
        raise CliError(E_NOT_FOUND, f"脚本不存在：{p}")
    return p


def _builtin_dir() -> Path:
    return Path(config.load()["_root"]) / "plugins" / "prompt" / "builtin"


def _builtin_pools() -> dict:
    """读内置池索引（`plugins/prompt/builtin/index.json`）。"""
    bdir = _builtin_dir()
    idx = bdir / "index.json"
    if not idx.exists():
        return {}
    try:
        data = json.loads(idx.read_text(encoding="utf-8-sig"))
    except Exception:
        return {}
    out: dict = {}
    for pid, meta in (data or {}).items():
        if pid.startswith("_"):
            continue
        fp = bdir / (meta.get("file") or f"{pid}.json")
        if fp.exists():
            out[pid] = {"file": str(fp), "label": meta.get("label", pid), "builtin": True}
    return out


def _pool_registry() -> dict:
    """内置池 + 用户池（同 id 时用户配置覆盖内置）。"""
    pools = _builtin_pools()
    f = Path(config.load()["_root"]) / "pools" / "registry.json"
    if not f.exists():
        return pools
    try:
        data = json.loads(f.read_text(encoding="utf-8-sig"))
    except Exception:
        return pools
    if not isinstance(data, dict):
        return pools
    for pid, meta in data.items():
        if pid.startswith("_"):
            continue
        entry = dict(meta) if isinstance(meta, dict) else {"file": str(meta)}
        entry.setdefault("label", pid)
        entry["builtin"] = False
        pools[pid] = entry
    return pools


def _save_pool_registry(data: dict) -> Path:
    d = Path(config.load()["_root"]) / "pools"
    d.mkdir(parents=True, exist_ok=True)
    f = d / "registry.json"
    registry.atomic_write_json(f, data)
    return f


def _scenes(pool_id: str) -> tuple[list[dict], dict]:
    reg = _pool_registry()
    if pool_id not in reg:
        raise CliError(
            E_NOT_FOUND,
            f"没有名为 {pool_id} 的池",
            data={"available": sorted(reg)},
        )
    meta = reg[pool_id]
    fp = Path(meta["file"])
    if not fp.exists():
        raise CliError(E_NOT_FOUND, f"池文件不存在：{fp}", hint="检查 pools/registry.json 里的 file 字段。")
    data = json.loads(fp.read_text(encoding="utf-8-sig"))
    scenes = data.get("scenes") if isinstance(data, dict) else data
    if not isinstance(scenes, list):
        raise CliError(E_BAD_PARAM, f"{fp.name} 里的 scenes 不是数组")
    return scenes, meta


def render(scene: dict, character: str | None = None) -> str:
    """把场景模板里的 {{字段}} 和 [CHARACTER] 替换成实际内容。"""
    text = str(scene.get("caption") or "")
    for k, v in scene.items():
        if isinstance(v, str):
            text = text.replace("{{" + k + "}}", v)
    if character:
        text = text.replace("[CHARACTER]", character)
    return text


# ---------- commands ----------

def run_build(args) -> int:
    draft = Path(args.draft)
    if not draft.exists():
        raise CliError(E_NOT_FOUND, f"找不到 draft 文件：{draft}")
    script = _script(args.skill, "compile")

    cmd = [_runner(), str(script), str(draft)]
    out_path = Path(args.out) if args.out else None
    if out_path:
        cmd += ["--output", str(out_path)]

    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if proc.returncode != 0:
        raise CliError(
            "compile_failed",
            "提示词编译失败",
            hint=(proc.stderr or proc.stdout or "")[-1500:],
        )

    prompt = out_path.read_text(encoding="utf-8").strip() if out_path else (proc.stdout or "").strip()
    emit_ok(
        {
            "skill": args.skill,
            "draft": str(draft),
            "out": str(out_path) if out_path else None,
            "chars": len(prompt),
            "prompt": prompt,
        },
        human=prompt,
        as_json=not args.human,
    )
    return 0


def parse_check_report(report: str, returncode: int) -> tuple[int, int]:
    """从检查器输出里取 (错误数, 提醒数)。

    检查器末尾固定一行：`0 个错误 / 1 条提醒 / 18 词`。
    兼容英文输出 `0 errors / 1 warning`。**不能**随手匹配第一个数字 ——
    词数也是数字，历史上就是这里把 18 词当成了 18 个错误。
    """
    m = re.search(r"(\d+)\s*个错误", report)
    if not m:
        m = re.search(r"(\d+)\s*errors?\b", report, re.I)
    if m:
        errors = int(m.group(1))
    else:
        # 没有汇总行：按行首标记统计，最后才退回退出码
        errors = len(re.findall(r"^\s*ERROR", report, re.M)) or (0 if returncode == 0 else 1)

    mw = re.search(r"(\d+)\s*条提醒", report) or re.search(r"(\d+)\s*warnings?\b", report, re.I)
    warns = int(mw.group(1)) if mw else len(re.findall(r"^\s*WARN", report, re.M))
    return errors, warns


def run_check(args) -> int:
    script = _script(args.skill, "check")

    tmp: Path | None = None
    if args.text:
        tmp = config.state_dir("tmp") / "_check_input.txt"
        tmp.write_text(args.text, encoding="utf-8")
        cmd = [_runner(), str(script), str(tmp)]
    elif args.draft:
        cmd = [_runner(), str(script), "--draft", args.draft]
    elif args.file:
        fp = Path(args.file)
        if not fp.exists():
            raise CliError(E_NOT_FOUND, f"找不到文件：{fp}")
        # 传的是 draft.json 就自动走 --draft，别把 JSON 当 caption 读
        use_draft = False
        if fp.suffix.lower() == ".json":
            try:
                obj = json.loads(fp.read_text(encoding="utf-8-sig"))
                use_draft = isinstance(obj, dict) and "caption" in obj
            except Exception:
                use_draft = False
        cmd = [_runner(), str(script)] + (["--draft", str(fp)] if use_draft else [str(fp)])
    else:
        raise CliError(E_BAD_PARAM, "要传 file / --draft / --text 三者之一")

    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    report = (proc.stdout or "") + (proc.stderr or "")
    errors, warns = parse_check_report(report, proc.returncode)

    result = {
        "skill": args.skill,
        "passed": errors == 0,
        "errors": errors,
        "warns": warns,
        "report": report.strip(),
    }
    if errors > 0:
        result["next"] = "按 report 里标 ERROR 的行改 draft，改完再跑一次 check；0 ERROR 才提交。"
    emit_ok(result, human=report.strip(), as_json=not args.human)
    return 0 if errors == 0 else 1


def run_random(args) -> int:
    scenes, meta = _scenes(args.pool)

    if args.cast:
        scenes = [s for s in scenes if str(s.get("cast", "")).lower() == args.cast.lower()]
        if not scenes:
            raise CliError(E_BAD_PARAM, f"池 {args.pool} 里没有 cast={args.cast} 的条目")

    if args.id is not None:
        hit = [s for s in scenes if str(s.get("id")) == str(args.id)]
        if not hit:
            raise CliError(E_NOT_FOUND, f"池 {args.pool} 里没有 id={args.id}")
        scene = hit[0]
    else:
        rnd = random.Random(args.seed) if args.seed is not None else random
        scene = rnd.choice(scenes)

    payload = {
        "pool": args.pool,
        "pool_label": meta.get("label", ""),
        "total": len(scenes),
        "id": scene.get("id"),
        "name": scene.get("name"),
        "cast": scene.get("cast"),
        "tags": scene.get("tag"),
        "caption": render(scene, args.character),
        "raw_caption": scene.get("caption"),
        "placeholders": sorted(set(re.findall(r"\[[A-Z_]+\]", str(scene.get("caption") or "")))),
        "fields": {k: v for k, v in scene.items() if k not in ("caption",)},
    }
    if payload["placeholders"] and not args.character:
        payload["next"] = f"这条还留着占位符 {payload['placeholders']}，用 --character 替换。"

    emit_ok(payload, human=payload["caption"], as_json=not args.human)
    return 0


def _split_ids(raw: str | None) -> set[str]:
    out: set[str] = set()
    for chunk in str(raw or "").replace("\n", ",").replace(" ", ",").split(","):
        c = chunk.strip()
        if c:
            out.add(c)
    return out


def run_gen(args) -> int:
    """随机词生成（anima / moss 两套引擎）。--batch 时档位对每一条都生效。"""
    from importlib.util import find_spec
    if find_spec(__package__ + '.animav4') is None:
        raise CliError('not_found', '当前安装未包含本地随机引擎。可用 prompt preview --source wardrobe 或 prompt random --pool <id>。')
    from .animav4 import R

    count = max(1, int(args.batch or 1))
    if count > 50:
        raise CliError(E_BAD_PARAM, "一次最多 50 条", hint="把 --batch 调到 50 以内，或分多次跑。")

    level = args.level
    kw = {
        "tag_cap": args.tag_cap,
        "breast_size": args.breast_size,
        "outfit_style": args.outfit_style,
        "role_pick": not args.no_role_pick,
        "scene_pick": bool(args.scene_pick),
        "force_role": str(args.role or "").strip(),
        "selected_roles": R.parse_selected_roles(args.roles or ""),
        "role_works": str(args.work or "").strip(),
        "role_fav_only": bool(args.fav_only),
        "appearance_follow": not args.no_appearance_follow,
        "hair_follow": not args.no_hair_follow,
        "extra_body": args.extra_body or "",
        "weights": R.parse_weights(args.weights or ""),
        "enabled_sections": set(R.section_ids()) - _split_ids(args.disable),
        "locks": _split_ids(args.lock),
        "hair_picks": {
            "hair_len": str(args.hair_len or "").strip(),
            "hair_tie": str(args.hair_tie or "").strip(),
            "hair_curl": str(args.hair_curl or "").strip(),
            "hair_acc": str(args.hair_acc or "").strip(),
        },
    }
    if args.base_prob is not None:
        kw["base_prob"] = args.base_prob

    engine = getattr(args, "engine", "anima")
    moss_kw = {}
    if engine == "moss":
        from .mossgen import draw_moss

        moss_kw = {
            "output_mode": getattr(args, "output_mode", "词条"),
            "person_mode": getattr(args, "person_mode", "自动"),
            "comp_mode": getattr(args, "comp_mode", "默认"),
            "weights_json": args.weights or "",
            "force_role": args.role or "",
        }
        kw.pop("weights", None)
        kw.pop("force_role", None)

    items: list[dict] = []
    seen: set[str] = set()
    tries = 0
    max_tries = count * 5 if args.unique else count
    while len(items) < count and tries < max_tries:
        seed = -1 if args.seed is None else (args.seed + tries)
        tries += 1
        try:
            if engine == "moss":
                res = draw_moss(level=level, seed=seed, **moss_kw, **kw)
            else:
                res = R.draw(level=level, seed=seed, **kw)
        except Exception as exc:  # noqa: BLE001
            raise CliError("gen_failed", f"生成失败：{type(exc).__name__}: {exc}")
        text = res.get("text") or ""
        h = hashlib.md5(text.encode("utf-8")).hexdigest()[:12]
        if args.unique and h in seen:
            continue
        seen.add(h)
        items.append(
            {
                "text": text,
                "tags": res.get("tags") or [],
                "level": res.get("level"),
                "level_label": res.get("level_label"),
                "cn_summary": res.get("cn_summary"),
                "hash": h,
            }
        )

    if not items:
        raise CliError("gen_failed", "生成器没有产出任何内容", hint="换个 --level 或降低 --tag-cap 再试。")

    out = {"count": len(items), "engine": engine, "level": level, "items": items}
    if len(items) == 1:
        it = items[0]
        human = f"[{it['level_label']}] {len(it['tags'])} 个 tag\n\n{it['text']}"
        if it.get("cn_summary"):
            human += f"\n\n摘要：{it['cn_summary']}"
    else:
        human = "\n\n".join(f"#{i+1} [{it['level_label']}] {it['text'][:120]}…" for i, it in enumerate(items))
        human += f"\n\n共 {len(items)} 条；要看全文加 --json。"
    emit_ok(out, human=human, as_json=not args.human)
    return 0


def run_pools(args) -> int:
    reg = _pool_registry()
    out = []
    for pid, meta in reg.items():
        item = {
            "id": pid,
            "label": meta.get("label", ""),
            "file": meta.get("file"),
            "builtin": bool(meta.get("builtin")),
        }
        try:
            scenes, _ = _scenes(pid)
            item["count"] = len(scenes)
            casts: dict[str, int] = {}
            for s in scenes:
                casts[str(s.get("cast", "?"))] = casts.get(str(s.get("cast", "?")), 0) + 1
            item["casts"] = casts
        except CliError as exc:
            item["error"] = exc.message
            item["count"] = 0
        out.append(item)

    def line(i: dict) -> str:
        mark = "✗" if i.get("error") else "✓"
        src = "内置" if i.get("builtin") else "自定义"
        return f"{mark} {i['id']:<12} {i.get('count',0):>4} 条  [{src}]  {i.get('label','')}"

    human = "\n".join(line(i) for i in out) or "（没有池）"
    if any(i.get("builtin") for i in out):
        human += "\n\n内置池随包分发；同名 id 用 `prompt pool-add <id> <file>` 覆盖。"
    emit_ok({"count": len(out), "pools": out}, human=human, as_json=not args.human)
    return 0


def run_pool_add(args) -> int:
    fp = Path(args.file)
    if not fp.exists():
        raise CliError(E_NOT_FOUND, f"找不到文件：{fp}")
    reg = {k: v for k, v in _pool_registry().items() if not v.get("builtin")}
    reg[args.id] = {"file": str(fp), "label": args.label or args.id}
    saved = _save_pool_registry(reg)
    emit_ok(
        {"id": args.id, "file": str(fp), "registry": str(saved)},
        human=f"已注册池 {args.id}",
        as_json=not args.human,
    )
    return 0


def list_pools() -> dict:
    """能力用：池列表（不含池文件绝对路径）。"""
    reg = _pool_registry()
    out = []
    for pid, meta in reg.items():
        item = {"id": pid, "label": meta.get("label", ""), "builtin": bool(meta.get("builtin"))}
        try:
            scenes, _ = _scenes(pid)
            item["count"] = len(scenes)
            casts: dict[str, int] = {}
            for s in scenes:
                casts[str(s.get("cast", "?"))] = casts.get(str(s.get("cast", "?")), 0) + 1
            item["casts"] = casts
        except CliError as exc:
            item["error"] = exc.message
            item["count"] = 0
        out.append(item)
    return {"count": len(out), "pools": out}


def random_scene(pool: str, character: str | None = None, seed: int | None = None,
                 scene_id=None) -> dict:
    """能力用：从池里抽一条，返回完整 caption。"""
    import random as _random

    scenes, meta = _scenes(pool)
    if scene_id is not None:
        hit = [s for s in scenes if str(s.get("id")) == str(scene_id)]
        if not hit:
            raise CliError(E_NOT_FOUND, f"池 {pool} 里没有 id={scene_id}")
        scene = hit[0]
    else:
        rnd = _random.Random(seed) if seed is not None else _random
        scene = rnd.choice(scenes)
    return {
        "pool": pool, "pool_label": meta.get("label", ""), "total": len(scenes),
        "id": scene.get("id"), "name": scene.get("name"), "cast": scene.get("cast"),
        "tags": scene.get("tag"), "caption": render(scene, character),
        "raw_caption": scene.get("caption"),
        "fields": {k: v for k, v in scene.items() if k != "caption"},
    }
