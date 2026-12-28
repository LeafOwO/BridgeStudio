"""工作流注册表：加载 `workflows/<id>.json` 描述、注入参数、重建 LoRA 链。

描述文件 schema（人写）：

    {
      "id": "anima",
      "description": "...",
      "api_file": "anima.api.json",
      "prompt_slot": "positive",
      "fields": [ {"key","node","input","type","label", ...} ],
      "defaults": {"steps": 30},
      "checkpoint_hint": "..."
    }

`fields[].type`：text | textarea | int | float | bool | select | seed | loras | image。

可选字段属性：
  choices    [{value,label}] 下拉选项（value 可为数字/布尔/字符串）
  section    面板分组标题；hidden=true 不进面板；advanced=true 收进折叠区
  variants   [变体id] 只在对应变体生效（需配合 api_variants + variant_field）
  targets    {变体id: {node,input}} 同一字段在不同变体指向不同节点
  virtual    true 表示只在本地参与选路（如 variant_field），不写进图

多图变体：spec 的 `api_file` 是默认图，`api_variants` 列出 {变体id: 图形文件}，
`variant_field` 是选择变体的字段 key（默认取 defaults 里的值）。

`image` 字段的值传本地文件路径，提交前由 `services/run._stage_images` 传到 ComfyUI 的
input 目录并换成引用名；空值表示沿用图里原本写死的那张图。

单个描述文件写坏不应该拖垮整个框架：`load_all()` 会跳过并记进 `load_errors()`，
`wf list` / `status` / 面板照常工作。
"""

from __future__ import annotations

import copy
import json
import math
import os
import re
import tempfile
import threading
import unicodedata
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from . import config
from .output import CliError, E_BAD_PARAM, E_WF_INVALID, E_WF_NOT_FOUND

REQUIRED = ("id", "api_file", "fields")
# 工作流 id 会直接拼进 `workflows/<id>.json`：允许 Unicode，但禁止路径分隔符、
# 控制字符、首尾点/空格、`..`、`.api.`/`.raw.` 与 Windows 保留名。
_ID_BAD = re.compile(r'[\x00-\x1f<>:"/\\|?*]')
_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)),
             *(f"LPT{i}" for i in range(1, 10))}
_cache: dict[str, dict] | None = None
_errors: list[dict] = []
# 手机面板与 CLI 可能同时改同一个 workflows/<id>.json，读-改-写必须串行
_write_lock = threading.RLock()


def _wf_dir() -> Path:
    d = Path(config.load().get("_root") or config.ROOT) / "workflows"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _wf_dirs() -> list[tuple[Path, str]]:
    """(目录, 来源) 按优先级从低到高。

    同名 id 后者覆盖前者：
      `workflows/_builtin/`  随包发布，升级会覆盖
      `workflows/`           老位置，用户自己的
      `workflows/custom/`    专门放改过的副本，优先级最高
    """
    root = _wf_dir()
    builtin = root / "_builtin"
    custom = root / "custom"
    custom.mkdir(exist_ok=True)
    return [(builtin, "builtin"), (root, "user"), (custom, "custom")]


def load_all(refresh: bool = False) -> dict[str, dict]:
    """加载全部工作流描述。坏文件只跳过，不抛错，原因见 `load_errors()`。"""
    global _cache, _errors
    with _write_lock:
        if _cache is not None and not refresh:
            return _cache
        items: dict[str, dict] = {}
        errors: list[dict] = []
        for folder, source in _wf_dirs():
            if not folder.is_dir():
                continue
            for fp in sorted(folder.glob("*.json")):
                if fp.name.startswith("_") or ".api." in fp.name.lower() or ".raw." in fp.name.lower():
                    continue
                try:
                    spec = json.loads(fp.read_text(encoding="utf-8-sig"))
                except Exception as exc:
                    errors.append({"file": fp.name, "error": f"JSON 解析失败：{exc}"})
                    continue
                if not isinstance(spec, dict):
                    errors.append({"file": fp.name, "error": "顶层必须是对象"})
                    continue
                missing = [k for k in REQUIRED if k not in spec]
                if missing:
                    errors.append({"file": fp.name, "error": f"缺少必填键：{missing}"})
                    continue
                spec_id = str(spec.get("id") or "")
                if not valid_id(spec_id) or spec_id != fp.stem:
                    errors.append(
                        {"file": fp.name, "error": f"id 不合法或与文件名不一致：{spec_id!r} != {fp.stem!r}"}
                    )
                    continue
                spec.setdefault("name", spec["id"])
                spec.setdefault("description", "")
                spec["_file"] = str(fp)
                spec["_source"] = source
                items[str(spec["id"])] = spec
        _cache = items
        _errors = errors
        return items


def load_errors() -> list[dict]:
    """上一次 `load_all()` 跳过的坏文件列表。"""
    with _write_lock:
        load_all()
        return list(_errors)



def valid_id(wf_id: str) -> bool:
    """工作流 id 白名单：Unicode 可用，但禁止路径分隔符/控制字符/保留名。"""
    s = str(wf_id or "")
    if not (1 <= len(s) <= 80):
        return False
    if _ID_BAD.search(s) or ".." in s:
        return False
    if s.startswith((".", " ", "_")) or s.endswith((".", " ")):
        return False
    low = s.lower()
    if (".api." in low or ".raw." in low or low.endswith(".api") or low.endswith(".raw")):
        return False
    if s.split(".", 1)[0].rstrip().upper() in _RESERVED:
        return False
    return True


def auto_id(stem: str) -> str:
    """把文件名 stem / 工作流名归一为合法的自动工作流 id（NFC，保留合法中文）。"""
    raw = unicodedata.normalize("NFC", str(stem or "")).strip()
    while True:
        low = raw.lower()
        if low.endswith(".api") or low.endswith(".raw"):
            raw = raw[:-4].rstrip("._- ")
            continue
        break
    slug = re.sub(r"[^\w.\-]+", "_", raw)
    slug = re.sub(r"\.{2,}", "_", slug)
    slug = re.sub(r"\.(api|raw)\.", r"_\1_", slug, flags=re.IGNORECASE)
    slug = slug.strip("._-")[:64].strip("._-")
    while slug.lower().endswith((".api", ".raw")):
        slug = slug[:-4].rstrip("._-")
    if not slug:
        return "wf_imported"
    if not slug[0].isalnum():
        slug = ("wf_" + slug)[:64].strip("._-")
    if not valid_id(slug):
        slug = ("wf_" + re.sub(r"[^A-Za-z0-9._-]+", "_", slug))[:64].strip("._-")
        if not valid_id(slug):
            return "wf_imported"
    return slug


def _safe_legacy_id(wf_id: str) -> bool:
    """旧版已有的非 ASCII id（如中文工作流名）兼容：只允许纯文件名。

    新注册 / 新导入仍然走 `valid_id` 严格正则；这里只保证已经存在的
    `workflows/<名字>.json` 不会因为升级而消失，同时继续挡住 `../`、盘符、
    反斜杠、控制字符和 ADS（`name:stream`）。
    """
    text = str(wf_id or "").strip()
    if not text or text != str(wf_id or "") or len(text) > 120:
        return False
    if text in (".", "..") or "/" in text or "\\" in text or ":" in text:
        return False
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in text):
        return False
    try:
        return Path(text).name == text
    except (OSError, ValueError):
        return False


def get(wf_id: str) -> dict:
    if not valid_id(wf_id):
        raise CliError(E_WF_NOT_FOUND, f"工作流 id 不合法：{wf_id!r}")
    items = load_all()
    if wf_id not in items:
        raise CliError(
            E_WF_NOT_FOUND,
            f"没有注册名为 {wf_id} 的工作流",
            data={"available": sorted(items), "invalid": load_errors()},
        )
    return items[wf_id]


def variants(spec: dict) -> dict[str, str]:
    raw = spec.get("api_variants")
    if not isinstance(raw, dict):
        return {}
    return {str(k): str(v) for k, v in raw.items() if isinstance(v, str) and v.strip()}


def variant_id(spec: dict, values: dict | None = None) -> str | None:
    """返回当前生效的图变体 id；没有变体配置时返回 None。"""
    vs = variants(spec)
    vf = str(spec.get("variant_field") or "")
    if not vs or not vf:
        return None
    raw = None
    if isinstance(values, dict) and vf in values:
        raw = values[vf]
    elif isinstance(spec.get("defaults"), dict) and vf in spec["defaults"]:
        raw = spec["defaults"][vf]
    if raw is None:
        raw = spec.get("default_variant") or next(iter(vs))
    vid = str(raw)
    if vid not in vs:
        raise CliError(
            E_BAD_PARAM,
            f"{vf} 的可选值：{', '.join(vs)}，收到 {raw!r}",
        )
    return vid


def field_target(field: dict, variant: str | None = None) -> tuple[str, str]:
    targets = field.get("targets")
    if variant and isinstance(targets, dict):
        hit = targets.get(variant)
        if isinstance(hit, dict):
            return (str(hit.get("node") or field.get("node") or ""),
                    str(hit.get("input") or field.get("input") or ""))
    return str(field.get("node") or ""), str(field.get("input") or "")


def field_active(field: dict, variant: str | None) -> bool:
    vs = field.get("variants")
    if not variant or not isinstance(vs, list) or not vs:
        return True
    return variant in {str(x) for x in vs}


def api_path(spec: dict, variant: str | None = None) -> Path:
    raw_file = spec.get("api_file")
    if variant:
        hit = variants(spec).get(variant)
        if hit:
            raw_file = hit
    p = Path(str(raw_file or ""))
    if not p.is_absolute():
        p = Path(spec["_file"]).parent / p
    root = _wf_dir().resolve()
    try:
        rp = p.resolve()
    except OSError:
        rp = p
    if not (rp == root or rp.is_relative_to(root)):
        raise CliError("path_denied", f"graph 越出 workflows：{rp}")
    if not rp.exists():
        raise CliError(
            E_WF_INVALID,
            f"工作流图形文件不存在：{rp}",
            hint="重新跑一次 `comfyctl setup import <原始工作流.json> --force`。",
        )
    return rp


def load_graph(spec: dict, values: dict | None = None) -> dict:
    variant = variant_id(spec, values) if values is not None or variants(spec) else None
    p = api_path(spec, variant)
    try:
        data = json.loads(p.read_text(encoding="utf-8-sig"))
    except Exception as exc:
        raise CliError(E_WF_INVALID, f"{p.name} 解析失败：{exc}")
    if not isinstance(data, dict):
        raise CliError(
            E_WF_INVALID,
            f"{p.name} 顶层不是对象（应该是 {{\"节点id\": 节点}}）",
            hint="这多半是导出成了 UI 格式；用 `comfyctl wf import <ui.json> --id x` 重新转。",
        )
    return data


def field_map(spec: dict) -> dict[str, dict]:
    return {f["key"]: f for f in spec.get("fields", [])}


def _choice_match(value: Any, choice: Any) -> bool:
    """把前端字符串/JSON 值与 choices[].value 做类型归一比较。"""
    if isinstance(choice, bool):
        if isinstance(value, bool):
            return value is choice
        text = str(value).strip().lower()
        return text in (("true", "1", "yes", "on") if choice else ("false", "0", "no", "off"))
    if isinstance(choice, (int, float)) and not isinstance(choice, bool):
        try:
            return float(value) == float(choice)
        except (TypeError, ValueError, OverflowError):
            return False
    return value == choice or str(value) == str(choice)


def coerce(field: dict, raw: Any) -> Any:
    """按字段类型转换并校验范围；越界直接报 bad_param，不留给 ComfyUI 炸。

    `min` / `max` / `step` 以前只画在面板上，后端从不执行 —— 现在真的会拦：
    宽度 99999、steps = -5、cfg = 1e9 都会在本地就被拒绝。
    """
    t = field.get("type", "text")
    if t == "loras":
        return {"__value__": parse_lora_specs(raw)}
    try:
        if t == "int":
            if isinstance(raw, (bool, float)):
                raise ValueError
            value = int(raw)
        elif t == "float":
            if isinstance(raw, bool):
                raise ValueError
            value = float(raw)
            if not math.isfinite(value):
                raise CliError(E_BAD_PARAM, f"{field['key']} 必须是有限数值")
        elif t == "seed":
            if isinstance(raw, (bool, float)):
                raise ValueError
            value = int(raw)
            if value < -1 or value > 2**64:
                raise CliError(E_BAD_PARAM, f"{field['key']} 的 seed 超出范围：{value}")
            return value
        elif t == "bool":
            if isinstance(raw, bool):
                return raw
            return str(raw).lower() in ("1", "true", "yes", "on")
        else:
            choices = field.get("choices")
            if isinstance(choices, list) and choices:
                for c in choices:
                    if isinstance(c, dict) and _choice_match(raw, c.get("value")):
                        return c.get("value")
            return raw
    except CliError:
        raise
    except (TypeError, ValueError, OverflowError):
        raise CliError(
            E_BAD_PARAM,
            f"{field['key']} 需要 {t} 类型的值，收到 {raw!r}",
            hint=f"例：--set {field['key']}={field.get('default', 0)}",
        )

    lo, hi = field.get("min"), field.get("max")
    step = field.get("step")
    if lo is not None and value < lo:
        raise CliError(E_BAD_PARAM, f"{field['key']} 不能小于 {lo}，收到 {value}")
    if hi is not None and value > hi:
        raise CliError(E_BAD_PARAM, f"{field['key']} 不能大于 {hi}，收到 {value}")
    # step 只是面板滑块的步进提示。以前拿它硬卡 float，导致 1.2656 这种
    # 精确像素换算值（→1536×864）直接被拒；只有 int 的网格才真的关乎成图
    # （宽度 / 步数这类要整除），float 放行。
    if step and t == "int":
        try:
            base = float(field.get("default") or lo or 0)
            if abs((float(value) - base) / float(step) - round((float(value) - base) / float(step))) > 1e-6:
                raise CliError(
                    E_BAD_PARAM,
                    f"{field['key']} 必须是 {step} 的整数倍（从 {base:g} 起算），收到 {value}",
                )
        except (TypeError, ValueError, ZeroDivisionError):
            pass
    return value


# ---------- LoRA stack ----------

_LORA_TAG = re.compile(r"<lora:([^:>]+):([-\d.]+)(?::([-\d.]+))?>", re.I)


def _lora_number(value: Any) -> str:
    # Manager 的 widget 使用字符串。默认的 :g 只保留六位有效数字，不能用来回填草稿。
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        raise CliError(E_BAD_PARAM, "LoRA 权重必须是有限数值") from None
    if isinstance(value, bool) or not math.isfinite(number):
        raise CliError(E_BAD_PARAM, "LoRA 权重必须是有限数值")
    return str(number).removesuffix(".0")


def _lora_entry(name: str, strength: float, clip: float | None = None) -> dict:
    cs = strength if clip is None else clip
    return {
        "name": name,
        "strength": _lora_number(strength),
        "active": True,
        "expanded": False,
        "clipStrength": _lora_number(cs),
        "selected": False,
        "locked": False,
    }


def _entries_from_text(text: str) -> list[dict]:
    text = text.strip()
    if not text:
        return []
    if "<lora:" in text.lower():
        entries = []
        for m in _LORA_TAG.finditer(text):
            try:
                strength = float(m.group(2))
                clip = float(m.group(3)) if m.group(3) else None
            except (TypeError, ValueError, OverflowError):
                raise CliError(E_BAD_PARAM, "LoRA 权重必须是有限数值") from None
            entries.append(_lora_entry(m.group(1).strip(), strength, clip))
        return entries
    out = []
    for part in text.split(","):
        part = part.strip()
        if not part:
            continue
        name, sep, s = part.rpartition(":")
        if sep:
            try:
                out.append(_lora_entry(name.strip(), float(s)))
                continue
            except ValueError:
                pass
        out.append(_lora_entry(part, 1.0))
    return out


def parse_lora_specs(raw: Any) -> list[dict]:
    """解析 LoRA 栈，三种写法都认：

        "a:0.8,b:0.5"
        "<lora:a:0.8> <lora:b:0.5>"
        ["a:0.8", {"name": "b", "strength": 0.5}]

    另外也接受 LoraManager 原生的 `{"__value__": [...]}` 结构。
    """
    if raw is None:
        return []
    if isinstance(raw, dict) and "__value__" in raw:
        raw = raw["__value__"]
    if isinstance(raw, str):
        return _entries_from_text(raw)
    if not isinstance(raw, list):
        raise CliError(
            E_BAD_PARAM,
            f"LoRA 栈格式不对：收到 {type(raw).__name__}",
            hint='可用写法："a:0.8,b:0.5" 或 [{"name":"x","strength":0.8}]',
        )

    out: list[dict] = []
    for item in raw:
        if isinstance(item, str):
            out.extend(_entries_from_text(item))
        elif isinstance(item, dict):
            name = item.get("name")
            if not name:
                raise CliError(E_BAD_PARAM, f"LoRA 条目缺少 name：{item!r}")
            s = item.get("strength", 1.0)
            cs = item.get("clipStrength", s)
            e = _lora_entry(str(name), s, cs)
            e["active"] = bool(item.get("active", True))
            out.append(e)
        else:
            raise CliError(E_BAD_PARAM, f"LoRA 条目类型不支持：{type(item).__name__}")
    return out


def _loras_text(entries: list[dict]) -> str:
    """把栈渲染成 `<lora:名字:权重[:CLIP权重]>` 串（兼容老节点，保留 clipStrength）。"""
    parts = []
    for e in entries:
        if not e.get("active", True):
            continue
        strength = e.get("strength", 1.0)
        clip = e.get("clipStrength", strength)
        if clip is not None and str(clip) != str(strength):
            parts.append(f"<lora:{e['name']}:{strength}:{clip}>")
        else:
            parts.append(f"<lora:{e['name']}:{strength}>")
    return " ".join(parts)


def dump_lora_specs(entries: list[dict]) -> list[dict]:
    """写回配置时统一用列表形态，保留 active / clipStrength（0.0 不丢）。"""
    out = []
    for e in entries:
        if not e.get("name"):
            continue
        strength = float(e["strength"]) if e.get("strength") is not None else 1.0
        clip = e.get("clipStrength")
        if clip is None:
            clip = e.get("strength")
        clip = float(clip) if clip is not None else 1.0
        out.append({
            "name": e.get("name"),
            "strength": strength,
            "clipStrength": clip,
            "active": bool(e.get("active", True)),
        })
    return out


def apply_values(graph: dict, spec: dict, values: dict) -> dict:
    """把参数写进 graph 的副本。

    `type=loras` 有两种落点：
      · 目标是 LoraManager 的 `loras` 数组 → 写 `{"__value__": [...]}` 并同步 text；
      · 目标是原生 `LoraLoader.lora_name`（标量）→ 不能塞数组，自动改走 chain 重建。
    """
    g = copy.deepcopy(graph)
    fmap = field_map(spec)
    defaults = spec.get("defaults") or {}
    variant = variant_id(spec, values)

    merged = {**defaults, **values}
    chain_entries = None
    # 显式映射到 text 的字段优先，不允许 LoRA 控件在同步标签时覆盖正向词。
    mapped_text = {
        field_target(f, variant)[0] for f in fmap.values()
        if field_target(f, variant)[1] == "text"
    }

    for key, val in merged.items():
        f = fmap.get(key)
        if f and not field_active(f, variant):
            # 非当前模式的默认值/参数都跳过；用户显式传入非当前模式字段会在
            # validate_param_shape 里提前报错。
            continue
        if f and f.get("virtual"):
            continue
        if f and f.get("type") == "loras":
            entries = parse_lora_specs(val)
            node_id, inp_name = field_target(f, variant)
            if spec.get("lora_backend") == "chain" or inp_name != "loras":
                # 标量输入（lora_name）或显式 chain：交给 rebuild_chain 处理
                chain_entries = entries
                continue
            node = g.get(node_id)
            if node is None:
                raise CliError(E_WF_INVALID, f"图形里没有节点 {node_id}（字段 {key}）")
            inputs = node.setdefault("inputs", {})
            inputs[inp_name] = {"__value__": entries}
            if "text" in inputs and node_id not in mapped_text:
                inputs["text"] = _loras_text(entries)
            continue

        if not f:
            # 工作流改过之后 defaults 里可能残留旧键：跳过而不是报错
            if key in (spec.get("defaults") or {}):
                continue
            raise CliError(
                E_BAD_PARAM,
                f"工作流 {spec['id']} 没有参数 {key}",
                hint="可用参数：" + ", ".join(sorted(fmap)),
            )
        node_id, inp_name = field_target(f, variant)
        node = g.get(node_id)
        if node is None:
            raise CliError(
                E_WF_INVALID,
                f"图形里没有节点 {node_id}（字段 {key}）",
            )
        inputs = node.setdefault("inputs", {})
        # image 字段留空 = 不覆盖图里原本写死的那张图（清空它会直接让 LoadImage 报错）
        if f.get("type") == "image" and (val is None or str(val).strip() == ""):
            continue
        inputs[inp_name] = coerce(f, val)

    if chain_entries is not None:
        from .services.lora import rebuild_chain

        g = rebuild_chain(g, chain_entries)
        # 不能让旧索引将已指定的文件回退成另一个目录下的同名模型。
        active = (entry for entry in chain_entries if entry["active"])
        for index, entry in enumerate(active, 1):
            name = entry["name"].replace("\\", "/")
            if not name.lower().endswith(".safetensors"):
                continue
            node = g.get(f"ab_lora_1_{index}")
            if node and node["inputs"]["lora_name"].replace("\\", "/") != name:
                raise CliError(E_BAD_PARAM, "LoRA 相对名未精确匹配，请重新确认映射")

    return g


def _is_lora_link(value: Any) -> bool:
    return isinstance(value, list) and len(value) == 2 and type(value[1]) is int


def _lora_draft_error(graph: dict, spec: dict, field: dict) -> str:
    """描述已知不能安全回填的映射；不为此查询上游或扫描本地目录。"""
    node = graph.get(str(field.get("node")))
    key = field.get("input")
    if not node or key not in ("loras", "lora_name"):
        return "LoRA 输入未映射到有效节点"
    inputs = node.get("inputs")
    if not isinstance(inputs, dict) or key not in inputs:
        return "LoRA 输入未映射到目标节点"
    if _is_lora_link(inputs[key]):
        return "LoRA 输入已连线，不能覆盖"
    if key == "lora_name" or spec.get("lora_backend") == "chain":
        from .services.lora import LORA_NODE_TYPES

        # rebuild_chain 会替换图中全部加载链；单个草稿字段不能描述多段原栈。
        if (node.get("class_type") not in LORA_NODE_TYPES or
                (key == "lora_name" and node.get("class_type") == "Lora Loader (LoraManager)")):
            return "不支持该原生 LoRA 映射"
        if sum(n.get("class_type") in LORA_NODE_TYPES for n in graph.values() if isinstance(n, dict)) != 1:
            return "原生 LoRA 有多个加载节点，请先明确栈映射"
        if any(isinstance(inputs.get(k), list) for k in ("strength_model", "strength_clip")):
            return "LoRA 权重已连线，不能覆盖"
    return ""


def describe(spec: dict, full: bool = True) -> dict:
    d = {
        "id": spec["id"],
        "name": spec.get("name"),
        "description": spec.get("description", ""),
        "prompt_slot": spec.get("prompt_slot"),
        "api_file": "",
        "checkpoint_hint": spec.get("checkpoint_hint", ""),
    }
    try:
        d["api_file"] = str(api_path(spec))
    except CliError as exc:
        d["api_file"] = ""
        d["api_error"] = exc.message
    if full:
        try:
            graph = load_graph(spec)
        except CliError:
            graph = {}

        default_variant = variant_id(spec, None)
        variant_graphs: dict[str | None, dict] = {default_variant: graph}

        def _graph_for(f: dict) -> tuple[dict, str | None, str, str]:
            vid = default_variant
            fvs = f.get("variants")
            if isinstance(fvs, list) and fvs and vid not in [str(x) for x in fvs]:
                vid = str(fvs[0])
                if vid not in variant_graphs:
                    try:
                        variant_graphs[vid] = load_graph(spec, {str(spec.get("variant_field")): vid})
                    except CliError:
                        variant_graphs[vid] = {}
            g = variant_graphs.get(vid) or {}
            node_id, inp = field_target(f, vid)
            return g, vid, node_id, inp

        fields = []
        for f in spec.get("fields", []):
            item = {
                k: v
                for k, v in f.items()
                if k in ("key", "label", "type", "node", "input", "min", "max", "step",
                         "options", "choices", "lookup", "hint", "default", "variants",
                         "targets", "virtual", "section", "hidden", "advanced",
                         "variant_defaults", "sampler_index")
            }
            fg, fvid, node_id, inp_name = _graph_for(f)
            resolved = dict(f)
            resolved["node"] = node_id
            resolved["input"] = inp_name
            if "default" not in item:
                node = fg.get(node_id) or {}
                inputs = node.get("inputs") or {}
                if inp_name in inputs:
                    item["default"] = inputs[inp_name]
                    # 图里存的是上次跑剩下的值。文本类最坑（可能是一段旧测试提示词），
                    # 只有这类才打 stale，模型名之类的本来就该沿用。
                    item["default_source"] = "graph"
                    if f.get("type") in ("text", "textarea"):
                        item["stale"] = True

            if f["key"] in (spec.get("defaults") or {}):
                item["default"] = spec["defaults"][f["key"]]
                item["default_source"] = "defaults"
                item.pop("stale", None)      # 描述文件里的默认值是推荐值，不是历史残留

            if f.get("type") == "loras":
                error = _lora_draft_error(fg, spec, resolved)
                if error:
                    item["lora_draft_error"] = error
                raw = item.get("default")
                if _is_lora_link(raw):
                    raw = None  # 节点连线，不是两个默认条目
                if inp_name == "lora_name" and not error:
                    native = ((fg.get(node_id) or {}).get("inputs") or {})
                    if "clip" not in native:
                        item["lora_model_only"] = True
                    if item.get("default_source") == "graph" and isinstance(raw, str) and raw:
                        # 原生标量是一个完整文件名，逗号不是栈分隔符。先还原双权重，再统一投影。
                        raw = [{"name": raw, "strength": native.get("strength_model", 1.0),
                                "clipStrength": native.get("strength_clip")}]
                try:
                    entries = parse_lora_specs(raw)
                except CliError:
                    entries = []
                    item["lora_error"] = "LoRA 默认值格式不合法"
                # 保持旧的启用项字符串列表；完整投影只出现在工作流详情，不进 public_fields。
                item["default"] = [
                    f"{e['name']}:{float(e['strength']):g}" for e in entries if e["active"]
                ]
                item["default_count"] = len(entries)
                item["default_items"] = dump_lora_specs(entries)
            fields.append(item)

        d["fields"] = fields
        d["defaults"] = spec.get("defaults", {})
        if variants(spec):
            d["variants"] = sorted(variants(spec))
            d["variant_field"] = spec.get("variant_field")
            d["default_variant"] = default_variant
        if isinstance(spec.get("custom_nodes"), list) and spec.get("custom_nodes"):
            safe_nodes = []
            for raw in spec["custom_nodes"][:50]:
                if not isinstance(raw, dict):
                    continue
                item = {}
                for k in ("name", "url", "used_by"):
                    val = raw.get(k)
                    if isinstance(val, str) and val.strip():
                        item[k] = val.strip()[:300]
                if item.get("url") and not item["url"].startswith(("https://", "http://")):
                    item.pop("url", None)
                if item:
                    safe_nodes.append(item)
            if safe_nodes:
                d["custom_nodes"] = safe_nodes
    else:
        d["field_keys"] = [f["key"] for f in spec.get("fields", [])]
    return d


def register(spec: dict, overwrite: bool = False, graph: dict | None = None) -> Path:
    """写入工作流描述（走 workflow_store 事务）；同名已存在时要求 overwrite。"""
    wf_id = str(spec.get("id") or "")
    if not valid_id(wf_id):
        raise CliError(
            E_BAD_PARAM,
            f"工作流 id 不合法：{wf_id!r}",
            hint="id 可用中文，但不能含路径分隔符/控制字符，最长 80 位，不能以 . 或 _ 开头",
        )
    from . import workflow_store

    layers = workflow_store.find_layers(wf_id)
    if len(layers) > 1:
        raise CliError(E_WF_INVALID, f"工作流 {wf_id} 在多层同时存在：{layers}")
    if layers and not overwrite:
        raise CliError(E_WF_INVALID, f"工作流 {wf_id} 已存在，覆盖请加 --force")
    if not layers and graph is None:
        api = Path(str(spec.get("api_file") or ""))
        candidate = api if api.is_absolute() else (_wf_dir() / api)
        if not candidate.is_file():
            raise CliError(E_WF_INVALID, f"新工作流 {wf_id} 缺少 graph")
    res = workflow_store.mutate(
        wf_id,
        "register" if not layers else "register_overwrite",
        create=not bool(layers),
        force=bool(overwrite),
        mutate_spec=lambda d: d.update(spec),
        mutate_graph=(lambda g: g.update(graph)) if graph is not None else None,
    )
    return Path(res["spec_path"])


def get_wf_file(wf_id: str) -> Path | None:
    """返回有效层 `workflows/<id>.json`（custom > root > builtin）。"""
    if not valid_id(wf_id):
        return None
    root = _wf_dir()
    for folder, _source in reversed(_wf_dirs()):
        target = folder / f"{wf_id}.json"
        if not target.is_file():
            continue
        try:
            rp = target.resolve()
            if rp == root.resolve() or rp.is_relative_to(root.resolve()):
                return rp
        except (OSError, ValueError):
            return None
    return None


@contextmanager
def spec_lock():
    """串行化对 workflows/*.json 的读-改-写（面板与 CLI 可能同时改）。"""
    with _write_lock:
        yield


def atomic_write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(json.dumps(data, ensure_ascii=False, indent=2))
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def public_fields(spec: dict, *, lora_options: list | None = None, include_image: bool = False) -> list[dict]:
    """插件 options 的安全投影：不含 api_file / graph / node / input / 文本默认值。"""
    out: list[dict] = []
    for f in spec.get("fields", []):
        t = f.get("type", "text")
        if t == "image" and not include_image:
            continue
        item: dict = {
            "key": f["key"],
            "label": f.get("label") or f["key"],
            "type": t,
        }
        if t == "select":
            opts = f.get("options")
            item["options"] = list(opts) if isinstance(opts, list) else []
        elif t == "loras":
            item["options"] = list(lora_options or [])
        elif t in ("int", "float", "seed"):
            for k in ("min", "max", "step"):
                if k in f:
                    item[k] = f[k]
            if isinstance(f.get("default"), (int, float, bool)):
                item["default"] = f["default"]
        elif t == "bool":
            if isinstance(f.get("default"), bool):
                item["default"] = f["default"]
        if isinstance(f.get("choices"), list) and f["choices"]:
            item["choices"] = [c for c in f["choices"] if isinstance(c, dict)][:100]
        if f.get("section"):
            item["section"] = str(f["section"])
        # text / textarea：只给键名与标签，绝不回传默认正文
        out.append(item)
    return out


def validate_param_shape(spec: dict, params: dict) -> None:
    """提交前做结构校验：键必须属于 fields，文本有长度上限，拒绝 None / 非法嵌套。

    类型/范围仍由 `coerce()` 负责；这里只保证不会把奇怪结构塞进图里。
    """
    if not isinstance(params, dict):
        raise CliError(E_BAD_PARAM, "params 必须是 JSON 对象")
    fmap = field_map(spec)
    unknown = sorted(set(params) - set(fmap))
    if unknown:
        raise CliError(
            E_BAD_PARAM,
            f"工作流 {spec['id']} 没有参数：{', '.join(unknown)}",
            hint="可用参数：" + ", ".join(sorted(fmap)),
        )
    vfield = None
    if variants(spec) and spec.get("variant_field"):
        vfield = variant_id(spec, params)
    for key, value in params.items():
        f = fmap[key]
        if vfield and not field_active(f, vfield):
            raise CliError(E_BAD_PARAM, f"参数 {key} 不适用于当前模式（{vfield}）")
        t = f.get("type", "text")
        if value is None:
            raise CliError(E_BAD_PARAM, f"{key} 不能是 null")
        choices = f.get("choices")
        if isinstance(choices, list) and choices:
            allowed = [c.get("value") for c in choices if isinstance(c, dict)]
            if not any(_choice_match(value, v) for v in allowed):
                raise CliError(
                    E_BAD_PARAM,
                    f"{key} 不在可选值内：{value!r}",
                    hint="可选值：" + ", ".join(
                        f"{c.get('value')}({c.get('label')})" for c in choices if isinstance(c, dict)
                    )[:300],
                )
        if t in ("text", "textarea", "string"):
            if not isinstance(value, str):
                raise CliError(E_BAD_PARAM, f"{key} 需要字符串")
            if len(value) > 200_000:
                raise CliError(E_BAD_PARAM, f"{key} 文本过长（上限 200000 字符）")
        elif t == "loras":
            if not isinstance(value, (str, list, dict)):
                raise CliError(E_BAD_PARAM, f"{key} 需要字符串 / 数组 / __value__ 对象")
        elif t == "image":
            if not isinstance(value, str):
                raise CliError(E_BAD_PARAM, f"{key} 需要图片引用字符串")
        elif t in ("int", "float", "seed", "bool", "select"):
            if isinstance(value, (dict, list, tuple)):
                raise CliError(E_BAD_PARAM, f"{key} 不支持嵌套结构")
            if t == "select" and not (isinstance(choices, list) and choices):
                opts = f.get("options")
                if isinstance(opts, list) and opts and value not in opts:
                    raise CliError(
                        E_BAD_PARAM,
                        f"{key} 不在可选值内：{value!r}",
                        hint="可选值：" + ", ".join(str(o) for o in opts[:30]),
                    )
        else:
            if isinstance(value, (dict, list, tuple)):
                raise CliError(E_BAD_PARAM, f"{key} 不支持嵌套结构")


def update_spec_file(wf_id: str, mutate) -> dict:
    """加锁读取 → mutate → 事务写回 → 刷新缓存（含备份）。"""
    from . import workflow_store

    res = workflow_store.mutate(wf_id, "update_spec", mutate_spec=mutate)
    return res["spec"]
