"""批量出图：抽 N 条不重复的随机词，一次排进 ComfyUI 队列，再回看每张图用了哪条词。

去重三层：池内已用记账（`.state/pools/<pool>_used.json`）→ 批内 id →
批内正文 md5。批次落盘在 `.state/batches/`，`batch show` 能还原每一张图的提示词。
"""

from __future__ import annotations

import hashlib
import json
import random
import re
import time
import uuid
from pathlib import Path

from .. import config, registry
from ..comfy import ComfyClient
from ..output import CliError, E_BAD_PARAM, E_COMFY_DOWN, E_WF_INVALID, emit_ok
from .prompt import _scenes, render

MAX_BATCH = 50
POOL_EXHAUSTED = "pool_exhausted"
BATCH_NOT_FOUND = "batch_not_found"



def _used_path(pool_id: str) -> Path:
    text = str(pool_id or "").strip()
    if (not text or len(text) > 120 or text in (".", "..") or ".." in text
            or any(ch in text for ch in '/\\:') or any(ord(ch) < 32 or ord(ch) == 127 for ch in text)
            or Path(text).name != text or text.endswith((".", " "))):
        raise CliError(E_BAD_PARAM, f"池 id 不合法：{pool_id!r}")
    base = config.state_dir("pools")
    target = base / f"{text}_used.json"
    try:
        if target.resolve().parent != base.resolve():
            raise CliError(E_BAD_PARAM, f"池 id 不合法：{pool_id!r}")
    except OSError:
        raise CliError(E_BAD_PARAM, f"池 id 不合法：{pool_id!r}") from None
    return target


def load_used(pool_id: str) -> list[str]:
    p = _used_path(pool_id)
    if not p.exists():
        return []
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return [str(x) for x in (data.get("used") or [])]
    except Exception:
        return []


def save_used(pool_id: str, ids: list[str]) -> None:
    p = _used_path(pool_id)
    registry.atomic_write_json(
        p, {"pool": pool_id, "count": len(ids), "used": ids}
    )


def reset_used(pool_id: str) -> int:
    p = _used_path(pool_id)
    n = len(load_used(pool_id))
    p.unlink(missing_ok=True)
    return n



def _hash(text: str) -> str:
    return hashlib.md5(text.encode("utf-8")).hexdigest()[:12]


def pick(
    pool_id: str,
    count: int,
    cast: str | None = None,
    character: str | None = None,
    allow_reuse: bool = False,
    seed: int | None = None,
) -> list[dict]:
    """从池里抽 count 条互不重复的场景。已用记账跨批生效。"""
    if count < 1:
        raise CliError(E_BAD_PARAM, "count 至少为 1")
    if count > MAX_BATCH:
        raise CliError(E_BAD_PARAM, f"一次最多 {MAX_BATCH} 张", hint="分批跑，或把 --count 调小。")

    scenes, _meta = _scenes(pool_id)
    if cast:
        scenes = [s for s in scenes if str(s.get("cast", "")).lower() == cast.lower()]
        if not scenes:
            raise CliError(E_BAD_PARAM, f"池 {pool_id} 里没有 cast={cast} 的条目")

    used = [] if allow_reuse else load_used(pool_id)
    used_set = {str(x) for x in used}
    fresh = [s for s in scenes if str(s.get("id")) not in used_set]

    if len(fresh) < count:
        raise CliError(
            POOL_EXHAUSTED,
            f"池 {pool_id} 只剩 {len(fresh)} 条可用，要 {count} 条",
            hint=f"可以先重置记账：`comfyctl batch reset --pool {pool_id}`，或加 --allow-reuse 允许重复。",
            data={"pool": pool_id, "available": len(fresh), "requested": count},
        )

    rnd = random.Random(seed) if seed is not None else random
    rnd.shuffle(fresh)

    out: list[dict] = []
    seen: set[str] = set()
    for scene in fresh:
        if len(out) >= count:
            break
        caption = render(scene, character)
        h = _hash(caption)
        if h in seen:
            continue
        seen.add(h)
        out.append({"scene": scene, "caption": caption, "hash": h})

    if len(out) < count:
        raise CliError(
            POOL_EXHAUSTED,
            f"去重后只凑出 {len(out)} 条，要 {count} 条",
            hint="调小 --count，或用 --allow-reuse。",
        )
    return out



def _batch_dir() -> Path:
    return config.state_dir("batches")


def _batch_path(batch_id: str) -> Path:
    safe = "".join(c for c in batch_id if c.isalnum() or c in "_-")
    return _batch_dir() / f"{safe}.json"


def save_batch(batch: dict) -> Path:
    p = _batch_path(batch["id"])
    registry.atomic_write_json(p, batch)
    return p


def load_batch(batch_id: str) -> dict:
    p = _batch_path(batch_id)
    if not p.exists():
        raise CliError(BATCH_NOT_FOUND, f"找不到批次 {batch_id}", data={"available": list_batches()})
    return json.loads(p.read_text(encoding="utf-8"))


def list_batches(limit: int = 20) -> list[dict]:
    files = sorted(_batch_dir().glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    out = []
    for f in files[:limit]:
        try:
            b = json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            continue
        jobs = b.get("jobs") or []
        out.append(
            {
                "id": b.get("id"),
                "workflow": b.get("workflow"),
                "pool": b.get("pool"),
                "created": b.get("created"),
                "total": len(jobs),
                "done": sum(1 for j in jobs if j.get("status") in ("done", "empty")),
                "failed": sum(1 for j in jobs if j.get("status") == "failed"),
            }
        )
    return out



def _parse_params(raw_file: str | None, raw_json: str | None) -> dict:
    params: dict = {}
    if raw_file:
        p = Path(raw_file)
        if not p.exists():
            raise CliError(E_BAD_PARAM, f"参数文件不存在：{p}")
        try:
            obj = json.loads(p.read_text(encoding="utf-8-sig"))
        except json.JSONDecodeError as exc:
            raise CliError(E_BAD_PARAM, f"{p.name} 不是合法 JSON：{exc}")
        if not isinstance(obj, dict):
            raise CliError(E_BAD_PARAM, "参数文件必须是 JSON 对象")
        params.update(obj)
    if raw_json:
        try:
            obj = json.loads(raw_json)
        except json.JSONDecodeError as exc:
            raise CliError(E_BAD_PARAM, f"--json-params 不是合法 JSON：{exc}")
        if not isinstance(obj, dict):
            raise CliError(E_BAD_PARAM, "--json-params 必须是 JSON 对象")
        params.update(obj)
    return params


def gen_picks(count: int, gen_kwargs: dict, engine: str = "anima") -> list[dict]:
    """用随机词引擎抽 count 条互不重复的正文。"""
    if count < 1:
        raise CliError(E_BAD_PARAM, "count 至少为 1")
    if count > MAX_BATCH:
        raise CliError(E_BAD_PARAM, f"一次最多 {MAX_BATCH} 张", hint="分批跑，或把 --count 调小。")
    draw = None
    if engine == "moss":
        from .mossgen import draw_moss

        draw = draw_moss
    else:
        from .animav4 import R

        draw = R.draw

    items: list[dict] = []
    seen: set[str] = set()
    tries = 0
    max_tries = count * 8
    while len(items) < count and tries < max_tries:
        tries += 1
        res = draw(seed=-1, **gen_kwargs)
        text = res.get("text") or ""
        h = _hash(text)
        if h in seen:
            continue
        seen.add(h)
        items.append(
            {
                "scene": {
                    "id": "gen_" + h,
                    "name": res.get("level_label") or "random",
                    "cast": "gen",
                },
                "caption": text,
                "hash": h,
            }
        )
    if not items:
        raise CliError("gen_failed", "生成器没有产出任何内容")
    return items


def build_jobs(
    workflow: str,
    pool_id: str,
    count: int,
    params: dict,
    cast: str | None = None,
    character: str | None = None,
    allow_reuse: bool = False,
    seed: int | None = None,
    picks: list[dict] | None = None,
) -> dict:
    """把抽好的提示词组装成批次对象（还没提交）。"""
    spec = registry.get(workflow)
    slot = spec.get("prompt_slot")
    if not slot:
        raise CliError(E_WF_INVALID, f"工作流 {workflow} 没有 prompt_slot，不能批量出图")

    if picks is None:
        picks = pick(pool_id, count, cast=cast, character=character, allow_reuse=allow_reuse, seed=seed)
    # 精确到毫秒 + 4 位随机，避免同一秒内两次 batch 互相覆盖
    batch_id = time.strftime("b_%Y%m%d_%H%M%S") + f"_{int(time.time() * 1000) % 1000:03d}{uuid.uuid4().hex[:4]}"

    jobs = []
    for i, item in enumerate(picks, 1):
        jobs.append(
            {
                "index": i,
                "scene_id": item["scene"].get("id"),
                "scene_name": item["scene"].get("name"),
                "cast": item["scene"].get("cast"),
                "caption": item["caption"],
                "hash": item["hash"],
                "status": "pending",
                "prompt_id": None,
                "images": [],
            }
        )

    return {
        "id": batch_id,
        "workflow": workflow,
        "prompt_slot": slot,
        "pool": pool_id,
        "count": len(jobs),
        "params": params,
        "created": int(time.time()),
        "character": character,
        "jobs": jobs,
    }


def submit(batch: dict, continue_on_error: bool = False) -> dict:
    """逐条提交到 ComfyUI；单条失败记进 job["error"]，默认就地停止。"""
    from . import run_api
    from .. import plugins
    from .run import _stage_images  # 延迟导入：run 那边也用 batch 之外的同一套落图逻辑

    spec = registry.get(batch["workflow"])
    has_variants = bool(registry.variants(spec))
    graph_template = registry.load_graph(spec)
    slot = batch["prompt_slot"]
    client = ComfyClient()
    remote = plugins.current_remote()
    base_raw = dict(batch.get("params") or {})
    if remote and not plugins.is_loopback(str(remote)):
        run_api.validate_remote_images(spec, base_raw, remote)
    # image 字段的图只传一次，N 条共用同一份引用（defaults 里的路径也要过一遍）
    base_params = _stage_images(
        spec, {**(spec.get("defaults") or {}), **base_raw}, remote=remote
    )

    for job in batch["jobs"]:
        if job["status"] != "pending":
            continue
        params = dict(base_params)
        params[slot] = job["caption"]
        try:
            registry.validate_param_shape(spec, {**dict(batch.get("params") or {}), slot: job["caption"]})
            template = registry.load_graph(spec, params) if has_variants else graph_template
            graph = registry.apply_values(template, spec, params)
            job["prompt_id"] = client.submit(graph)
            job["status"] = "queued"
        except CliError as exc:
            job["status"] = "failed"
            job["error"] = {"code": exc.code, "message": exc.message, "hint": exc.hint}
            if not continue_on_error:
                break

    batch["submitted"] = int(time.time())
    save_batch(batch)
    return batch


def refresh(batch: dict, client: ComfyClient | None = None) -> dict:
    """把已排队的任务同步成 done / empty / error / failed。

    关键点：ComfyUI 执行报错时 history 里有记录但没有图片，
    必须看 `status_str`，否则失败会被误记成 "empty"（看起来像成功）。
    """
    c = client or ComfyClient()
    changed = False
    final = ("done", "empty", "failed", "error", "cancelled")
    for job in batch["jobs"]:
        if job["status"] in final:
            continue
        pid = job.get("prompt_id")
        if not pid:
            continue
        hist = c.history(pid)
        if not hist:
            continue
        status_of = getattr(c, "history_status", None) or ComfyClient.history_status
        state, detail = status_of(hist)
        if state == "cancelled":
            job["status"] = "cancelled"
            job["error"] = {"code": "comfy_interrupted", "message": "任务被中断", "hint": detail}
            changed = True
            continue
        if state == "error":
            job["status"] = "failed"
            job["error"] = {"code": "comfy_execution_error", "message": "ComfyUI 执行失败", "hint": detail}
            changed = True
            continue
        outputs = c.extract_outputs(hist) if hasattr(c, "extract_outputs") else c.extract_images(hist)
        job["outputs"] = outputs
        job["images"] = [
            {
                "path": i.get("path", ""),
                "url": i.get("url", ""),
                "filename": i.get("filename", ""),
            }
            for i in outputs if i.get("kind") == "image"
        ]
        job["status"] = "done" if outputs else "empty"
        changed = True
    if changed:
        save_batch(batch)
    return batch


def wait(batch_id: str, timeout: float | None = None, interval: float = 3.0) -> dict:
    batch = load_batch(batch_id)
    cfg = config.load()
    timeout = timeout if timeout is not None else float(cfg["timeout_sec"]) * 2
    started = time.time()
    client = ComfyClient()

    while True:
        batch = refresh(batch, client)
        # 只等待真正已提交（有 prompt_id）且未终结的任务；提交中途失败留下的
        # pending 项没有 prompt_id，不能被 wait() 死等。
        left = [j for j in batch["jobs"]
                if j["status"] not in ("done", "empty", "failed", "error", "cancelled")
                and j.get("prompt_id")]
        if not left:
            batch["finished"] = int(time.time())
            save_batch(batch)
            return batch
        if time.time() - started > timeout:
            batch["timed_out"] = True
            batch["left"] = len(left)
            save_batch(batch)
            return batch
        time.sleep(interval)



def summarize(batch: dict) -> dict:
    """汇总一个批次的状态；failed 包含 ComfyUI 执行失败，不再和 empty 混在一起。"""
    jobs = batch.get("jobs") or []
    return {
        "batch_id": batch["id"],
        "workflow": batch.get("workflow"),
        "pool": batch.get("pool"),
        "count": len(jobs),
        "done": sum(1 for j in jobs if j.get("status") == "done"),
        "empty": sum(1 for j in jobs if j.get("status") == "empty"),
        "failed": sum(1 for j in jobs if j.get("status") in ("failed", "error")),
        "pending": sum(1 for j in jobs if j.get("status") in ("pending", "queued")),
        "timed_out": bool(batch.get("timed_out")),
        "jobs": [
            {
                "index": j.get("index"),
                "scene_id": j.get("scene_id"),
                "scene_name": j.get("scene_name"),
                "hash": j.get("hash"),
                "status": j.get("status"),
                "prompt_id": j.get("prompt_id"),
                "images": j.get("images") or [],
                **({"error": j["error"]} if j.get("error") else {}),
            }
            for j in jobs
        ],
    }


# ---------------- CLI ----------------

def register(sub, root):
    p = sub.add_parser("batch", help="批量出图：N 条不重复提示词一次排队")
    sp = p.add_subparsers(dest="batch_action", required=True)

    r = sp.add_parser("run", help="从场景池抽 N 条，全部提交到 ComfyUI")
    r.add_argument("--pool", required=True, help="随机池 id，见 `prompt pools`")
    r.add_argument("--count", type=int, required=True, help="出几张（1-50）")
    r.add_argument("--wf", required=True, help="工作流 id，见 `wf list`")
    r.add_argument("--cast", help="按 cast 过滤：single / pair / trio / w2 / w3")
    r.add_argument("--character", help="替换 [CHARACTER] 占位符")
    r.add_argument("--allow-reuse", action="store_true", help="允许抽已经用过的条目")
    r.add_argument("--seed", type=int, help="随机种子")
    r.add_argument("--params-file", help="参数 JSON 文件")
    r.add_argument("--json-params", help="整包参数 JSON")
    r.add_argument("--dry-run", action="store_true", help="只抽不提交、不记账")
    r.add_argument("--continue-on-error", action="store_true", help="某条失败后继续提交剩下的")
    r.set_defaults(handler=run_batch)

    gg = sp.add_parser("gen", help="用 V6 生成器抽 N 条不重复提示词并排队")
    gg.add_argument("--wf", required=True)
    gg.add_argument("--count", type=int, required=True, help="出几张（1-50）")
    gg.add_argument("--level", default="sfw", help="sfw / suggestive / explicit / hardcore / extreme / any")
    gg.add_argument("--tag-cap", default="自动", help="tag 数量上限")
    gg.add_argument("--role", help="强制角色")
    gg.add_argument("--work", help="按作品 IP 限定角色")
    gg.add_argument("--outfit-style", default="随机")
    gg.add_argument("--no-role-pick", action="store_true")
    gg.add_argument("--scene-pick", action="store_true")
    gg.add_argument("--breast-size", default="不指定")
    gg.add_argument("--disable", help="关掉整段，逗号分隔")
    gg.add_argument("--gen-json", help='额外生成参数，JSON：{"weights":..., "locks":...}')
    gg.add_argument("--params-file", help="参数 JSON 文件")
    gg.add_argument("--json-params", help="整包参数 JSON")
    gg.add_argument("--continue-on-error", action="store_true")
    gg.add_argument("--dry-run", action="store_true", help="只抽不提交")
    gg.add_argument("--engine", default="anima", choices=["anima", "moss"])
    gg.add_argument("--person-mode", default="自动", choices=["自动", "强制单人", "强制多人", "群交转触手"])
    gg.add_argument("--output-mode", default="词条", choices=["词条", "散文"])
    gg.add_argument("--comp-mode", default="默认", choices=["默认", "壁纸"])
    gg.set_defaults(handler=run_batch_gen)

    w = sp.add_parser("wait", help="等批次跑完")
    w.add_argument("batch_id")
    w.add_argument("--timeout", type=float, help="超时秒数，默认 config.timeout_sec × 2")
    w.add_argument("--json-stream", action="store_true", help="输出 NDJSON 进度")
    w.set_defaults(handler=run_wait_batch)

    l = sp.add_parser("list", help="最近的批次")
    l.add_argument("--limit", type=int, default=10)
    l.set_defaults(handler=run_list)

    rs = sp.add_parser("resume", help="ComfyUI 重启导致队列丢失后，把没跑完的条目重新排队")
    rs.add_argument("batch_id")
    rs.set_defaults(handler=run_resume)

    s = sp.add_parser("show", help="批次详情（每张图用了哪条提示词）")
    s.add_argument("batch_id")
    s.add_argument("--captions", action="store_true", help="连同提示词一起打印")
    s.set_defaults(handler=run_show)

    t = sp.add_parser("reset", help="清空某个池的已用记账")
    t.add_argument("--pool", required=True)
    t.set_defaults(handler=run_reset)


def _human_jobs(batch: dict, with_caption: bool = False) -> str:
    lines = []
    for j in batch["jobs"]:
        mark = {"done": "✓", "empty": "!", "failed": "✗", "queued": "…", "pending": "·"}.get(j["status"], "?")
        line = f"{mark} #{j['index']:<3} {str(j.get('scene_name') or '-')[:18]:<20} {j['hash']}  {j['status']}"
        lines.append(line)
        if with_caption:
            lines.append("    " + j["caption"].replace("\n", " ")[:160])
    return "\n".join(lines)


def _placeholders(batch: dict) -> list[str]:
    found: set[str] = set()
    for job in batch.get("jobs") or []:
        for m in re.findall(r"\[[A-Z_]+\]", job.get("caption") or ""):
            found.add(m)
    return sorted(found)


def _warn_placeholders(batch: dict, out: dict) -> None:
    ph = _placeholders(batch)
    if ph:
        out["warnings"] = [f"提示词里还有占位符 {ph}，用 --character 替换后再提交。"]


def run_batch(args) -> int:
    params = _parse_params(args.params_file, args.json_params)
    batch = build_jobs(
        workflow=args.wf,
        pool_id=args.pool,
        count=args.count,
        params=params,
        cast=args.cast,
        character=args.character,
        allow_reuse=args.allow_reuse,
        seed=args.seed,
    )

    hashes = [j["hash"] for j in batch["jobs"]]
    if len(set(hashes)) != len(hashes):
        raise CliError("duplicate_prompts", "这批里有重复提示词，换个 seed 或换池", data={"hashes": hashes})

    if args.dry_run:
        out = summarize(batch)
        out["dry_run"] = True
        _warn_placeholders(batch, out)
        human = f"[dry-run] {batch['count']} 条，哈希全部唯一\n" + _human_jobs(batch)
        if out.get("warnings"):
            human += "\n\n⚠ " + out["warnings"][0]
        emit_ok(out, human=human, as_json=not args.human)
        return 0

    batch = submit(batch, continue_on_error=args.continue_on_error)

    ok_ids = [str(j["scene_id"]) for j in batch["jobs"] if j["status"] == "queued"]
    if ok_ids:
        used = load_used(args.pool)
        merged = list(dict.fromkeys(used + ok_ids))
        save_used(args.pool, merged)

    out = summarize(batch)
    out["next"] = f"用 `comfyctl batch wait {batch['id']}` 等结果"
    _warn_placeholders(batch, out)
    human = (
        f"批次 {batch['id']}：{out['pending']} 条已排队"
        + (f"，{out['failed']} 条失败" if out["failed"] else "")
        + "\n"
        + _human_jobs(batch)
        + f"\n\n等结果：comfyctl batch wait {batch['id']}"
    )
    if out.get("warnings"):
        human += "\n⚠ " + out["warnings"][0]
    emit_ok(out, human=human, as_json=not args.human)
    return 0 if out["failed"] == 0 else 1


def run_batch_gen(args) -> int:
    """抽 N 条不重复随机词并排队；anima / moss 两套引擎参数分开组装。"""
    from importlib.util import find_spec
    if find_spec(__package__ + '.animav4') is None:
        raise CliError('not_found', '当前安装未包含随机引擎。请导入自己的工作流或配置随机池。')
    from .animav4 import R
    from .prompt import _split_ids

    params = _parse_params(args.params_file, args.json_params)

    extra: dict = {}
    if args.gen_json:
        try:
            obj = json.loads(args.gen_json)
        except json.JSONDecodeError as exc:
            raise CliError(E_BAD_PARAM, f"--gen-json 不是合法 JSON：{exc}")
        if isinstance(obj, dict):
            extra = obj

    engine = getattr(args, "engine", "anima")
    if engine == "moss":
        from .mossgen import R as MOSS_R

        gen_kwargs: dict = {
            "level": args.level,
            "tag_cap": args.tag_cap,
            "force_role": str(args.role or "").strip(),
            "role_works": str(args.work or "").strip(),
            "outfit_style": args.outfit_style,
            "role_pick": not args.no_role_pick,
            "scene_pick": bool(args.scene_pick),
            "breast_size": args.breast_size,
            "output_mode": getattr(args, "output_mode", "词条"),
            "person_mode": getattr(args, "person_mode", "自动"),
            "comp_mode": getattr(args, "comp_mode", "默认"),
            "weights_json": json.dumps(extra.get("weights") or {}, ensure_ascii=False)
            if isinstance(extra.get("weights"), dict)
            else str(extra.get("weights") or ""),
        }
        if args.disable:
            gen_kwargs["enabled_sections"] = set(MOSS_R.section_ids()) - _split_ids(args.disable)
        for k, v in extra.items():
            if k in ("weights", "level", "tag_cap", "output_mode", "person_mode", "comp_mode"):
                continue
            gen_kwargs[k] = v
    else:
        gen_kwargs = {
            "level": args.level,
            "tag_cap": args.tag_cap,
            "force_role": str(args.role or "").strip(),
            "role_works": str(args.work or "").strip(),
            "outfit_style": args.outfit_style,
            "role_pick": not args.no_role_pick,
            "scene_pick": bool(args.scene_pick),
            "breast_size": args.breast_size,
        }
        if args.disable:
            gen_kwargs["enabled_sections"] = set(R.section_ids()) - _split_ids(args.disable)
        for k, v in extra.items():
            gen_kwargs[k] = R.parse_weights(v) if k == "weights" else v

    picks = gen_picks(args.count, gen_kwargs, engine=engine)
    batch = build_jobs(args.wf, "gen", args.count, params, picks=picks)
    batch["gen"] = {k: v for k, v in gen_kwargs.items() if k != "enabled_sections"}
    batch["engine"] = engine

    hashes = [j["hash"] for j in batch["jobs"]]
    if len(set(hashes)) != len(hashes):
        raise CliError("duplicate_prompts", "这批里有重复提示词，换个档位再抽", data={"hashes": hashes})

    if getattr(args, "dry_run", False):
        out = summarize(batch)
        out["dry_run"] = True
        _warn_placeholders(batch, out)
        emit_ok(
            out,
            human=f"[dry-run] {batch['count']} 条，哈希全部唯一\n" + _human_jobs(batch),
            as_json=not args.human,
        )
        return 0

    batch = submit(batch, continue_on_error=args.continue_on_error)
    out = summarize(batch)
    out["next"] = f"用 `comfyctl batch wait {batch['id']}` 等结果"
    human = f"批次 {batch['id']}：{out['pending']} 条已排队" + (
        f"，{out['failed']} 条失败" if out["failed"] else ""
    )
    human += "\n" + _human_jobs(batch) + f"\n\n等结果：comfyctl batch wait {batch['id']}"
    emit_ok(out, human=human, as_json=not args.human)
    return 0 if out["failed"] == 0 else 1


def run_wait_batch(args) -> int:
    if args.json_stream:
        batch = load_batch(args.batch_id)
        started = time.time()
        timeout = args.timeout if args.timeout is not None else float(config.load()["timeout_sec"]) * 2
        client = ComfyClient()
        while True:
            batch = refresh(batch, client)
            s = summarize(batch)
            print(
                json.dumps(
                    {
                        "event": "tick",
                        "elapsed": round(time.time() - started, 1),
                        "done": s["done"],
                        "failed": s["failed"],
                        "pending": s["pending"],
                    },
                    ensure_ascii=False,
                ),
                flush=True,
            )
            if s["pending"] == 0:
                print(json.dumps({"event": "done", **s}, ensure_ascii=False), flush=True)
                return 0
            if time.time() - started > timeout:
                print(json.dumps({"event": "timeout", **s}, ensure_ascii=False), flush=True)
                return 1
            time.sleep(3)

    batch = wait(args.batch_id, timeout=args.timeout)
    out = summarize(batch)
    human = (
        f"批次 {out['batch_id']}：成功 {out['done']} / 无图 {out['empty']} / 失败 {out['failed']}"
        + (f" / 待完成 {out['pending']}" if out["pending"] else "")
        + ("\n（等待超时，还有任务没跑完）" if out["timed_out"] else "")
        + "\n"
        + _human_jobs(batch)
    )
    emit_ok(out, human=human, as_json=not args.human)
    return 0 if out["pending"] == 0 and out["failed"] == 0 else 1


def run_resume(args) -> int:
    """ComfyUI 进程挂掉会把队列一起带走，但批次账本还在 `.state/batches/`。

    这里把「账本上还写着 queued、但 ComfyUI 既不在队列也没有 history」的条目打回
    pending 再重投一次；已经出图的条目不动。
    """
    batch = load_batch(args.batch_id)
    client = ComfyClient()
    if not client.alive():
        raise CliError(E_COMFY_DOWN, f"连不上 ComfyUI：{client.base_url}",
                       hint="先 `comfyctl status` / `comfyctl up`，起来后再 resume。")

    q = client.queue() or {}
    live_ids = {
        str(item[1])
        for item in (q.get("queue_running") or []) + (q.get("queue_pending") or [])
        if len(item) > 1
    }

    reset = 0
    for job in batch["jobs"]:
        if job.get("status") not in ("queued", "running"):
            continue
        pid = str(job.get("prompt_id") or "")
        if pid and (pid in live_ids or client.history(pid)):
            continue
        job["status"] = "pending"
        job["prompt_id"] = None
        reset += 1

    if reset:
        batch = submit(batch, continue_on_error=True)

    out = summarize(batch)
    out["reset"] = reset
    out["next"] = f"用 `comfyctl batch wait {batch['id']}` 等结果"
    human = f"批次 {batch['id']}：重投 {reset} 条，现在待完成 {out['pending']} 条"
    emit_ok(out, human=human, as_json=not args.human)
    return 0 if out["failed"] == 0 else 1


def run_list(args) -> int:
    items = list_batches(args.limit)
    human = "\n".join(
        f"{i['id']:<20} {i['workflow']:<8} {i['pool']:<12} {i['done']}/{i['total']}"
        + (f"，失败 {i['failed']}" if i["failed"] else "")
        for i in items
    ) or "（还没有批次）"
    emit_ok({"count": len(items), "batches": items}, human=human, as_json=not args.human)
    return 0


def run_show(args) -> int:
    batch = load_batch(args.batch_id)
    out = summarize(batch)
    if args.captions:
        out["captions"] = [{"index": j["index"], "caption": j["caption"]} for j in batch["jobs"]]
    human = f"批次 {batch['id']} · {batch['workflow']} · {batch['pool']} · {len(batch['jobs'])} 条\n"
    human += _human_jobs(batch, with_caption=args.captions)
    emit_ok(out, human=human, as_json=not args.human)
    return 0


def run_reset(args) -> int:
    n = reset_used(args.pool)
    emit_ok(
        {"pool": args.pool, "cleared": n},
        human=f"池 {args.pool} 的已用记账已清空（{n} 条）",
        as_json=not args.human,
    )
    return 0
