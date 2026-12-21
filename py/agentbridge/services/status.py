"""环境状态与进程控制：status / up / free。

`status` 是 AI 判断"现在能不能出图"的唯一入口，所以它必须永远返回 ok：
工作流描述写坏、ComfyUI 掉线都只体现在字段里，不抛异常。
"""

from __future__ import annotations

import subprocess
import time
from pathlib import Path

from .. import config
from ..comfy import ComfyClient
from ..output import CliError, E_COMFY_DOWN, emit_ok


def register(sub, root):
    p = sub.add_parser("status", help="健康检查：ComfyUI / 队列 / 显卡 / 已注册工作流")
    p.add_argument("--full", action="store_true", help="额外拉 /object_info 统计模型数量")
    p.set_defaults(handler=run_status)

    u = sub.add_parser("up", help="启动 ComfyUI（用 config 里的 comfy_start_bat）")
    u.add_argument("--wait", type=float, default=90, help="最多等多少秒，默认 90")
    u.set_defaults(handler=run_up)

    f = sub.add_parser("free", help="卸载模型并释放显存")
    f.set_defaults(handler=run_free)


def _human_status(d: dict) -> str:
    lines = [f"ComfyUI : {'UP' if d['comfy_up'] else 'DOWN'}  ({d['comfy_url']})"]
    if d["comfy_up"]:
        lines.append(f"队列    : {d['queue']['running']} 运行 / {d['queue']['pending']} 排队")
        if d.get("device"):
            lines.append(f"显卡    : {d['device']}  显存{d.get('vram', '?')}")
    lines.append(f"工作流  : {d['workflow_count']} 个  {', '.join(d['workflows'])}")
    for bad in d.get("invalid_workflows") or []:
        lines.append(f"  ✗ {bad['file']}: {bad['error']}")
    lines.append(f"输出目录: {d['output_dir']}  {'' if d['output_dir_exists'] else '（不存在！）'}")
    return "\n".join(lines)


def collect(full: bool = False) -> dict:
    from .. import registry

    c = ComfyClient()
    cfg = config.load()
    up = c.alive()
    d: dict = {
        "comfy_url": c.base_url,
        "comfy_up": up,
        "output_dir": str(config.output_dir()),
        "output_dir_exists": config.output_dir().exists(),
        "config_path": cfg["_config_path"],
    }

    if up:
        stats = c.system_stats()
        devices = stats.get("devices") or []
        dev = devices[0] if devices else {}
        d["device"] = dev.get("name")
        vram_total = dev.get("vram_total")
        vram_free = dev.get("vram_free")
        if vram_total:
            used = max(0.0, (vram_total - vram_free) / 1024**3)
            d["vram"] = f"空闲 {vram_free/1024**3:.1f}G / 共 {vram_total/1024**3:.1f}G"
            d["vram_used_gb"] = round(used, 2)
        d["vram_total_gb"] = round(vram_total / 1024**3, 2) if vram_total else None
        d["vram_free_gb"] = round(vram_free / 1024**3, 2) if vram_free else None
        d["comfy_version"] = (stats.get("system") or {}).get("comfyui_version")

        q = c.queue()
        d["queue"] = {
            "running": len(q.get("queue_running") or []),
            "pending": len(q.get("queue_pending") or []),
        }
        running = q.get("queue_running") or []
        if running:
            d["current_prompt_id"] = str(running[0][1]) if len(running[0]) > 1 else None

        if full:
            info = c.object_info_for(["CheckpointLoaderSimple", "UNETLoader", "LoraLoader"])
            d["counts"] = {
                "checkpoints": len(((info.get("CheckpointLoaderSimple") or {}).get("input") or {}).get("required", {}).get("ckpt_name", [None, None])[0] or []),
                "unets": len(((info.get("UNETLoader") or {}).get("input") or {}).get("required", {}).get("unet_name", [None, None])[0] or []),
                "loras": len(((info.get("LoraLoader") or {}).get("input") or {}).get("required", {}).get("lora_name", [None, None])[0] or []),
            }
    else:
        d["queue"] = {"running": 0, "pending": 0}

    try:
        wfs = registry.load_all()
        d["workflows"] = sorted(wfs)
        d["workflow_count"] = len(wfs)
        d["invalid_workflows"] = registry.load_errors()
    except CliError as exc:
        d["workflows"] = []
        d["workflow_count"] = 0
        d["workflow_error"] = exc.message

    return d


def run_status(args) -> int:
    d = collect(full=args.full)
    emit_ok(d, human=_human_status(d), as_json=not args.human)
    return 0


def _tail_log(path: Path | None, lines: int = 30) -> str:
    """读启动日志的最后几行；读不到就返回空串（不因为它再抛一次错）。"""
    if not path:
        return ""
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    tail = [ln for ln in text.splitlines() if ln.strip()][-lines:]
    return "\n".join(tail)


def run_up(args) -> int:
    c = ComfyClient()
    if c.alive():
        emit_ok({"already_running": True, "comfy_url": c.base_url}, human="ComfyUI 已经在跑", as_json=not args.human)
        return 0

    raw = str(config.load().get("comfy_start_bat") or "").strip()
    if not raw:
        raise CliError(
            E_COMFY_DOWN,
            "配置里没有 comfy_start_bat，无法启动 ComfyUI",
            hint="在 config.json 里填启动脚本的绝对路径，或手动启动 ComfyUI 后重试。",
        )
    bat = Path(raw)
    if (not bat.is_absolute() or bat.suffix.lower() not in (".bat", ".cmd")
            or any(ch in str(bat) for ch in '\r\n\x00"&|<>^%')):
        raise CliError(
            E_BAD_PARAM,
            "comfy_start_bat 必须是绝对 .bat/.cmd 路径且不含 shell 元字符",
            hint="检查 config.json 的 comfy_start_bat。",
        )
    if not bat.is_file():
        raise CliError(E_COMFY_DOWN, f"启动脚本不存在：{bat}", hint="检查 config.json 的 comfy_start_bat。")

    # 日志落到 .state/logs：脱离控制台后仍然能拿到真实报错，超时不再是黑箱
    log_path = config.state_dir("logs") / f"comfy_start_{time.strftime('%Y%m%d_%H%M%S')}.log"
    flags = 0
    for name in ("CREATE_NEW_PROCESS_GROUP", "DETACHED_PROCESS"):
        flags |= getattr(subprocess, name, 0)
    log_f = None
    try:
        try:
            log_f = open(log_path, "wb")
        except OSError:
            log_f = None
        subprocess.Popen(
            ["cmd", "/c", str(bat)],
            cwd=str(bat.parent),
            stdin=subprocess.DEVNULL,
            stdout=log_f if log_f else subprocess.DEVNULL,
            stderr=subprocess.STDOUT if log_f else subprocess.DEVNULL,
            creationflags=flags,
        )
    finally:
        if log_f:
            log_f.close()

    started = time.time()
    while time.time() - started < args.wait:
        if ComfyClient().alive():
            elapsed = time.time() - started
            emit_ok(
                {"started": True, "elapsed": round(elapsed, 1), "comfy_url": c.base_url,
                 "log": str(log_path)},
                human=f"ComfyUI 已启动（{elapsed:.0f}s），日志 {log_path.name}",
                as_json=not args.human,
            )
            return 0
        time.sleep(2)

    tail = _tail_log(log_path)
    raise CliError(
        "comfy_timeout",
        f"等了 {args.wait:.0f}s 还没起来",
        hint=("启动日志尾部：\n" + tail) if tail else
             f"看启动脚本 {bat} 的窗口有没有报错；模型加载慢时可以用 --wait 加大。",
        data={"log": str(log_path), "tail": tail},
    )


def run_free(args) -> int:
    c = ComfyClient()
    if not c.alive():
        raise CliError(E_COMFY_DOWN, "ComfyUI 没在跑，无需释放显存")
    c.free_memory()
    emit_ok({"freed": True}, human="已请求 ComfyUI 释放显存", as_json=not args.human)
    return 0
