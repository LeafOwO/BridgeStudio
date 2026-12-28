"""单次提示词预览。来源按需调用，共享输出，不依赖队列或工作流。"""
from __future__ import annotations

from contextlib import contextmanager
import json
import re
import secrets

from .. import config, remote
from ..comfy import ComfyClient
from ..output import (CliError, E_BAD_PARAM, E_COMFY_DOWN, E_COMFY_HTTP,
                      E_COMFY_TIMEOUT, E_NOT_FOUND, emit_ok)
from . import prompt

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


def _request(client, endpoint, payload=None, *, limit=512 * 1024):
    # 只访问下方固定路由。限制解压后的大小，不向调用方透传上游异常正文。
    import requests

    try:
        with client._session.request(
            "GET" if payload is None else "POST", client.base_url + WARDROBE + endpoint,
            json=payload, allow_redirects=False, stream=True, timeout=client.timeout,
        ) as response:
            if response.status_code == 404:
                raise CliError(E_NOT_FOUND, "找不到衣橱 V6 接口，请检查当前 ComfyUI 的节点安装")
            if response.status_code != 200:
                raise CliError(E_COMFY_HTTP, f"衣橱接口返回 HTTP {response.status_code}")
            data = json.loads(client._bounded_bytes(response, limit))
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
    url = config.load()["comfy_url"]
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
        yield client, version


_DIRECTORIES = {"characters": "/characters", "scenes": "/scenes", "outfits": "/outfit-library"}


def _label(value):
    return value.strip()[:160] if isinstance(value, str) else ""


def _directory(client, kind, *, for_draw=False):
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
        item = dict(id=key, label=label, group=group)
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
    with _connection() as (client, version):
        items = _directory(client, kind)
        return dict(kind=kind, version=version, items=list(items.values()))


def _wardrobe(seed, options):
    selection = {}
    with _connection() as (client, version):
        # 目录缓存仅在当前批次内共享，禁止信任客户端提交的标签、分级和显示名。
        cache = options.get("_cache", {})
        for field, kind in (("character", "characters"), ("scene", "scenes")):
            if field not in options:
                continue
            key = options[field]
            if not isinstance(key, str) or not key or len(key) > 256:
                raise CliError(E_BAD_PARAM, "衣橱条目标识无效")
            cache_key = (client.base_url, version, kind)
            if cache_key not in cache:
                cache[cache_key] = _directory(client, kind, for_draw=True)
            item = cache[cache_key].get(key)
            if not item:
                raise CliError(E_BAD_PARAM, "所选条目已移除或不符合 SFW 范围，请刷新目录")
            selection[field] = dict(item)
        if "character" in selection and selection.get("scene", {}).get("no_role"):
            raise CliError(E_BAD_PARAM, "当前场景不保留角色，请清除角色或更换场景")
        payload = dict(section="all", seed=seed, nsfw_level="sfw",
                       role_pick="character" in selection, scene_pick=False)
        if "character" in selection:
            payload.update(force_role=selection["character"]["id"], duo_role_fill=False)
        if "scene" in selection:
            payload.update(pick_pool_mode="scene", pick_pool_ids=selection["scene"]["id"])
        result = _request(client, "/roll", payload)
    report = result.get("report")
    level = report.get("real_level") if isinstance(report, dict) else None
    if type(level) is not int or level != 0 or result.get("level", "sfw") != "sfw":
        raise CliError(E_COMFY_HTTP, "衣橱返回的实际分级缺失或超出本次预览范围")
    state = result.get("state")
    if "scene" in selection and (not isinstance(state, dict) or state.get("n_canon") != options["scene"]):
        raise CliError(E_COMFY_HTTP, "节点未确认所选场景，请刷新目录或清除场景")
    roles = report.get("role_full")
    expected = selection.get("character", {}).pop("_trigger", None)
    if "character" in selection and (not isinstance(roles, list) or not roles or (expected and expected not in roles)):
        raise CliError(E_COMFY_HTTP, "节点未确认角色，请刷新目录或清除角色")
    return {"text": result.get("text"), "summary": result.get("cn_summary", ""),
            "version": version, "real_level": level, "selection": selection}


# 来源名 -> 处理器、允许的附加字段。未选中的来源不会探测或联网。
SOURCES = {"pool": (_pool, {"pool"}), "wardrobe": (_wardrobe, {"character", "scene"})}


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
    parser.add_argument("--character", help="衣橱角色标签，仅 wardrobe 来源使用")
    parser.add_argument("--scene", help="衣橱 0 级场景 ID，仅 wardrobe 来源使用")
    parser.set_defaults(handler=run_preview)


def run_preview(args):
    body = {"source": args.source, "seed": args.seed}
    for key in ("pool", "character", "scene"):
        if getattr(args, key) is not None:
            body[key] = getattr(args, key)
    result = preview(body)
    emit_ok(result, human=f"{result['source']} · seed {result['seed']}\n{result['text']}",
            as_json=not args.human)
    return 0
