"""出图：提交 / 等待 / 一步到位。

三种入口共用同一套参数收集逻辑（`--set` / `--json-params` / `--params-file` /
`--prompt-file` / `--lora`）。提交前会跑插件的 `before_run` 钩子，钩子可就地
修改 payload 或返回一个新 payload。
"""

from __future__ import annotations

import json
import random
import sys
from pathlib import Path

from .. import plugins, registry
from ..comfy import ComfyClient
from ..output import CliError, E_BAD_PARAM, E_COMFY_DOWN, emit_ok
from . import run_api
from .run_api import _preflight


def register(sub, root):
    p = sub.add_parser("run", help="提交任务，返回 prompt_id")
    _gen_args(p, with_wait=False)
    p.set_defaults(handler=run_submit)

    w = sub.add_parser("wait", help="等指定 prompt_id 出图")
    w.add_argument("prompt_id")
    w.add_argument("--timeout", type=float, help="超时秒数，默认取 config.timeout_sec")
    w.add_argument("--json-stream", action="store_true", help="输出 NDJSON 事件流")
    w.add_argument("--progress", action="store_true", help="在 stderr 显示 N/M 步")
    w.set_defaults(handler=run_wait)

    rw = sub.add_parser("run-wait", help="提交并等待，一步到位")
    _gen_args(rw, with_wait=True)
    rw.set_defaults(handler=run_both)


def _gen_args(p, with_wait: bool):
    p.add_argument("wf", help="工作流 id，用 `comfyctl wf list` 查")
    p.add_argument("--set", action="append", default=[], metavar="K=V", help="逐项覆盖参数")
    p.add_argument("--json-params", help='整包参数 JSON，例：\'{"positive":"...","steps":30}\'')
    p.add_argument("--params-file", help="参数 JSON 文件（Windows cmd 下最稳）")
    p.add_argument("--prompt-file", help="把文件内容写进 prompt_slot 字段")
    p.add_argument(
        "--lora",
        action="append",
        default=[],
        metavar="NAME[:S]",
        help="本次临时 LoRA 栈，可重复，例：--lora 'moss_context_detaile_tweaker:0.7'",
    )
    p.add_argument("--random-seed", action="store_true", help="自动随机 seed")
    p.add_argument("--dry-run", action="store_true", help="只构建不提交，看参数和节点数")
    p.add_argument("--validate", action="store_true", help="提交前先对着 /object_info 预检（慢工作流建议开）")
    if with_wait:
        p.add_argument("--timeout", type=float)
        p.add_argument("--json-stream", action="store_true")
        p.add_argument("--progress", action="store_true", help="在 stderr 显示 N/M 步")
        p.add_argument(
            "--retry",
            type=int,
            default=0,
            help="ComfyUI 中途挂掉时自动重连并重投几次（默认 0 不重试）",
        )
        p.add_argument(
            "--reconnect",
            type=float,
            default=180,
            help="每次重投前最多等 ComfyUI 回来多少秒，默认 180",
        )


def _collect_params(args) -> dict:
    params: dict = {}

    pf = getattr(args, "params_file", None)
    if pf:
        fp = Path(pf)
        if not fp.exists():
            raise CliError(E_BAD_PARAM, f"参数文件不存在：{fp}")
        try:
            obj = json.loads(fp.read_text(encoding="utf-8-sig"))
        except json.JSONDecodeError as exc:
            raise CliError(E_BAD_PARAM, f"{fp.name} 不是合法 JSON：{exc}")
        if not isinstance(obj, dict):
            raise CliError(E_BAD_PARAM, "参数文件必须是 JSON 对象")
        params.update(obj)

    if getattr(args, "json_params", None):
        try:
            obj = json.loads(args.json_params)
        except json.JSONDecodeError as exc:
            raise CliError(E_BAD_PARAM, f"--json-params 不是合法 JSON：{exc}")
        if not isinstance(obj, dict):
            raise CliError(E_BAD_PARAM, "--json-params 必须是 JSON 对象")
        params.update(obj)

    for item in getattr(args, "set", []) or []:
        if "=" not in item:
            raise CliError(E_BAD_PARAM, f"--set 需要 K=V 形式，收到 {item!r}")
        k, v = item.split("=", 1)
        params[k.strip()] = v

    spec = registry.get(args.wf)

    lora_args = getattr(args, "lora", None)
    if lora_args:
        keys = {f["key"] for f in spec.get("fields", [])}
        if "lora_stack" not in keys:
            raise CliError(
                E_BAD_PARAM,
                f"工作流 {spec['id']} 没有 lora_stack 参数，不能用 --lora",
                hint="先用 `comfyctl wf show <id>` 看它有哪些字段。",
            )
        params["lora_stack"] = list(lora_args)

    if getattr(args, "prompt_file", None):
        slot = spec.get("prompt_slot")
        if not slot:
            raise CliError(E_BAD_PARAM, f"工作流 {spec['id']} 没定义 prompt_slot，不能用 --prompt-file")
        fp = Path(args.prompt_file)
        if not fp.exists():
            raise CliError(E_BAD_PARAM, f"找不到提示词文件：{fp}")
        params[slot] = fp.read_text(encoding="utf-8-sig").strip()

    if getattr(args, "random_seed", False):
        keys = {f["key"] for f in spec.get("fields", [])}
        for k in ("seed", "noise_seed"):
            if k in keys:
                params[k] = random.randint(0, 2**32 - 1)
                break

    return params


def _prepare(args) -> tuple[dict, dict, dict]:
    """CLI 与 Web / 插件共用 run_api.prepare_submission 的构建流程。"""
    params = _collect_params(args)
    prepared = run_api.prepare_submission(
        args.wf, params, dry_run=bool(getattr(args, "dry_run", False))
    )
    return prepared["spec"], prepared["graph"], prepared["params"]


def _summary(spec: dict, graph: dict, params: dict) -> dict:
    return {
        "workflow": spec["id"],
        "params": params,
        "nodes": len(graph),
        "submitted": False,
    }


def _emit_outputs(outputs: list[dict]) -> list[dict]:
    """给每个输出补上本地是否真的落盘 / 多大；文本输出原样带内容。"""
    out = []
    for item in outputs:
        row = dict(item)
        if row.get("path"):
            p = Path(row["path"])
            try:
                row["exists"] = p.is_file()
                row["size"] = p.stat().st_size if row["exists"] else None
            except OSError:
                row["exists"] = False
                row["size"] = None
        out.append(row)
    return out


def _human_outputs(res: dict) -> str:
    lines: list[str] = []
    for o in res.get("outputs") or []:
        if o.get("kind") == "text":
            lines.append(str(o.get("content", ""))[:2000])
        elif o.get("path"):
            lines.append(str(o["path"]))
    return "\n".join(lines)


def run_submit(args) -> int:
    spec, graph, params = _prepare(args)
    if args.dry_run:
        emit_ok(_summary(spec, graph, params) | {"graph_preview_nodes": list(graph)[:20]}, human=json.dumps(params, ensure_ascii=False), as_json=not args.human)
        return 0

    if getattr(args, "validate", False):
        _preflight(graph)

    c = ComfyClient()
    pid = c.submit(graph)
    emit_ok(
        {"prompt_id": pid, "workflow": spec["id"], "params": params},
        human=f"已提交 {spec['id']} → prompt_id={pid}",
        as_json=not args.human,
    )
    return 0


def _progress_ticker(holder: dict):
    """返回给 wait(on_tick) 用的回调：步数变化时往 stderr 打一行。

    `holder["pid"]` 用字典持有，重投换了 prompt_id 时进度条能跟着走。
    """
    from . import progress

    progress.start()
    last = -1

    def tick(elapsed: float, pos: int) -> None:
        nonlocal last
        snap = progress.snapshot(holder.get("pid"))
        if snap.get("max") and snap.get("value") != last:
            last = snap["value"]
            import sys as _sys

            print(chr(13) + f"进度 {snap['value']}/{snap['max']} 步（{snap['percent']}%）", end="", file=_sys.stderr, flush=True)

    return tick


_TERMINAL_EVENTS = ("done", "error", "cancelled", "timeout")


def _stream_finish(prompt_id: str, workflow: str, event: dict) -> None:
    """NDJSON 流到终态时补一次 after_run —— 与非流式 `wait` 的钩子语义对齐。"""
    plugins.run_hooks(
        "after_run",
        {
            "workflow": workflow,
            "prompt_id": prompt_id,
            "event": event.get("event"),
            "result": {
                "prompt_id": prompt_id,
                "workflow": workflow,
                "status": event.get("event"),
                "outputs": event.get("outputs") or [],
                "images": event.get("images") or [],
            },
        },
    )


def run_wait(args) -> int:
    c = ComfyClient()
    if args.json_stream:
        for ev in c.iter_events(args.prompt_id, timeout=args.timeout):
            print(json.dumps(ev, ensure_ascii=False), flush=True)
            name = ev.get("event")
            if name in _TERMINAL_EVENTS:
                _stream_finish(args.prompt_id, "", ev)
                return 0 if name == "done" else 1
        return 1

    on_tick = _progress_ticker({"pid": args.prompt_id}) if getattr(args, "progress", False) else None
    try:
        res = c.wait(args.prompt_id, timeout=args.timeout, on_tick=on_tick)
    except CliError as exc:
        if exc.code == E_COMFY_DOWN:
            raise CliError(
                exc.code,
                exc.message,
                hint=("ComfyUI 中途退出，队列在它的进程内存里，这个 prompt_id 已经作废。"
                      "要自动重连重投请改用 `run-wait <wf> --retry 1`。"),
                data=exc.data,
            )
        raise
    if on_tick:
        print("", file=sys.stderr)
    outputs = _emit_outputs(res.get("outputs") or [])
    res["outputs"] = outputs
    res["images"] = [o for o in outputs if o.get("kind") == "image"]
    plugins.run_hooks("after_run", {"prompt_id": args.prompt_id, "result": res})
    emit_ok(res, human=_human_outputs(res), as_json=not args.human)
    return 0


def _wait_alive(c: ComfyClient, limit: float) -> float | None:
    """等 ComfyUI 回来；回来返回等待秒数，超过 limit 返回 None。"""
    import time as _time

    t0 = _time.time()
    while _time.time() - t0 < limit:
        if c.alive():
            return _time.time() - t0
        _time.sleep(2)
    return None


def _submit_and_wait(c: ComfyClient, graph: dict, timeout, on_tick, retries: int,
                     reconnect: float, holder: dict | None = None) -> tuple[str, dict, list[dict]]:
    """提交 + 等待；ComfyUI 进程中途死掉时按 retries 重连重投。

    队列和 prompt_id 都存在 ComfyUI 进程内存里，进程一死这批 id 就作废了，
    只能拿同一张图重新提交 —— 这里就是替调用方做这件事。
    """
    attempts: list[dict] = []
    pid = c.submit(graph)
    if holder is not None:
        holder["pid"] = pid
    while True:
        try:
            return pid, c.wait(pid, timeout=timeout, on_tick=on_tick), attempts
        except CliError as exc:
            if exc.code != E_COMFY_DOWN:
                raise
            if retries <= 0:
                exc.hint = (
                    exc.hint + " 队列在进程内存里，这个 prompt_id 已经作废；"
                    "要自动重投请用 `run-wait <wf> --retry 1`。"
                ).strip()
                raise
            retries -= 1
            if on_tick:
                print("", file=sys.stderr)
            waited = _wait_alive(c, reconnect)
            if waited is None:
                raise CliError(
                    E_COMFY_DOWN,
                    f"ComfyUI 挂了，等了 {reconnect:.0f}s 也没回来",
                    hint="先 `comfyctl up` 或看 .state/logs 里的启动日志，再重跑；已完成的尝试见 data.attempts。",
                    data={"attempts": attempts, "lost_prompt_id": pid},
                )
            old = pid
            pid = c.submit(graph)
            if holder is not None:
                holder["pid"] = pid
            attempts.append({
                "attempt": len(attempts) + 1,
                "old_prompt_id": old,
                "new_prompt_id": pid,
                "downtime_sec": round(waited, 1),
            })


def run_both(args) -> int:
    spec, graph, params = _prepare(args)
    if args.dry_run:
        emit_ok(_summary(spec, graph, params), human=json.dumps(params, ensure_ascii=False), as_json=not args.human)
        return 0

    if getattr(args, "validate", False):
        _preflight(graph)

    c = ComfyClient()
    retry = max(0, int(getattr(args, "retry", 0) or 0))
    reconnect = float(getattr(args, "reconnect", 180) or 180)
    attempts: list[dict] = []

    if args.json_stream:
        pid = c.submit(graph)
        print(json.dumps({"event": "submitted", "prompt_id": pid, "workflow": spec["id"]}, ensure_ascii=False), flush=True)
        for ev in c.iter_events(pid, timeout=args.timeout):
            print(json.dumps(ev, ensure_ascii=False), flush=True)
            name = ev.get("event")
            if name in _TERMINAL_EVENTS:
                _stream_finish(pid, spec["id"], ev)
                return 0 if name == "done" else 1
        return 1

    on_tick = _progress_ticker({"pid": None}) if getattr(args, "progress", False) else None
    pid, res, attempts = _submit_and_wait(c, graph, args.timeout, on_tick, retry, reconnect)
    if on_tick:
        print("", file=sys.stderr)
    res["prompt_id"] = pid
    res["workflow"] = spec["id"]
    res["params"] = params
    if attempts:
        res["resubmits"] = attempts
    outputs = _emit_outputs(res.get("outputs") or [])
    res["outputs"] = outputs
    res["images"] = [o for o in outputs if o.get("kind") == "image"]
    plugins.run_hooks("after_run", {"workflow": spec["id"], "prompt_id": pid, "result": res})
    emit_ok(res, human=_human_outputs(res), as_json=not args.human)
    return 0
