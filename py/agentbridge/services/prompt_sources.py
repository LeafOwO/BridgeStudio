"""单次提示词预览。来源按需调用，共享输出，不依赖队列或工作流。"""
from __future__ import annotations

from contextlib import contextmanager
import base64
import io
import json
import re
import secrets
import time

from .. import config, remote
from ..comfy import ComfyClient
from ..output import (CliError, E_BAD_PARAM, E_COMFY_DOWN, E_COMFY_HTTP,
                      E_COMFY_TIMEOUT, E_NOT_FOUND, emit_ok)
from . import prompt, prompt_tuning

MAX_SEED = 2**53 - 1
WARDROBE = "/anima-wardrobe-v6"


def _pool(seed, options):
    pool = options.get("pool")
    if not isinstance(pool, str) or not pool.strip():
        raise CliError(E_BAD_PARAM, "请选择一个本地提示词池")
    try:
        item = prompt.random_scene(pool, seed=seed)
    except (CliError, OSError, ValueError, TypeError, IndexError, AttributeError, KeyError):
        raise CliError(E_NOT_FOUND, "本地池为空、不可用或格式不正确，请检查池配置") from None
    return {"text": item["caption"], "summary": str(item.get("name") or "")}


def _request(client, endpoint, payload=None, *, limit=512 * 1024, binary=False):
    # 只访问下方固定路由。限制解压后的大小，不向调用方透传上游异常正文。
    import requests

    try:
        with client._session.request(
            "GET" if payload is None else "POST", client.base_url + WARDROBE + endpoint,
            json=payload, allow_redirects=False, stream=True, timeout=2 if binary else client.timeout,
        ) as response:
            if response.status_code == 404:
                raise CliError(E_NOT_FOUND, "找不到衣橱 V6 接口，请检查当前 ComfyUI 的节点安装")
            if response.status_code != 200:
                raise CliError(E_COMFY_HTTP, f"衣橱接口返回 HTTP {response.status_code}")
            raw = client._bounded_bytes(response, limit)
            if binary:
                return raw
            data = json.loads(raw)
            if not isinstance(data, dict):
                raise ValueError
            return data
    except requests.Timeout:
        raise CliError(E_COMFY_TIMEOUT, "衣橱预览超时，请稍后重试") from None
    except requests.RequestException:
        raise CliError(E_COMFY_DOWN, "无法连接本机 ComfyUI，请检查当前实例") from None
    except (ValueError, RecursionError):
        raise CliError(E_COMFY_HTTP, "衣橱接口未返回有效的 JSON 对象") from None


@contextmanager
def _connection():
    cfg = config.load()
    url = cfg["comfy_url"]
    if not remote.parse_target(url)["loopback"]:
        raise CliError("forbidden", "衣橱预览只支持本机回环地址")
    with ComfyClient(base_url=url, timeout=8) as client:
        client._session.trust_env = False
        health = _request(client, "/health")
        version = health.get("version")
        levels = health.get("levels")
        if (health.get("ok") is not True or not isinstance(version, str)
                or not re.fullmatch(r"6\.[0-9]+\.[0-9]+", version)
                or not isinstance(levels, list) or "sfw" not in levels):
            raise CliError(E_COMFY_HTTP, "当前衣橱版本或分级接口不兼容")
        yield client, version, cfg.get("active_instance")


_DIRECTORIES = {"characters": "/characters", "scenes": "/scenes", "outfits": "/outfit-library"}


def _label(value):
    return value.strip()[:160] if isinstance(value, str) else ""


_THUMBS = {
    "characters": ("/thumb/", r"[a-z0-9_]{1,120}"),
    "scenes": ("/scene-thumb/", r"sc_[a-z0-9_]{1,80}"),
    "outfits": ("/outfit-thumb/", r"[a-z0-9_]{1,80}"),
}


def _thumb_path(kind, key, flag):
    prefix, pattern = _THUMBS[kind]
    slug = flag if kind == "characters" else (key if flag is True else None)
    if isinstance(slug, str) and re.fullmatch(pattern, slug):
        return prefix + slug


def _directory(client, kind, *, for_draw=False, for_thumbs=False):
    raw = _request(client, _DIRECTORIES[kind], limit=4 * 1024 * 1024)
    rows = raw.get(kind)
    if not isinstance(rows, list) or len(rows) > 12000:
        raise CliError(E_COMFY_HTTP, "衣橱目录格式或大小不受支持")
    groups = raw.get("works" if kind == "characters" else "categories")
    names = {_label(g.get("id")): _label(g.get("zh")) for g in groups if isinstance(g, dict)} \
        if isinstance(groups, list) else {}
    entries = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        key = row.get("tag" if kind == "characters" else "id")
        if not isinstance(key, str) or not key.strip() or len(key) > 256 or re.search(r"[\x00-\x1f,|;]", key):
            continue
        if kind == "characters" and "level" in row and (type(row["level"]) is not int or row["level"] != 0):
            continue
        label = _label(row.get("zh")) or _label(row.get("name")) or key
        if kind == "characters":
            group = names.get(_label(row.get("work_id"))) or _label(row.get("work"))
        else:
            if type(row.get("level")) is not int or row["level"] != 0:
                continue
            if kind == "scenes":
                group = " · ".join(filter(None, [_label(row.get("theme")), _label(row.get("season"))]))
            else:
                category = _label(row.get("cat"))
                group = names.get(category) or category
        path = _thumb_path(kind, key, row.get("thumb"))
        if for_thumbs:
            entries[key] = path
            continue
        item = dict(id=key, label=label, group=group)
        if not for_draw:
            if path:
                item["thumb"] = True
            aliases = [_label(row.get(k)) for k in ("name", "work", "work_zh", "place", "bg")]
            alias = " · ".join(dict.fromkeys(a for a in aliases if a and a not in (label, key, group)))
            if alias:
                item["alias"] = alias[:240]
        if kind == "characters" and for_draw:
            trigger = row.get("trigger")
            if isinstance(trigger, str) and trigger.strip():
                item["_trigger"] = trigger.strip()
        if kind == "outfits":
            item["active"] = key == raw.get("active")
        if kind == "scenes":
            item["no_role"] = bool(row.get("no_role") or (row.get("manual") and not row.get("role_ok")))
        entries[key] = item
    return entries


def directory(body):
    kind = body.get("kind") if isinstance(body, dict) else None
    if not isinstance(kind, str) or kind not in _DIRECTORIES or set(body) != {"kind"}:
        raise CliError(E_BAD_PARAM, "请选择角色、场景或服装目录")
    with _connection() as (client, version, _):
        items = _directory(client, kind)
        return dict(kind=kind, version=version, items=list(items.values()))


def _small_image(data):
    # 只解码受限的单帧位图，重新编码去除元数据，绝不返回上游原始字节。
    from PIL import Image

    try:
        with Image.open(io.BytesIO(data), formats=("JPEG", "PNG", "WEBP")) as image:
            if max(image.size) > 2048 or image.width * image.height > 2097152 or getattr(image, "is_animated", False):
                return None
            image.thumbnail((240, 180))
            with image.convert("RGB") as rgb, io.BytesIO() as buf:
                rgb.info.clear()
                rgb.save(buf, format="JPEG", quality=83)
                return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode("ascii")
    except (Image.DecompressionBombError, OSError, ValueError, SyntaxError):
        return None


def thumbnails(body):
    kind = body.get("kind") if isinstance(body, dict) else None
    ids = body.get("ids") if isinstance(body, dict) else None
    if (not isinstance(kind, str) or kind not in _DIRECTORIES or set(body) != {"kind", "ids"}
            or not isinstance(ids, list) or not 1 <= len(ids) <= 6
            or any(not isinstance(i, str) or not 1 <= len(i) <= 256 for i in ids)
            or len(set(ids)) != len(ids)):
        raise CliError(E_BAD_PARAM, "每次请选择 1 到 6 个不同的目录条目")
    images = {}
    with _connection() as (client, _, _):
        paths = _directory(client, kind, for_thumbs=True)
        deadline = time.monotonic() + 5
        for key in ids:
            if time.monotonic() >= deadline:
                break
            if not paths.get(key):
                continue
            try:
                data = _request(client, paths[key], binary=True, limit=1024 * 1024)
                image = _small_image(data)
            except (CliError, ImportError):
                continue
            if image:
                images[key] = image
    return {"images": images}


def _wardrobe(seed, options):
    selection = {}
    if "tune" in options and options["tune"] is not True:
        raise CliError(E_BAD_PARAM, "微调开关无效")
    tuning = any(k in options for k in ("tune", "weights", "locks"))
    ids = options.get("characters", [])
    if "characters" in options and ("character" in options or not isinstance(ids, list)
            or not 1 <= len(ids) <= 4 or any(not isinstance(key, str) for key in ids)
            or len(set(ids)) != len(ids)):
        raise CliError(E_BAD_PARAM, "请选择 1 至 4 位不同角色，不能同时指定单角色与角色列表")
    if "character" in options:
        ids = [options["character"]]
    chosen = []
    expected = []
    with _connection() as (client, version, instance):
        # 目录缓存仅在当前批次内共享，禁止信任客户端提交的标签、分级和显示名。
        cache = options.get("_cache", {})
        target = (instance, client.base_url, version)
        if cache.setdefault("target", target) != target:
            raise CliError(E_COMFY_HTTP, "预览期间衣橱实例或版本已变化，请重新预览")

        def lookup(kind, key):
            if not isinstance(key, str) or not key or len(key) > 256 or key != key.strip():
                raise CliError(E_BAD_PARAM, "衣橱条目标识无效")
            if kind not in cache:
                cache[kind] = _directory(client, kind, for_draw=True)
            item = cache[kind].get(key)
            if not item:
                raise CliError(E_BAD_PARAM, "所选条目已移除或不符合 SFW 范围，请刷新目录")
            return dict(item)

        for key in ids:
            item = lookup("characters", key)
            expected.append(item.pop("_trigger", None))
            chosen.append(item)
        if len(ids) > 1:
            if not all(expected) or len(set(expected)) != len(ids):
                raise CliError(E_BAD_PARAM, "所选角色触发词缺失或重复，请重新选择")
            selection["characters"] = chosen
        elif ids:
            selection["character"] = chosen[0]
        if "scene" in options:
            selection["scene"] = lookup("scenes", options["scene"])
        if ids and selection.get("scene", {}).get("no_role"):
            raise CliError(E_BAD_PARAM, "当前场景不保留角色，请清除角色或更换场景")
        payload = dict(section="all", seed=seed, nsfw_level="sfw", role_pick=bool(ids), scene_pick=False)
        if len(ids) > 1:
            payload.update(selected_roles="|".join(ids), duo_role_fill=False)
        elif ids:
            payload.update(force_role=ids[0], duo_role_fill=False)
        if "scene" in selection:
            payload.update(pick_pool_mode="scene", pick_pool_ids=selection["scene"]["id"])
        if tuning:
            if "tuning" not in cache:
                cache["tuning"] = prompt_tuning.fields(_request(client, "/contract"),
                                                       _request(client, "/roll-options"))
            fields = cache["tuning"]
            knobs, pinned = prompt_tuning.prepare(target, fields, options)
            if pinned or options.get("weights"):
                payload["weights_json"] = knobs
                selection.update(locked=pinned, weights=options.get("weights", {}))
        result = _request(client, "/roll", payload)
    report = result.get("report")
    level = report.get("real_level") if isinstance(report, dict) else None
    if type(level) is not int or level != 0 or result.get("level", "sfw") != "sfw":
        raise CliError(E_COMFY_HTTP, "衣橱返回的实际分级缺失或超出本次预览范围")
    state = result.get("state")
    if "scene" in selection and (not isinstance(state, dict) or state.get("n_canon") != options["scene"]):
        raise CliError(E_COMFY_HTTP, "节点未确认所选场景，请刷新目录或清除场景")
    roles = report.get("role_full")
    if ids and (not isinstance(roles, list) or len(roles) != len(ids)
                or any(not isinstance(r, str) or not r.strip() for r in roles)
                or (all(expected) and roles != expected)):
        raise CliError(E_COMFY_HTTP, "节点未确认角色，请刷新目录或清除角色")
    output = {"text": result.get("text"), "summary": result.get("cn_summary", ""),
              "version": version, "real_level": level, "selection": selection}
    if tuning:
        if any(not isinstance(state, dict) or state.get(k) != v for k, v in pinned.items()):
            raise CliError(E_COMFY_HTTP, "衣橱未保留锁定值，请调整角色、场景或解除部分锁定")
        if options.get("tune"):
            output["tuning"] = prompt_tuning.capture(target, fields, state)
    return output


# 来源名 -> 处理器、允许的附加字段。未选中的来源不会探测或联网。
SOURCES = {
    "pool": (_pool, {"pool"}),
    "wardrobe": (_wardrobe, {"character", "characters", "scene", "tune", "weights", "locks"}),
}


def catalog():
    return {"pools": [{"id": pid, "label": str(meta.get("label") or pid)}
                      for pid, meta in prompt._pool_registry().items()]}


def preview(body, *, directory_cache=None):
    if not isinstance(body, dict) or not isinstance(body.get("source"), str):
        raise CliError(E_BAD_PARAM, "请选择提示词来源")
    source = body["source"]
    if source not in SOURCES:
        raise CliError(E_BAD_PARAM, "未知的提示词来源")
    draw, allowed = SOURCES[source]
    if body.keys() - allowed - {"source", "seed"}:
        raise CliError(E_BAD_PARAM, "此来源不支持指定参数")
    seed = body.get("seed")
    if seed is None:
        seed = secrets.randbelow(MAX_SEED + 1)
    if type(seed) is not int or not 0 <= seed <= MAX_SEED:
        raise CliError(E_BAD_PARAM, f"抽词种子须为 0 到 {MAX_SEED} 的整数")
    options = {key: body[key] for key in allowed if key in body}
    if source == "wardrobe" and directory_cache is not None:
        options["_cache"] = directory_cache
    result = draw(seed, options)
    text, summary = result["text"], result["summary"]
    if (not isinstance(text, str) or not text.strip() or "\0" in text or len(text) > 32000
            or not isinstance(summary, str) or len(summary) > 32000):
        raise CliError("invalid_preview", "提示词为空、过长或格式不正确")
    return {"source": source, "seed": seed, **result}


def register(sub):
    parser = sub.add_parser("preview", help="单次预览本地池或本机衣橱 V6，不入队")
    parser.add_argument("--source", required=True, choices=sorted(SOURCES))
    parser.add_argument("--pool", help="本地池 ID，仅 pool 来源使用")
    parser.add_argument("--seed", type=int, help="非负抽词种子，省略时随机生成")
    parser.add_argument("--character", action="append", help="衣橱角色标签，可重复指定，最多 4 位")
    parser.add_argument("--scene", help="衣橱 0 级场景 ID，仅 wardrobe 来源使用")
    parser.set_defaults(handler=run_preview)


def run_preview(args):
    body = {"source": args.source, "seed": args.seed}
    for key in ("pool", "character", "scene"):
        if getattr(args, key) is not None:
            value = getattr(args, key)
            if key == "character" and isinstance(value, list):
                if len(value) > 1:
                    body["characters"] = value
                    continue
                value = value[0]
            body[key] = value
    result = preview(body)
    emit_ok(result, human=f"{result['source']} · seed {result['seed']}\n{result['text']}",
            as_json=not args.human)
    return 0
