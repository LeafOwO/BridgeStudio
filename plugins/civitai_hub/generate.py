"""One local GenerationService per plugin. resolve_ticket(id) rechecks expiry and ownership."""
from __future__ import annotations

from copy import deepcopy
import hashlib
import inspect
import json
import re
import secrets
import threading
import time

from agentbridge import registry
from agentbridge.output import CliError, E_BAD_PARAM, E_VALIDATION, E_WF_INVALID, E_WF_NOT_FOUND
from agentbridge.services import run_api
from .generate_mapping import map_ticket_to_params, normalize_options
from .generate_preflight import check_applied, check_models


# Only errors known to be raised before POST can be called blocked. A timeout,
# connection failure or malformed reply does not establish that there is no job.
_BLOCKED = {'stale_preview', E_VALIDATION, E_BAD_PARAM, E_WF_INVALID, E_WF_NOT_FOUND}


def _require(ok, message='生成请求无效', code='bad_param'):
    if not ok:
        raise CliError(code, message)


def _digest(value):
    raw = json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False).encode()
    return hashlib.sha256(raw).hexdigest()


def _token(value):
    return isinstance(value, str) and re.fullmatch(r'[A-Za-z0-9_-]{1,256}', value)


class GenerationService:
    def __init__(self, resolve_ticket, *, ttl=180):
        self.resolve_ticket = resolve_ticket
        self.ttl = ttl
        self._lock = threading.Lock()
        self._rows = {}

    def _prepare(self, row):
        wf, remote = row['workflow'], row['remote']
        meta = self.resolve_ticket(row['ticket'])
        _require(isinstance(meta, dict), '图片票据失效', 'ticket_invalid')
        spec = registry.get(wf)
        _require(spec['id'] == wf and not any(f.get('type') == 'image' for f in spec['fields']),
                 '仅支持已注册的文生图工作流')
        warnings = ['底模沿用所选工作流，不切换为图片标注的模型。']
        params, mapping = map_ticket_to_params(meta, spec, row['options'], warnings=warnings)
        prepared = run_api.prepare_submission(wf, deepcopy(params), dry_run=True, remote=remote)
        graph = prepared['graph']
        _require(graph and not any(str(n.get('class_type')).startswith('LoadImage') for n in graph.values()),
                 '不支持图像路径输入')
        check_applied(spec, graph, params, mapping, registry)
        origin = (meta.get('id'), meta.get('source'))
        return params, mapping, graph, _digest([origin, spec, graph, params]), warnings

    def preview(self, body, *, remote):
        _require(isinstance(body, dict) and not set(body) - {'image_ticket', 'workflow', 'options'})
        ticket, wf = body.get('image_ticket'), body.get('workflow')
        _require(_token(ticket) and isinstance(wf, str) and registry.valid_id(wf) and wf not in ('.', '..'))
        row = dict(ticket=ticket, workflow=wf, remote=remote, state='ready',
                   options=deepcopy(normalize_options(body.get('options'))))
        params, mapping, graph, digest, warnings = self._prepare(row)
        # Fingerprint the actual host graph before converting large seeds for the UI.
        graph_hash = _digest(graph)
        if mapping.seed in params:
            params[mapping.seed] = str(params[mapping.seed])
        key = secrets.token_urlsafe(24)
        with self._lock:
            now = time.monotonic()
            for old, item in list(self._rows.items()):
                if item['state'] == 'running':
                    continue
                if item['expires'] <= now or (item['remote'] == remote and item['state'] == 'ready'):
                    del self._rows[old]
            _require(len(self._rows) < 128, '预览记录已满，请稍后再试', 'too_many_requests')
            row.update(expires=now + self.ttl, digest=digest, graph_hash=graph_hash)
            self._rows[key] = row
        return dict(preview_id=key, workflow=wf, effective_params=params, submitted=False,
                    expires_at=time.time() + self.ttl, warnings=warnings)

    def submit(self, body, *, remote):
        _require(isinstance(body, dict) and set(body) == {'preview_id', 'confirm'} and
                 body['confirm'] is True and _token(body['preview_id']), '需要显式确认预览')
        with self._lock:
            row = self._rows.get(body['preview_id'])
            _require(row and row['remote'] == remote and (row['state'] == 'running' or
                     row['expires'] > time.monotonic()), '预览过期或已切换', 'stale_preview')
            if 'result' in row:
                return row['result'].copy()
            _require(row['state'] != 'running', '正在提交，请勿重复确认', 'in_progress')
            _require(row['state'] == 'ready', '请重新预览', 'stale_preview')
            row['state'] = 'running'
        try:
            params, _, graph, digest, _ = self._prepare(row)
            _require(digest == row['digest'], '工作流或图片参数已变更', 'stale_preview')
            check_models(graph, run_api.ComfyClient(timeout=10), registry)
            _require(row['expires'] > time.monotonic(), '预览已过期', 'stale_preview')
        except Exception:
            with self._lock:
                row['state'] = 'blocked'
            raise
        # Once submit starts, even a broken reply can mean the job was queued.
        wf = row['workflow']
        result = dict(workflow=wf, status='unknown', submitted=None)
        try:
            kwargs = dict(validate=True, remote=remote, expected_graph_hash=row['graph_hash'])
            # Never retry without the hash on an older host. Only a binding failure
            # here is safe to classify; TypeError inside submit may follow a POST.
            try:
                inspect.signature(run_api.submit).bind(wf, params, **kwargs)
            except (TypeError, ValueError):
                raise CliError('stale_preview', '宿主不支持预览图校验，未提交') from None
            reply = run_api.submit(wf, params, **kwargs)
            pid = reply.get('prompt_id')
            if reply.get('status') == 'queued' and _token(pid) and reply.get('workflow', wf) == wf:
                result = dict(workflow=wf, status='queued', submitted=True, prompt_id=pid)
        except CliError as exc:
            if exc.code in _BLOCKED:
                result = dict(workflow=wf, status='blocked', submitted=False, code=exc.code)
        except Exception:
            pass  # Never retry an indeterminate POST or expose the upstream response.
        with self._lock:
            row.update(state=result['status'], result=result, expires=time.monotonic() + self.ttl)
        return result.copy()
