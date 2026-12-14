"""LoRA 中心 — one instance per plugin generation. No discovery-time scans or HTTP."""
from __future__ import annotations

import os
from pathlib import Path
import re
import secrets
import threading
import time
from urllib.parse import urlsplit

from agentbridge import config, plugins
from agentbridge.output import CliError, emit_ok
from . import sites, styles
from .catalog import Catalog, safe_path
from .files import Uploads, inspect_file
from .manager import Manager


_FIELDS = {
    'status': '', 'list': 'q category favorite duplicates missing offset limit mode',
    'edit': 'id category tags favorite note', 'scan': '', 'job': 'job', 'preview': 'id',
    'begin': 'name size', 'chunk': 'upload offset data', 'finish': 'upload',
    'install': 'upload id folder confirm', 'cancel': 'upload', 'sync': '',
    'manager': 'action snapshot id favorite confirm', 'search': 'provider q',
    'link': 'id provider url confirm', 'styles': 'offset limit', 'style': 'asset_id',
    'bind': 'asset_id name id confirm', 'resolve': 'items',
}
_ASYNC = {'scan', 'sync', 'manager', 'link', 'search', 'finish', 'install'}


def _number(n, low, high):
    if type(n) is not int or not low <= n <= high:
        raise CliError('bad_param', '数字参数超出允许范围。')
    return n


def _validate(name, p):
    if not isinstance(p, dict) or set(p) - set(_FIELDS[name].split()):
        raise CliError('bad_param', '请检查请求字段。')
    if name in ('manager', 'link', 'bind', 'install') and p.get('confirm') is not True:
        raise CliError('bad_param', '请先明确确认本次操作。')
    if name in ('link', 'edit', 'preview', 'install') or 'id' in p:
        if not isinstance(p.get('id'), str) or not re.fullmatch('[a-f0-9]{64}', p['id']):
            raise CliError('bad_param', '请选择有效模型。')
    for k in ('favorite', 'duplicates', 'missing'):
        if k in p and type(p[k]) is not bool:
            raise CliError('bad_param', '请检查勾选状态。')
    for k in ('q', 'category', 'provider', 'action', 'snapshot', 'job', 'upload', 'mode', 'folder', 'name', 'url', 'note'):
        if k in p and (not isinstance(p[k], str) or len(p[k]) > (2048 if k == 'note' else 512)):
            raise CliError('bad_param', '字段类型错误或内容过长。')
    if name in ('chunk', 'finish', 'install', 'cancel') and not p.get('upload'):
        raise CliError('bad_param', '上传会话不存在。')
    if name in ('styles', 'list'):
        _number(p.get('offset', 0), 0, 10_000_000)
        _number(p.get('limit', 48), 1, 100)


def _roots():
    # config.lora_dir resolves links. Keep the original components for reparse checks.
    cfg = config.load()
    def path(raw):
        return Path(os.path.expandvars(os.path.expanduser(str(raw).strip()))).absolute()
    state = (path(cfg['data_dir']) if cfg.get('data_dir') else config.data_root()) / '.state' / 'lora_hub'
    if cfg.get('comfy_lora_dir'):
        root = path(cfg['comfy_lora_dir'])
    elif cfg.get('comfy_dir'):
        root = path(cfg['comfy_dir']) / 'models' / 'loras'
    else:
        root = state / 'models'
    base = cfg.get('comfy_url', '') if cfg.get('lora_manager') is not False else ''
    try:
        if urlsplit(base).port == int(cfg.get('web_port', 8196)):
            base = ''
    except (TypeError, AttributeError, ValueError):
        base = ''
    return state, root, base


class Hub:
    def __init__(self, ctx):
        self.ctx = ctx
        self.capacity = ctx.shared_limiter(2)
        self.disk = threading.Lock()
        self.lock = threading.RLock()
        self.jobs = {}
        self.closed = threading.Event()
        self.settings = None
        self.last_search = 0.0

    def check(self):
        if self.closed.is_set() or self.settings != _roots():
            raise CliError('stale', '实例或配置已变化，请重新加载面板。')

    def retire(self):
        self.closed.set()
        uploads = getattr(self, 'uploads', None)
        if uploads:
            uploads.retire()

    def _init(self):
        with self.lock:
            if self.settings is None:
                state, root, base = _roots()
                self.catalog = Catalog(state, root)
                self.uploads = Uploads(root)
                self.manager = Manager(base, root)
                self.settings = state, root, base
            if self.settings != _roots() and not self.closed.is_set():
                state, root, base = _roots()
                if self.settings[:2] == (state, root) and not any(j['state'] == 'running' for j in self.jobs.values()):
                    self.manager = Manager(base, root)
                    self.settings = state, root, base
            self.check()

    def _submit(self, name, p):
        with self.lock:
            now = time.monotonic()
            for key, job in list(self.jobs.items()):
                if job['state'] != 'running' and (now - job['_at'] > 600 or len(self.jobs) >= 48):
                    self.jobs.pop(key)
            if name in ('link', 'search') and p.get('provider') != 'manual':
                if now - self.last_search < 1:
                    raise CliError('busy', '站点请求间隔至少一秒。')
                self.last_search = now
            if not self.capacity.acquire(blocking=False):
                raise CliError('busy', '已有两个后台任务，请稍后再试。')
            key = secrets.token_urlsafe(20)
            self.jobs[key] = {'state': 'running'}

        def run():
            try:
                self.check()
                if name in ('scan', 'install', 'manager', 'sync'):
                    with self.disk:
                        self.check()
                        data = self._work(name, p)
                else:
                    data = self._work(name, p)
                self.check()
                result = {'state': 'done', 'result': plugins.safe_public(data)}
            except CliError as error:
                result = {'state': 'error', 'error': {'code': error.code, 'message': error.message}}
            except Exception:
                result = {'state': 'error', 'error': {'code': 'failed', 'message': '操作未完成，请检查目录、文件和上游状态。'}}
            finally:
                self.capacity.release()
            with self.lock:
                self.jobs[key] = dict(result, _at=time.monotonic())
        try:
            threading.Thread(target=run, daemon=True, name='lorahub-' + name).start()
        except RuntimeError:
            self.capacity.release()
            with self.lock:
                self.jobs.pop(key, None)
            raise CliError('busy', '暂时无法启动后台任务。') from None
        return {'job': key}

    def _existing(self, sha):
        try:
            row = self.catalog.get(sha)
        except CliError as error:
            if error.code in ('missing', 'not_found'):
                return None
            raise
        return row if row and not row.get('missing') else None

    def _work(self, name, p):
        if name == 'scan':
            return self.catalog.scan(self.check)
        if name == 'sync':
            return self.manager.sync(self.check)
        if name == 'finish':
            info = self.uploads.finish(p['upload'], self.check)
            return {**info, 'duplicate': bool(self._existing(info['id']))}
        if name == 'install':
            checked = self.uploads.finish(p['upload'], self.check)
            if checked['id'] != p['id']:
                raise CliError('stale', '确认的 SHA-256 与暂存文件不一致。')
            if current := self._existing(p['id']):
                for rel in current['locations']:
                    path = safe_path(self.settings[1], rel)
                    if path.is_file() and inspect_file(path, self.check)['id'] == checked['id']:
                        self.check()
                        self.uploads.cancel(p['upload'])
                        return {'id': current['id'], 'rel': rel, 'duplicate': True}
                raise CliError('stale', '索引中的重复文件已变化，请重新扫描后确认安装。')
            info = self.uploads.install(p['upload'], p['id'], p.get('folder', ''), self.check)
            try:
                self.check()
                self.catalog.record(info['rel'], info['id'], info['size'])
            except Exception:
                raise CliError('index_pending', '文件已安装，但索引未更新。请重新扫描，不要重复安装。') from None
            return {**info, 'duplicate': False}
        if name == 'search':
            return sites.search(p.get('provider'), p.get('q'))
        if name == 'link':
            styles._target(self.catalog, p['id'])
            source = sites.match(p.get('provider'), p['id'], p.get('url', ''))
            self.check()
            return self.catalog.link(p['id'], source)
        action = p.get('action')
        fields = {'scan': set(), 'favorite': {'id', 'favorite'}, 'relink': {'id'}}
        if action not in fields or set(p) != {'action', 'snapshot', 'confirm'} | fields[action]:
            raise CliError('bad_param', '请重新选择管理器操作。')
        args = {}
        if action != 'scan':
            row = styles._target(self.catalog, p['id'])
            args['sha'] = row['id']
            if action == 'favorite':
                args['favorite'] = p['favorite']
            else:
                pairs = {(s.get('model_id'), s.get('version_id')) for s in row['sources']
                         if s.get('provider') == 'civitai' and s.get('matched_by') == 'sha256'}
                if len(pairs) != 1:
                    raise CliError('ambiguous', '请先按 SHA-256 核对唯一 Civitai 模型版本。')
                args['model_id'], args['version_id'] = pairs.pop()
        return self.manager.write(action, p['snapshot'], self.check, **args)

    def dispatch(self, name, p):
        _validate(name, p)
        self._init()
        if name == 'status':
            state, root, _ = self.settings
            return {'configured': root != state / 'models', 'manager': self.manager.status()}
        if name == 'job':
            with self.lock:
                job = self.jobs.get(p.get('job'))
                if not job:
                    raise CliError('stale', '任务记录已失效，请刷新状态。')
                return {k: v for k, v in job.items() if not k.startswith('_')}
        if name in _ASYNC:
            return self._submit(name, p.copy())
        if name == 'list':
            mode = p.get('mode', 'auto')
            if mode == 'manager':
                return self.manager.list(p.get('q', ''), p.get('offset', 0), p.get('limit', 48),
                                         favorite=p.get('favorite', False))
            if mode not in ('auto', 'local'):
                raise CliError('bad_param', '未知的目录来源。')
            page = self.catalog.list(**{k: v for k, v in p.items() if k != 'mode'})
            snapshot = self.manager.status()['snapshot'] if mode == 'auto' else ''
            for row in page['items']:
                row['manager'] = self.manager.lookup(row['id']) if snapshot else None
            if snapshot and self.manager.status()['snapshot'] != snapshot:
                snapshot = ''
                for row in page['items']:
                    row['manager'] = None
            if mode == 'auto':
                page['snapshot'] = snapshot
            return page
        if name == 'begin':
            return self.uploads.begin(p.get('name'), _number(p.get('size'), 9, 4 * 1024**3))
        if name == 'chunk':
            return self.uploads.chunk(p['upload'], _number(p.get('offset'), 0, 4 * 1024**3), p.get('data'))
        if name == 'cancel':
            return self.uploads.cancel(p['upload'])
        if name == 'preview':
            return self.catalog.preview(p['id'])
        if name == 'edit':
            return self.catalog.edit(p['id'], {k: v for k, v in p.items() if k != 'id'})
        if name == 'styles':
            return styles.choices(p.get('offset', 0), p.get('limit', 20))
        if name == 'style':
            return styles.detail(self.catalog, self.ctx.store, p.get('asset_id'))
        if name == 'bind':
            return styles.bind(self.catalog, self.ctx.store, p.get('asset_id'), p.get('name'), p.get('id'))
        if name == 'resolve':
            return styles.resolve(self.catalog, p.get('items'))
        raise CliError('bad_param', '不支持此操作。')


def setup(ctx):
    hub = Hub(ctx)
    ctx.register_retire(hub.retire)
    ctx.register_static('/plugin/lora_hub', 'static')
    ctx.register_panel(dict(id='lora_hub', title='LoRA 中心', icon='◫', order=24))

    def endpoint(name):
        def local(query, body):
            if ctx.current_role() != 'admin' or not ctx.current_remote() or not ctx.is_loopback():
                raise CliError('forbidden', 'LoRA 中心只允许本机管理员访问。')
            if set(query or ()) - {'t'}:
                raise CliError('bad_param', '请使用面板发送参数。')
            return plugins.safe_public(hub.dispatch(name, body))
        local.local_browser_only = True
        return local

    for name in _FIELDS:
        ctx.register_route('GET' if name == 'status' else 'POST', '/api/lora_hub/' + name, endpoint(name))
    ctx.register_capability('lorahub.list', lambda p: hub.dispatch('list', p), title='LoRA 本地索引',
                            kind='inventory', admin_only=True, scope='local')
    ctx.register_capability('lorahub.resolve', lambda p: hub.dispatch('resolve', p), title='解析 LoRA 组合',
                            kind='source', admin_only=True, scope='local')

    def show(args):
        emit_ok(plugins.safe_public(hub.dispatch('list', dict(q=args.q, mode='local', limit=args.limit, offset=args.offset))))
        return 0

    def register(sub, root):
        cmd = sub.add_parser('lorahub', help='LoRA 中心 · 已建本地索引')
        ls = cmd.add_subparsers(required=True).add_parser('list')
        ls.add_argument('--q', default='')
        ls.add_argument('--limit', type=int, default=48)
        ls.add_argument('--offset', type=int, default=0)
        ls.set_defaults(handler=show)
    ctx.register_command(register)
