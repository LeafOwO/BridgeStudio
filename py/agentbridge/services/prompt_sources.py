"""单次提示词预览。来源按需调用，共享输出，不依赖队列或工作流。"""
from __future__ import annotations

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


def _request(client, endpoint, payload=None):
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
            data = json.loads(client._bounded_bytes(response, 512 * 1024))
            if not isinstance(data, dict):
                raise ValueError
            return data
    except requests.Timeout:
        raise CliError(E_COMFY_TIMEOUT, "衣橱预览超时，请稍后重试") from None
    except requests.RequestException:
        raise CliError(E_COMFY_DOWN, "无法连接本机 ComfyUI，请检查当前实例") from None
    except (ValueError, RecursionError):
        raise CliError(E_COMFY_HTTP, "衣橱接口未返回有效的 JSON 对象") from None


def _wardrobe(seed, options):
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
        result = _request(client, "/roll", {
            "section": "all", "seed": seed, "nsfw_level": "sfw",
            "role_pick": False, "scene_pick": False,
        })
    report = result.get("report")
    level = report.get("real_level") if isinstance(report, dict) else None
    if type(level) is not int or level != 0:
        raise CliError(E_COMFY_HTTP, "衣橱返回的实际分级缺失或超出本次预览范围")
    return {"text": result.get("text"), "summary": result.get("cn_summary", ""),
            "version": version, "real_level": level}


# 来源名 -> 处理器、允许的附加字段。未选中的来源不会探测或联网。
SOURCES = {"pool": (_pool, {"pool"}), "wardrobe": (_wardrobe, set())}


def catalog():
    return {"pools": [{"id": pid, "label": str(meta.get("label") or pid)}
                      for pid, meta in prompt._pool_registry().items()]}


def preview(body):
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
    result = draw(seed, {key: body[key] for key in allowed if key in body})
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
    parser.set_defaults(handler=run_preview)


def run_preview(args):
    body = {"source": args.source, "seed": args.seed}
    if args.pool is not None:
        body["pool"] = args.pool
    result = preview(body)
    emit_ok(result, human=f"{result['source']} · seed {result['seed']}\n{result['text']}",
            as_json=not args.human)
    return 0
