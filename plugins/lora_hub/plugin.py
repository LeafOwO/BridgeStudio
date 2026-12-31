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
from . import metadata, sites, styles
from .catalog import Catalog, safe_path
from .files import Uploads, inspect_file, save_companions
from .manager import Manager


_FIELDS = {
    'status': '', 'list': 'q category favorite duplicates missing offset limit mode',
    'edit': 'id category tags favorite note', 'scan': 'background', 'job': 'job', 'preview': 'id large', 'model-preview': 'rel',
    'begin': 'name size', 'chunk': 'upload offset data', 'finish': 'upload',
    'enrich': 'upload id', 'install': 'upload id folder confirm ticket',
    'nodes': '', 'send-node': 'items target mode confirm', 'cancel': 'upload', 'sync': '',
    'manager': 'action snapshot id favorite confirm', 'search': 'provider q',
    'link': 'id provider url confirm', 'styles': 'offset limit', 'style': 'asset_id scope',
    'records': 'q recipe favorite offset', 'record': 'instance record revision',
    'bind': 'asset_id scope name id confirm', 'resolve': 'items',
}
_ASYNC = {'enrich', 'nodes', 'send-node', 'scan', 'sync', 'manager', 'link', 'search', 'finish', 'install'}


def _number(n, low, high):
    if type(n) is not int or not low <= n <= high:
        raise CliError('bad_param', '数字参数超出允许范围。')
    return n


def _validate(name, p):
    if not isinstance(p, dict) or set(p) - set(_FIELDS[name].split()):
        raise CliError('bad_param', '请检查请求字段。')
    if name in ('manager', 'link', 'bind', 'install', 'send-node') and p.get('confirm') is not True:
        raise CliError('bad_param', '请先明确确认本次操作。')
    if name in ('link', 'edit', 'preview', 'install', 'enrich') or 'id' in p:
        if not isinstance(p.get('id'), str) or not re.fullmatch('[a-f0-9]{64}', p['id']):
            raise CliError('bad_param', '请选择有效模型。')
    for k in ('favorite', 'duplicates', 'missing', 'background', 'large'):
        if k in p and type(p[k]) is not bool:
            raise CliError('bad_param', '请检查勾选状态。')
    for k in ('q', 'category', 'provider', 'action', 'snapshot', 'job', 'upload', 'mode', 'folder', 'name', 'url', 'note', 'scope', 'target', 'ticket'):
        if k in p and (not isinstance(p[k], str) or len(p[k]) > (2048 if k == 'note' else 512)):
            raise CliError('bad_param', '字段类型错误或内容过长。')
    if name in ('chunk', 'finish', 'enrich', 'install', 'cancel') and not p.get('upload'):
        raise CliError('bad_param', '上传会话不存在。')
    if name in ('styles', 'list', 'records'):
        _number(p.get('offset', 0), 0, 10_000_000)
        _number(p.get('limit', 48), 1, 100)


def _roots():
    # config.lora_dir resolves links. Keep the original components for reparse checks.
    cfg = config.load()
    def path(raw):
        return Path(os.path.expandvars(os.path.expanduser(str(raw).strip()))).absolute()
    state = (path(cfg['data_dir']) if cfg.get('data_dir') else config.data_root()) / '.state' / 'lora_hub'
    lora_dir = str(cfg.get('comfy_lora_dir') or '').strip()
    comfy_dir = str(cfg.get('comfy_dir') or '').strip()
    if lora_dir:
        root = path(lora_dir)
    elif comfy_dir:
        root = path(comfy_dir) / 'models' / 'loras'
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
        self.lock = threading.Lock()
        self.closed = False
        self.session = None

    def retire(self):
        with self.lock:
            self.closed = True
            if self.session:
                self.session.retire()

    def dispatch(self, name, p):
        _validate(name, p)
        with self.lock:
            if self.closed:
                raise CliError('stale', '实例已变化，请重新加载面板。')
            settings = _roots()
            if not self.session or self.session.settings != settings:
                if self.session:
                    self.session.retire()
                self.session = _Session(self.ctx, self.capacity, settings)
            session = self.session
        return session.dispatch(name, p)


class _Session:
    """Keep all in-flight requests pinned to their original storage and Manager."""
    def __init__(self, ctx, capacity, settings):
        self.ctx = ctx
        self.capacity = capacity
        self.disk = threading.Lock()
        self.lock = threading.Lock()
        self.jobs = {}
        self.scan_job = None
        self.closed = threading.Event()
        self.last_search = 0.0
        self.settings = settings
        state, root, base = settings
        self.catalog = Catalog(state, root)
        self.uploads = Uploads(root)
        self.manager = Manager(base, root)

    def check(self):
        if self.closed.is_set() or self.settings != _roots():
            raise CliError('stale', '实例或配置已变化，请重新加载面板。')

    def retire(self):
        self.closed.set()
        self.uploads.retire()

    def _submit(self, name, p):
        with self.lock:
            now = time.monotonic()
            for key, job in list(self.jobs.items()):
                if job['state'] != 'running' and (now - job['_at'] > 600 or len(self.jobs) >= 48):
                    self.jobs.pop(key)
            if name == 'scan' and (job := self.jobs.get(self.scan_job)):
                if job['state'] == 'running' or (p.get('background') and job['state'] == 'done'
                                                 and now - job['_at'] < 30):
                    return {'job': self.scan_job}
            if name in ('link', 'search') and p.get('provider') != 'manual':
                if now - self.last_search < 1:
                    raise CliError('busy', '站点请求间隔至少一秒。')
                self.last_search = now
            if not self.capacity.acquire(blocking=False):
                raise CliError('busy', '已有两个后台任务，请稍后再试。')
            key = secrets.token_urlsafe(20)
            self.jobs[key] = {'state': 'running'}
            if name == 'scan':
                self.scan_job = key

        def run():
            try:
                self.check()
                if name in ('scan', 'install', 'manager', 'sync', 'send-node'):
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

    def _install(self, p):
        sha, upload = p['id'], p['upload']
        fields, match = self.uploads.details(upload, sha, ticket=p.get('ticket', ''))
        if current := self._existing(sha):
            for rel in current['locations']:
                path = safe_path(self.settings[1], rel)
                if path.is_file() and inspect_file(path, self.check)['id'] == sha:
                    self.check()
                    self.uploads.cancel(upload)
                    return {'id': sha, 'rel': rel, 'duplicate': True}
            raise CliError('stale', '索引中的重复文件已变化，请重新扫描后确认安装。')
        folder = p.get('folder', '')
        info = self.uploads.install(upload, sha, folder, self.check)
        source = match.get('source')
        details = dict(fields)
        if source:
            for key, value in [('base_model', source['base_model']), ('model_name', source['title']),
                               ('words', source['words']), ('sidecar_tags', source['tags'])]:
                if value:
                    details[key] = value
        try:
            self.check()
            self.catalog.record(info['rel'], sha, info['size'], fields=details, category=folder.split('/')[0][:80])
            if source:
                self.catalog.link(sha, source)
        except (CliError, OSError):
            raise CliError('index_pending', '文件已安装，但索引未更新。请重新扫描，不要重复安装。') from None
        with self.lock:
            if self.jobs.get(self.scan_job, {}).get('state') == 'done':
                self.scan_job = None

        def current():
            self.check()
            if self.catalog.current(sha)['rel'] != info['rel']:
                raise CliError('stale', '模型位置已变化，请刷新后检查边车文件。')

        path = safe_path(self.settings[1], info['rel'])
        warnings = save_companions(path, info, match, details, current)
        return {**info, 'duplicate': False, 'warnings': warnings}

    def _work(self, name, p):
        if name == 'scan':
            # Keep lifecycle checks per chunk, but don't copy the full config per file/MiB.
            next_check = time.monotonic() + .25

            def tick():
                nonlocal next_check
                now = time.monotonic()
                if self.closed.is_set() or now >= next_check:
                    self.check()
                    next_check = now + .25

            return self.catalog.scan(self.check, tick=tick)
        if name == 'sync':
            return self.manager.sync(self.check)
        if name == 'finish':
            info = self.uploads.finish(p['upload'], self.check)
            folders = self.catalog.folders()
            return {**info, 'duplicate': bool(self._existing(info['id'])), 'folders': folders,
                    'folder': metadata.folder_for(info.get('base_model'), folders)}
        if name == 'enrich':
            fields, _ = self.uploads.details(p['upload'], p['id'])
            match = sites.match('civitai', p['id'], cover=True)
            self.check()
            match['ticket'] = secrets.token_urlsafe(18)
            self.uploads.details(p['upload'], p['id'], match=match)
            base = match['source']['base_model'] or fields.get('base_model')
            return {**match, 'folder': metadata.folder_for(base, self.catalog.folders())}
        if name == 'install':
            return self._install(p)
        if name == 'nodes':
            return self.manager.nodes(self.check)
        if name == 'send-node':
            def resolve():
                return styles.resolve(self.catalog, p.get('items'))['items']
            return self.manager.send(p.get('target'), p.get('mode'), resolve, self.check)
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
        if name in ('record', 'records'):
            from . import lab
            return lab.archive(self.catalog, name, p, self.check)
        if name == 'begin':
            return self.uploads.begin(p.get('name'), _number(p.get('size'), 9, 4 * 1024**3))
        if name == 'chunk':
            return self.uploads.chunk(p['upload'], _number(p.get('offset'), 0, 4 * 1024**3), p.get('data'))
        if name == 'cancel':
            return self.uploads.cancel(p['upload'])
        if name == 'preview':
            return self.catalog.preview(p['id'], large=p.get('large', False))
        if name == 'model-preview':
            return self.catalog.model_preview(p.get('rel', ''))
        if name == 'edit':
            return self.catalog.edit(p['id'], {k: v for k, v in p.items() if k != 'id'})
        if name == 'styles':
            return styles.choices(p.get('offset', 0), p.get('limit', 20))
        if name == 'style':
            return styles.detail(self.catalog, self.ctx.store, p.get('asset_id'), p.get('scope'))
        if name == 'bind':
            return styles.bind(self.catalog, self.ctx.store, p.get('asset_id'), p.get('name'), p.get('id'),
                               p.get('scope'))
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
        local.no_store = name in ('record', 'records')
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
