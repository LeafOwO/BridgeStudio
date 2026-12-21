"""队列控制：查看 / 中断 / 清空待执行。

`interrupt` 打断正在跑的那一个；`clear` 只清 pending，不动正在跑的。
"""

from __future__ import annotations

import math
import re
import threading
from itertools import islice

from ..comfy import ComfyClient
from ..output import CliError, emit_ok
from . import queue_memory


def register(sub, root):
    q = sub.add_parser("queue", help="查看正在跑和排队中的任务")
    q.set_defaults(handler=run_queue)

    i = sub.add_parser("interrupt", help="中断当前正在执行的任务")
    i.set_defaults(handler=run_interrupt)

    c = sub.add_parser("clear", help="清空排队中的任务（不动正在跑的）")
    c.set_defaults(handler=run_clear)

    x = sub.add_parser("cancel", help="取消指定任务（运行中须上游支持定向取消，不自动全局中断）")
    x.add_argument("prompt_id")
    x.set_defaults(handler=run_cancel)


def _shape(q: dict) -> dict:
    running = q.get("queue_running") or []
    pending = q.get("queue_pending") or []

    def one(item):
        if not isinstance(item, (list, tuple)) or len(item) < 2 or not _valid_id(item[1]):
            return {"prompt_id": None, "nodes": None}
        try:
            return {
                "prompt_id": str(item[1]),
                "nodes": len(item[2]) if len(item) > 2 and isinstance(item[2], dict) else None,
            }
        except Exception:
            return {"prompt_id": None, "nodes": None}

    return {
        "running": [one(x) for x in running],
        "pending": [one(x) for x in pending],
        "pending_count": len(pending),
    }


def snapshot():
    return _shape(ComfyClient(timeout=6).queue())


def run_queue(args) -> int:
    d = snapshot()
    human = f"运行中 {len(d['running'])} 个 · 排队 {d['pending_count']} 个"
    if d["running"]:
        human += "\n" + "\n".join(f"运行中：{x.get('prompt_id')}" for x in d["running"])
    if d["pending"]:
        human += "\n" + "\n".join(f"第 {i+1} 位：{x.get('prompt_id')}" for i, x in enumerate(d["pending"][:10]))
    emit_ok(d, human=human, as_json=not args.human)
    return 0


def run_interrupt(args) -> int:
    ComfyClient().interrupt()
    emit_ok({"interrupted": True}, human="已发送中断请求", as_json=not args.human)
    return 0


def confirm_removed(client, ids) -> list[str]:
    """删除请求后核对：不在队列且没有历史记录，才同步标记为已取消。"""
    if not ids:
        return []
    try:
        q = _shape(client.queue())
    except Exception:
        return []
    live = {row["prompt_id"] for row in (*q["running"], *q["pending"]) if row.get("prompt_id")}
    marked = []
    for pid in ids:
        if pid in live:
            continue
        try:
            if client.history(pid):
                continue
        except Exception:
            continue
        if queue_memory.mark_cancelled(pid):
            marked.append(pid)
    return marked


def run_clear(args) -> int:
    c = ComfyClient()
    q = _shape(c.queue())
    ids = [x["prompt_id"] for x in q["pending"] if x.get("prompt_id")]
    if ids:
        c.delete_queued(ids)
        confirm_removed(c, ids)
    emit_ok(
        {"removed": len(ids), "ids": ids},
        human=f"已移除 {len(ids)} 条排队任务",
        as_json=not args.human,
    )
    return 0


def cancel(pid: str) -> dict:
    """定向取消绝不降级成无条件的全局中断。"""
    if not pid or not all(ch.isalnum() or ch in '-_' for ch in pid):
        raise CliError('bad_param', '请选择队列中的任务 ID')
    c = ComfyClient()
    if c.has_jobs_api():
        if c.cancel_job(pid):
            queue_memory.mark_cancelled(pid)
            return {'cancelled': pid, 'state': 'cancelled', 'api': 'jobs'}
        status = (c.job(pid) or {}).get('status')
        if status in ('completed', 'failed', 'cancelled'):
            return {'cancelled': False, 'state': status, 'prompt_id': pid}
    rows = _shape(c.queue())
    if any(row['prompt_id'] == pid for row in rows['pending']):
        c.delete_queued([pid])
        confirm_removed(c, [pid])
        return {'cancelled': pid, 'state': 'pending'}
    if any(row['prompt_id'] == pid for row in rows['running']):
        raise CliError('unsupported', '上游未确认定向取消。如需中断当前任务，请单独使用全局中断。')
    raise CliError('not_found', '队列中没有该任务，请刷新列表')


def run_cancel(args) -> int:
    data = cancel(args.prompt_id)
    emit_ok(data, human=f"{args.prompt_id} · {data['state']}", as_json=not args.human)
    return 0


_ID = re.compile(r'[A-Za-z0-9_-]{1,200}')
_cancelling: set[str] = set()
_cancel_lock = threading.Lock()


def _valid_id(value):
    return isinstance(value, str) and _ID.fullmatch(value) is not None


def _require_id(pid):
    if not _valid_id(pid):
        raise CliError('bad_param', '请选择一个有效的任务 ID')


def payload_id(payload):
    if not isinstance(payload, dict) or payload.keys() != {'prompt_id'}:
        raise CliError('bad_param', '只接受单个 prompt_id')
    return payload['prompt_id']


def _lookup_queue(client, pid):
    """Use the raw snapshot, never a cached job status, position or display prefix."""
    data = client.queue()
    match = None
    for key, state in (('queue_running', 'running'), ('queue_pending', 'pending')):
        rows = data.get(key) if isinstance(data, dict) else None
        if not isinstance(rows, list):
            raise CliError('bad_queue', '队列快照不完整')
        for row in rows:
            if (not isinstance(row, (list, tuple)) or len(row) < 2 or
                    not isinstance(row[1], str) or not row[1]):
                raise CliError('bad_queue', '队列条目不完整')
            if row[1] == pid:
                if match is not None:
                    raise CliError('bad_queue', '任务 ID 重复或状态冲突')
                match = state, row[2] if len(row) > 2 else None
    return match or (None, None)


def _history(client, pid):
    record = client.history(pid)
    if not isinstance(record, dict) or record.get('prompt_id', pid) != pid:
        raise CliError('bad_history', '历史记录异常')
    prompt = record.get('prompt')
    if isinstance(prompt, (list, tuple)) and len(prompt) > 1:
        if prompt[1] != pid:
            raise CliError('bad_history', '历史记录 ID 不一致')
        prompt = prompt[2] if len(prompt) > 2 else None
    return record, prompt


def detail(pid: str, *, timeout=8) -> dict:
    """Only the selected task's actual API prompt, never session/form defaults."""
    _require_id(pid)
    try:
        client = ComfyClient(timeout=timeout)
        record, graph = _history(client, pid)
        if not record:
            state, graph = _lookup_queue(client, pid)
            if state:
                return _project(pid, 'queued' if state == 'pending' else state, 'queue', graph)
            # The task may have finished between the first history and queue reads.
            record, graph = _history(client, pid)
        if not record:
            return _project(pid, 'unknown', 'none', None)
        status = record.get('status') or {}
        raw = status.get('status_str')
        state = {'success': 'done', 'error': 'error', 'cancelled': 'cancelled'}.get(raw, 'finished')
        if state == 'error' and any(isinstance(m, (tuple, list)) and m and m[0] == 'execution_interrupted'
                                    for m in status.get('messages') or []):
            state = 'cancelled'
        return _project(pid, state, 'history', graph)
    except Exception as exc:
        # Upstream errors may contain raw node inputs, paths and embedded media.
        raise CliError('job_detail_failed', '任务详情读取失败，请刷新重试') from exc


def cancel_pending(pid: str) -> dict:
    """Pending-only operation. A failed write may still have reached ComfyUI: never retry."""
    _require_id(pid)

    def result(state, phase):
        return {'prompt_id': pid, 'state': state, 'phase': phase, 'cancelled': state == 'removed'}

    with _cancel_lock:
        if pid in _cancelling:
            return result('uncertain', 'in_flight')
        _cancelling.add(pid)
    phase = 'before'
    try:
        client = ComfyClient(timeout=6)
        state, _ = _lookup_queue(client, pid)
        if state == 'running':
            return result('running', phase)
        if state != 'pending':
            history, _ = _history(client, pid)
            return result('finished' if history else 'not_found', phase)

        # No jobs/cancel (could stop a running job), interrupt, clear or bulk fallback.
        phase = 'delete'
        try:
            client.delete_queued([pid])
        except Exception:
            acknowledged = False
        else:
            acknowledged = True
            phase = 'after'
        state, _ = _lookup_queue(client, pid)
        if state:
            return result(state, phase)
        history, _ = _history(client, pid)
        if history:
            return result('finished', phase)
        # ComfyUI does not return a deletion count. Report observed removal only
        # after a successful request and both independent absence checks.
        final = result('removed' if acknowledged else 'uncertain', phase)
        if final['cancelled']:
            queue_memory.mark_cancelled(pid)
        return final
    except Exception:
        return result('uncertain', phase)
    finally:
        with _cancel_lock:
            _cancelling.discard(pid)


# Only these inputs may cross the detail API. Never serialize graph, extra_data,
# outputs, arbitrary node metadata, or the contents of an unknown nested input.
_GROUPS = ('positive', 'negative', 'parameters', 'models', 'seeds', 'loras')
_MODELS = ('ckpt_name', 'checkpoint', 'unet_name', 'model_name', 'diffusion_model',
           'clip_name', 'clip_name1', 'clip_name2', 'clip_name3', 'clip_name4', 'vae_name')
_SETTINGS = ('steps', 'cfg', 'cfg_scale', 'sampler_name', 'scheduler', 'denoise', 'width',
             'height', 'batch_size', 'guidance', 'start_at_step', 'end_at_step', 'add_noise',
             'return_with_leftover_noise', 'shift', 'length', 'fps', 'scale_by')
_TEXT = ('text', 'text_g', 'text_l', 'clip_l', 't5xxl', 'prompt', 'string')
_CONDITION = ('conditioning', 'conditioning_1', 'conditioning_2', 'conditioning_to',
              'conditioning_from', 'conditioning_a', 'conditioning_b')
_MEDIA = re.compile(r'data:[^,\s]{0,100};base64,|iVBORw0KGgo|/9j/4A|UklGR.{4,12}V0VCUA|[A-Za-z0-9+/]{512}', re.I)
_NODE_ID = re.compile(r'[A-Za-z0-9_.:-]{1,100}')


def _link(value):
    if (isinstance(value, (list, tuple)) and len(value) == 2 and
            type(value[0]) in (str, int) and type(value[1]) is int and value[1] >= 0):
        return str(value[0])
    return None


def _project(pid, status, source, graph):
    from ..plugins import safe_public

    summary = {key: [] for key in (*_GROUPS, 'unassigned')}
    result = {'prompt_id': pid, 'status': status, 'source': source, 'summary': summary,
              'limited': False, 'missing': []}
    nodes = {}
    if isinstance(graph, dict):
        result['limited'] = len(graph) > 2048
        for key, node in islice(graph.items(), 2048):
            if not isinstance(node, dict) or not _NODE_ID.fullmatch(str(key)):
                result['limited'] = True
                continue
            inputs = node.get('inputs')
            if not isinstance(inputs, dict):
                continue
            cls = node.get('class_type')
            if not isinstance(cls, str) or len(cls) > 100 or not cls.isprintable() or _MEDIA.search(cls):
                cls = ''
            nodes[str(key)] = (cls, inputs)

    budget = 64000
    rows_left = 256

    def scalar(value, *, text=False):
        if not text and (type(value) in (int, bool) or (type(value) is float and math.isfinite(value))):
            value = str(value)
        if not isinstance(value, str):
            return None
        limit = 16000 if text else 512
        if (len(value) > limit or '\x00' in value or _MEDIA.search(value) or
                re.search(r'[\ud800-\udfff]', value)):
            result['limited'] = True
            return None
        return value if value.strip() else None

    def add(group, nid, fields):
        nonlocal budget, rows_left
        fields = {k: v for k, v in fields.items() if v is not None}
        if not fields:
            return
        cost = sum(len(v) for v in fields.values())
        if cost > budget or not rows_left:
            result['limited'] = True
            return
        budget -= cost
        rows_left -= 1
        summary[group].append({'node_id': nid, 'class_type': nodes[nid][0], 'values': fields})

    def resolve(value):
        # Only follow known literal sources; never stringify a link, array or arbitrary dict.
        target = nodes.get(_link(value))
        if target and target[0].lower().startswith(('primitive', 'intconstant', 'floatconstant')):
            value = target[1].get('value')
        return scalar(value)

    visited = set()
    assigned = set()

    def prompt(group, nid, key, depth=0):
        marker = (group, nid, key)
        if marker in visited:
            return
        if depth > 24 or len(visited) >= 8192:
            result['limited'] = True
            return
        visited.add(marker)
        value = nodes[nid][1].get(key)
        ref = _link(value)
        if not ref:
            text = scalar(value, text=True)
            if text is not None:
                add(group, nid, {key: text})
            return
        if ref not in nodes:
            return
        cls, inputs = nodes[ref]
        assigned.add(ref)
        keys = (*_TEXT, *_CONDITION, group, group + '_prompt')
        if cls.lower().startswith(('primitive', 'string', 'reroute')):
            keys += ('value', 'input')
        if 'joinstring' in cls.lower():
            keys += tuple(f'string_{i}' for i in range(1, 33))
        for field in keys:
            if field in inputs:
                prompt(group, ref, field, depth + 1)

    for nid, (cls, inputs) in nodes.items():
        for group in ('positive', 'negative'):
            for key in (group, group + '_prompt'):
                if key in inputs:
                    prompt(group, nid, key)
        for group, keys in (('parameters', _SETTINGS), ('seeds', ('seed', 'noise_seed')),
                            ('models', _MODELS)):
            add(group, nid, {k: resolve(inputs[k]) for k in keys if k in inputs})
        if 'lora_name' in inputs:
            add('loras', nid, {k: resolve(inputs[k]) for k in ('lora_name', 'strength_model',
                                                               'strength_clip') if k in inputs})
        if 'lora' in cls.lower():
            items = inputs.get('loras')
            if isinstance(items, dict):
                items = items.get('loras', [items])
            if not isinstance(items, list):
                items = [v for k, v in islice(inputs.items(), 128) if re.fullmatch(r'lora_?\d+', k)]
            if len(items) > 64:
                result['limited'] = True
            for item in items[:64]:
                if not isinstance(item, dict):
                    continue
                fields = {k: scalar(item[k]) for k in ('name', 'lora', 'strength', 'clipStrength',
                                                       'strengthTwo', 'active', 'on') if k in item}
                if fields.get('name') or fields.get('lora'):
                    add('loras', nid, fields)
    # Unconnected encoders are useful evidence but not necessarily positive prompts.
    for nid, (cls, inputs) in nodes.items():
        if nid not in assigned and 'cliptextencode' in cls.lower():
            for key in _TEXT:
                if key in inputs:
                    prompt('unassigned', nid, key)
    result['missing'] = [key for key in _GROUPS if not summary[key]]
    return safe_public(result)
