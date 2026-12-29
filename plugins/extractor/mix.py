"""随机组合：索引资源或已冻结的本地预览。先预览，再由显式确认提交同一批。"""
from __future__ import annotations

from collections import deque
from copy import deepcopy
import hashlib
import json
import random
import re
import secrets
import threading
import time
from typing import NamedTuple

from agentbridge import plugins, registry
from agentbridge.output import CliError, E_COMFY_DOWN, E_VALIDATION
from agentbridge.services import prompt_sources, run_api, workflow as workflows

_LIMIT = 50
_TTL = 900
_LORA = re.compile(r'<lora:[^<>]+>', re.I)


class _Preview(NamedTuple):
    expires: float
    options: dict
    digest: str
    remote: str | None
    draws: list | None
    target: tuple[str, str]


def _source(**data):
    return plugins.call_capability('asset.source', data, plugin='intake')['result']


def _seed(options):
    value = options.get('seed')
    return str(secrets.randbits(32) if value in (None, '') else value)


def _scoped_source(scope=None, **data):
    if scope is not None:
        data['scope'] = scope
    result = _source(**data)
    actual = result.get('scope')
    if not isinstance(actual, str) or not actual or (scope is not None and actual != scope):
        raise CliError('stale_preview', '资源索引已变化或缺失，请刷新后重新预览。')
    return result


def _pool(options, role, scope=None):
    source = _scoped_source(scope, kind=role, collection=options.get(role + '_library'),
                            tag=options.get(role + '_tag'))
    ids = source['ids']
    if not ids:
        label = '提示词' if role == 'prompt' else '画风'
        raise CliError('empty_source', f'{label}没有可抽取的资源，请检查目标库和标签。')
    return list(dict.fromkeys(ids)), source['scope']


def _count(options):
    raw = options.get('count', 1)
    if not isinstance(raw, (str, int)) or isinstance(raw, bool) or not re.fullmatch(r'[0-9]{1,2}', str(raw)):
        raise CliError('bad_param', f'张数应为 1–{_LIMIT}。')
    count = int(raw)
    if not 1 <= count <= _LIMIT:
        raise CliError('bad_param', f'张数应为 1–{_LIMIT}。')
    return count


def _draw(options, rng, total, label):
    count = _count(options)
    if options.get('unique', True):
        if count > total:
            raise CliError('bad_param', f'只有 {total} {label}，请减少张数或允许重复。')
        return rng.sample(range(total), count)
    return rng.choices(range(total), k=count)


def _random_style(payload):
    options = dict(payload)
    options.setdefault('style_library', payload.get('collection') or payload.get('library') or payload.get('library_id'))
    options.setdefault('style_tag', payload.get('tag'))
    seed = _seed(options)
    ids, scope = _pool(options, 'style')
    items, cache = [], {}
    for index in _draw(options, random.Random(seed), len(ids), '条画风'):
        key = ids[index]
        if key not in cache:
            data = _scoped_source(scope, id=key)
            cache[key] = dict(id=key, style_asset=key, style=data['style'],
                              collections=data.get('collections', []), tags=data.get('tags', []))
        items.append(cache[key])
    return dict(seed=seed, available=len(ids), items=items, **(items[0] if len(items) == 1 else {}))


_BASE = {'ckpt_name', 'checkpoint_name', 'unet_name', 'diffusion_model', 'model_name'}
_FOLDERS = {'ckpt_name': 'checkpoints', 'checkpoint_name': 'checkpoints', 'unet_name': 'diffusion_models',
            'diffusion_model': 'diffusion_models', 'lora_name': 'loras', 'vae_name': 'vae',
            'control_net_name': 'controlnet', 'clip_vision': 'clip_vision'}
_SUFFIX = re.compile(r'\.(safetensors|ckpt|pt|pth|bin|gguf|sft)$', re.I)


def _matches(name, choices):
    """只允许省略目录或已知后缀。指定的目录和后缀不能被同名文件顶替。"""
    raw = name.strip().replace('\\', '/').casefold()
    matches = []
    for choice in choices:
        if not isinstance(choice, str):
            continue
        key = choice.replace('\\', '/').casefold()
        if '/' not in raw:
            key = key.rsplit('/', 1)[-1]
        if key == raw or (not _SUFFIX.search(raw) and _SUFFIX.sub('', key) == raw):
            matches.append(choice)
    return list(dict.fromkeys(matches))


def _models(style):
    values = [style.get('model'), *(group.get('unet') for group in style.get('groups', []))]
    return list(dict.fromkeys(str(v).strip() for v in values if v and str(v).strip()))


def _base_field(spec):
    slot = spec.get('model_slot')
    candidates = [f for f in spec['fields'] if (f['key'] == slot if slot else f.get('input') in _BASE)]
    if len(candidates) > 1 or (slot and not candidates):
        raise CliError('bad_param', '请用 model_slot 明确工作流的主模型字段。')
    return candidates[0] if candidates else None


def _fields(spec, prompt, style, seed, include_style_text=True):
    fields = {f['key']: f for f in spec.get('fields', [])}
    slot = spec.get('prompt_slot')
    if slot not in fields:
        raise CliError('bad_param', '请选择已映射正向提示词的工作流。')
    text = _LORA.sub('', prompt['positive']).strip(' ,，\n')
    if not text:
        raise CliError('bad_param', '正向提示词去除 LoRA 标签后为空。')
    extra = _LORA.sub('', style.get('positive') or '').strip().strip(' ,，')
    if include_style_text and extra and extra.casefold() != text.casefold():
        text += ', ' + extra
    params = {slot: text}
    negative = style.get('negative') or prompt.get('negative')
    if negative:
        neg = spec.get('negative_slot') or 'negative'
        if neg not in fields or neg == slot:
            raise CliError('bad_param', '工作流没有对应的负向提示词字段。')
        params[neg] = negative
    stack = []
    for group in style.get('groups', []):
        for entry in group.get('loras', []):
            if entry.get('active') is False:
                continue
            if not str(entry.get('name') or '').strip():
                raise CliError('bad_param', '画风中启用的 LoRA 缺少名称。')
            weight = entry.get('model_weight', 1.0)
            stack.append({'name': entry['name'], 'strength': weight,
                          'clipStrength': entry.get('clip_weight', weight)})
    if not include_style_text and not stack:
        raise CliError('bad_param', '当前画风没有 LoRA，请勾选合并画风文字。')
    stacks = [k for k, f in fields.items() if f.get('type') == 'loras']
    if len(stacks) > 1 and stack:
        raise CliError('bad_param', '工作流有多个 LoRA 输入，请先明确映射为一个栈。')
    if stack and not stacks:
        raise CliError('bad_param', '画风含有 LoRA，但工作流未映射 LoRA 栈。')
    if len(stacks) == 1:
        params[stacks[0]] = stack
    models = _models(style)
    field = _base_field(spec) if models else None
    if field:
        # 预览仅参考工作流自身的静态选项；确认时以上游实际输入为准。
        matches = _matches(models[0], field.get('options') or [])
        params[field['key']] = matches[0] if len(matches) == 1 else models[0]
    for key, field in fields.items():
        if key == 'seed' or field.get('type') == 'seed':
            params[key] = seed
    sampler = style.get('sampler') or {}
    for key in ('steps', 'cfg', 'sampler', 'scheduler'):
        target = 'sampler_name' if key == 'sampler' and 'sampler_name' in fields else key
        if target in fields and target not in params and sampler.get(key) not in ('', None):
            params[target] = sampler[key]
    return params


def _digest(obj):
    return hashlib.sha256(json.dumps(obj, ensure_ascii=False, sort_keys=True, allow_nan=False).encode()).hexdigest()


def _origin(data, options, role):
    asset = data[role]
    source = dict(library=options.get(role + '_library') or '', tag=options.get(role + '_tag') or '',
                  collections=data.get('collections', []), tags=data.get('tags', []), source=asset.get('source', ''))
    if role == 'style':
        source.update(slug=asset.get('slug', ''), models=_models(asset))
    return source


def _prepare(workflow, params):
    return run_api.prepare_submission(workflow, params, dry_run=True, remote=plugins.current_remote())


def _draw_prompts(options):
    """仅本机预览调用，确认时只读取服务端保存的结果。"""
    count = _count(options)
    source = options.get('source')
    if source not in ('pool', 'wardrobe'):
        raise CliError('bad_param', '请选择本地池或衣橱 V6。')
    seed = options['seed']
    if not re.fullmatch(r'[0-9]{1,16}', seed) or int(seed) > prompt_sources.MAX_SEED:
        raise CliError('bad_param', '抽词种子应为 0 到 9007199254740991 的整数。')
    if source == 'wardrobe' and options.get('pool'):
        raise CliError('bad_param', '衣橱抽取不使用本地池。')
    selectors = {k: options[k] for k in ('character', 'characters', 'scene', 'weights', 'locks') if k in options}
    if source != 'wardrobe' and selectors:
        raise CliError('bad_param', '选角、场景和微调仅限衣橱来源。')
    directory_cache = {}
    draws, seen = [], set()
    # 限制重复抽取成本，特别是需要两次 HTTP 请求的衣橱。
    deadline = time.monotonic() + 25
    for attempt in range(count + min(3 * count, 50)):
        if time.monotonic() > deadline:
            raise CliError('comfy_timeout', '预览时间过长，请减少张数后重试。')
        request = dict(source=source, seed=(int(seed) + attempt) % (prompt_sources.MAX_SEED + 1))
        if source == 'pool':
            request['pool'] = options.get('pool')
        if selectors:
            item = prompt_sources.preview({**request, **selectors}, directory_cache=directory_cache)
        else:
            item = prompt_sources.preview(request)
        key = _LORA.sub('', item['text']).strip(' ,，\n')
        if options.get('unique', True) and key in seen:
            continue
        seen.add(key)
        draws.append(item)
        if len(draws) == count:
            if len(json.dumps(draws, ensure_ascii=False).encode()) > 1024 * 1024:
                raise CliError('bad_param', '预览正文过大，请减少张数。')
            return draws
    raise CliError('empty_source', f'本次只抽到 {len(draws)} 条不同正文，请减少张数或允许重复。')


def _compose_draws(options, draws, prepared_jobs=None):
    workflow = options['workflow']
    spec = registry.get(workflow)
    rng = random.Random(options['seed'])
    styles, scope = ([], None) if options.get('no_style') else _pool(options, 'style')
    jobs, cache = [], {}
    for item in draws:
        sid = rng.choice(styles) if styles else None
        if sid is not None and sid not in cache:
            cache[sid] = _scoped_source(scope, id=sid)
        data = cache.get(sid, {'style': {}})
        params = _fields(spec, {'positive': item['text']}, data['style'], rng.randrange(2**32),
                         not styles or options.get('include_style_text', True))
        if not styles:
            # 保留工作流原有栈，避免空画风覆盖默认 LoRA。
            for field in spec['fields']:
                if field.get('type') == 'loras':
                    params.pop(field['key'], None)
        prepared = _prepare(workflow, params)
        if prepared_jobs is not None:
            prepared_jobs.append(prepared)
        origin = dict(source=item['source'], seed=item['seed'], library=options.get('pool') or '',
                      summary=item['summary'], version=item.get('version'), real_level=item.get('real_level'),
                      selection=item.get('selection', {}))
        style = _origin(data, options, 'style') if styles else {'models': [], 'source': '工作流默认'}
        jobs.append(dict(scope=scope, prompt_asset=None, style_asset=sid, sources=dict(prompt=origin, style=style),
                         positive=params[spec['prompt_slot']], params=params, graph_hash=_digest(prepared['graph'])))
    return dict(workflow=workflow, seed=options['seed'], jobs=jobs)


def _compose(options, prepared_jobs=None):
    workflow = str(options.get('workflow') or '').strip()
    if not workflow:
        raise CliError('bad_param', '请选择工作流。')
    spec = registry.get(workflow)
    rng = random.Random(options['seed'])
    prompts, scope = _pool(options, 'prompt')
    styles, _ = _pool(options, 'style', scope)
    total = len(prompts) * len(styles)
    choices = _draw(options, rng, total, '种组合')
    jobs, cache = [], {}
    for n in choices:
        p, s = divmod(n, len(styles))
        pid, sid = prompts[p], styles[s]
        for key in (pid, sid):
            if key not in cache:
                cache[key] = _scoped_source(scope, id=key)
        params = _fields(spec, cache[pid]['prompt'], cache[sid]['style'], rng.randrange(2**32),
                         options.get('include_style_text', True))
        prepared = _prepare(workflow, params)
        if prepared_jobs is not None:
            prepared_jobs.append(prepared)
        sources = dict(prompt=_origin(cache[pid], options, 'prompt'), style=_origin(cache[sid], options, 'style'))
        jobs.append(dict(scope=scope, prompt_asset=pid, style_asset=sid, sources=sources, params=params,
                         positive=params[spec['prompt_slot']], graph_hash=_digest(prepared['graph'])))
    return {'workflow': workflow, 'seed': options['seed'], 'jobs': jobs, 'combinations': total}


class _Inventory:
    """一批共用同一份节点定义。特殊栈没有下拉时查上游，不回退本机文件。"""

    def __init__(self, prepared, target):
        self.client = run_api.ComfyClient(base_url=target[1], timeout=10)
        if not self.client.alive():
            raise CliError(E_COMFY_DOWN, 'ComfyUI 离线，无法核验节点和模型清单。')
        nodes = [node for item in prepared for node in item['graph'].values() if isinstance(node, dict)]
        classes = {node['class_type'] for node in nodes if node.get('class_type')}
        if any('loras' in (node.get('inputs') or {}) for node in nodes):
            classes.add('LoraLoader')
        self.info = self.client.object_info_for(sorted(classes), refresh=True)
        self.folders = {}

    def declaration(self, cls, key):
        inputs = (self.info.get(cls) or {}).get('input') or {}
        return (inputs.get('required') or {}).get(key, (inputs.get('optional') or {}).get(key))

    def resolve(self, node, cls, key, name):
        where = f'节点 {node} {cls}.{key}'
        label = 'LoRA' if key in ('loras', 'lora_name') else '模型'
        decl = self.declaration(cls, key)
        if decl is None:
            raise CliError(E_VALIDATION, f'{where} 没有对应的{label}输入（{name}）。')
        _, choices, _ = workflows._input_spec(decl)
        if key == 'loras':
            # LoraManager.loras 是结构化 widget，不是文件名的下拉列表。
            _, choices, _ = workflows._input_spec(self.declaration('LoraLoader', 'lora_name'))
        if choices is None:
            folder = 'loras' if key == 'loras' else _FOLDERS.get(key)
            if key.startswith('clip_name'):
                folder = 'text_encoders'
            if folder and folder not in self.folders:
                try:
                    self.folders[folder] = self.client.get('/models/' + folder)
                except CliError as exc:
                    raise CliError(exc.code, f'{where} 无法读取上游{label}清单，未核验 {name}。') from exc
            choices = self.folders.get(folder)
        if not isinstance(choices, list) or not choices:
            raise CliError(E_VALIDATION, f'{where} 的上游{label}清单为空或不可用，未核验 {name}。')
        matches = _matches(name, choices)
        if not matches:
            raise CliError(E_VALIDATION, f'{where} 缺少{label}：{name}。')
        if len(matches) != 1:
            raise CliError(E_VALIDATION, f'{where} 有多个同名{label}：{name}，请指定完整相对文件名。')
        return matches[0]


def _preflight(inventory, job, prepared):
    spec, graph = prepared['spec'], prepared['graph']
    params = deepcopy(job['params'])
    models = job['sources']['style']['models']
    field = _base_field(spec) if models else None
    if field:
        nid, key = str(field['node']), field['input']
        cls = (graph.get(nid) or {}).get('class_type')
        params[field['key']] = inventory.resolve(nid, cls, key, models[0])

    # 原生 chain 可能已被本机索引改名；用原始请求在上游重新消歧，不能信本机同名文件。
    stack = next((params[f['key']] for f in spec['fields'] if f.get('type') == 'loras' and f['key'] in params), [])
    for i, entry in enumerate(stack, 1):
        nid = f'ab_lora_1_{i}'
        if nid in graph:
            entry['name'] = inventory.resolve(nid, graph[nid]['class_type'], 'lora_name', entry['name'])
    if params != job['params']:
        prepared = _prepare(spec['id'], params)
        graph = prepared['graph']

    bases, applied = [], []
    for nid, node in graph.items():
        cls = node.get('class_type')
        for key, value in (node.get('inputs') or {}).items():
            if key == 'loras' and isinstance(value, (dict, list, str)):
                if isinstance(value, list) and len(value) == 2 and isinstance(value[1], int):
                    continue  # 连线，不是栈
                for entry in registry.parse_lora_specs(value):
                    if entry.get('active', True):
                        inventory.resolve(nid, cls, key, entry['name'])
                        applied.append(entry['name'])
                continue
            if not (key in _BASE or key in _FOLDERS or re.fullmatch(r'clip_name\d*', key)):
                continue
            if isinstance(value, list) and len(value) == 2 and isinstance(value[1], int):
                continue
            if not isinstance(value, str) or not value.strip():
                raise CliError(E_VALIDATION, f'节点 {nid} {cls}.{key} 缺少模型名称。')
            actual = inventory.resolve(nid, cls, key, value)
            if actual != value:
                raise CliError(E_VALIDATION, f'节点 {nid} {cls}.{key} 应使用上游完整名称 {actual}，当前为 {value}。')
            if key in _BASE:
                bases.append(value)
            elif key == 'lora_name':
                applied.append(value)
    for model in models:
        if len(_matches(model, bases)) != 1:
            raise CliError(E_VALIDATION, f'画风模型 {model} 未唯一映射到工作流，请核对主模型字段或固定底模。')
    for entry in stack:
        if entry['name'] not in applied:
            raise CliError(E_VALIDATION, f"LoRA {entry['name']} 未落到工作流，请检查栈映射和加载节点。")
    report = workflows.validate_graph(graph, inventory.info)
    if not report['valid']:
        first = report['errors'][0]
        raise CliError(E_VALIDATION, f"节点 {first['node']} {first['message']}", data=report)
    job.update(params=params, graph_hash=_digest(graph), workflow_models=bases)


def register(ctx):
    pending = {}
    guard = threading.Lock()
    history_guard = threading.Lock()

    def preview(payload, *, generated=False):
        options = deepcopy(payload)
        options['seed'] = _seed(options)
        target = run_api.submission_target()
        draws = None
        if generated:
            allowed = {'workflow', 'source', 'pool', 'count', 'seed', 'style_library', 'style_tag',
                       'unique', 'include_style_text', 'no_style', 'character', 'characters', 'scene', 'weights', 'locks'}
            if (options.keys() - allowed or
                    any(type(options.get(k, False)) is not bool for k in ('unique', 'include_style_text', 'no_style')) or
                    any(not isinstance(options.get(k, ''), str) or len(options.get(k, '')) > 512
                        for k in ('pool', 'workflow', 'style_library', 'style_tag'))):
                raise CliError('bad_param', '请检查搭配参数。')
            workflow = options.get('workflow')
            if not isinstance(workflow, str) or not workflow.strip():
                raise CliError('bad_param', '请选择工作流。')
            registry.get(workflow)
            draws = _draw_prompts(options)
            result = _compose_draws(options, draws)
        else:
            result = _compose(options)
        ticket = secrets.token_hex(16)
        with guard:
            now = time.monotonic()
            for key in list(pending):
                if pending[key].expires <= now:
                    pending.pop(key)
            if len(pending) >= 128:
                pending.pop(next(iter(pending)))
            if generated:
                active = [k for k, v in pending.items() if v.draws is not None]
                if len(active) >= 16:
                    pending.pop(active[0])
            pending[ticket] = _Preview(now + _TTL, options, _digest(result), plugins.current_remote(), draws, target)
        return dict(result, preview_id=ticket, submitted=False)

    def history_path():
        return ctx.state_dir('extractor') / 'mix-history.jsonl'

    def save(row):
        # 单行追加；日志故障不能掩盖已入队的 prompt_id，也不能触发重投。
        try:
            path = history_path()
            line = (json.dumps(row, ensure_ascii=False, separators=(',', ':')) + '\n').encode('utf-8')
            with history_guard:
                if path.exists() and path.stat().st_size > 4 * 1024 * 1024:
                    path.replace(path.with_name(path.name + '.1'))
                with path.open('ab', buffering=0) as out:
                    if out.write(line) != len(line):
                        row['history_error'] = True
        except OSError:
            row['history_error'] = True

    def history(query):
        if not ctx.can_write():
            raise CliError('forbidden', '随机批次含提示词和参数，仅管理员可查看。')
        def first(key, default):
            value = query.get(key, default)
            return value[0] if isinstance(value, list) and value else value
        try:
            limit = max(1, min(200, int(first('limit', 50))))
        except (TypeError, ValueError):
            raise CliError('bad_param', '历史条数应为整数。') from None
        batch = first('batch', '')
        rows = deque(maxlen=limit)
        try:
            with history_path().open('rb') as stream:
                for line in stream:
                    try:
                        row = json.loads(line)
                    except (UnicodeError, ValueError):
                        continue
                    if isinstance(row, dict) and row.get('batch') and (not batch or batch == row['batch']):
                        rows.append(row)
        except FileNotFoundError:
            pass
        except OSError as exc:
            raise CliError('history_unavailable', '批次历史暂时不可读。') from exc
        return {'items': list(reversed(rows))}

    def submit(payload, *, generated=False):
        if payload.get('confirm') is not True:
            raise CliError('bad_param', '请先预览并显式确认本批次。')
        ticket = str(payload.get('preview_id') or '')
        with guard:
            saved = pending.get(ticket)
            if not saved or saved.expires <= time.monotonic() or saved.remote != plugins.current_remote():
                raise CliError('stale_preview', '预览已使用或过期，请重新预览。')
            if (saved.draws is not None) != generated:
                raise CliError('stale_preview', '预览来源不同，请在原面板确认。')
            pending.pop(ticket)
        if saved.target != run_api.submission_target():
            raise CliError('stale_preview', '当前实例已切换，请重新预览。')
        prepared = []
        result = (_compose_draws(saved.options, saved.draws, prepared) if generated
                  else _compose(saved.options, prepared))
        if _digest(result) != saved.digest:
            raise CliError('stale_preview', '资源或工作流已变化，请重新预览。')
        jobs = result['jobs']
        total = len(jobs)

        def record(position, phase):
            return dict(jobs[position - 1], batch=ticket, position=position, total=total, phase=phase,
                        workflow=result['workflow'], seed=result['seed'], time=int(time.time()))

        pos = 1
        try:
            inventory = _Inventory(prepared, saved.target)
            for pos, job in enumerate(jobs, 1):
                _preflight(inventory, job, prepared[pos - 1])
        except Exception as exc:
            code = getattr(exc, 'code', E_VALIDATION)
            reason = exc.message if isinstance(exc, CliError) else '无法核验上游工作流与模型清单。'
            row = record(pos, 'preflight')
            row.update(status='failed', error=code, message=reason)
            save(row)
            message = f'第 {pos}/{total} 项预检失败，整批未提交：{reason}'
            if row.get('history_error'):
                message += '（历史写入失败）'
            raise CliError(code, message, data=dict(batch=ticket, position=pos, queued=0, total=total,
                                                   items=[row], report=getattr(exc, 'data', None))) from exc

        rows = []
        for pos, job in enumerate(jobs, 1):
            row = record(pos, 'submit')
            try:
                sent = run_api.submit(result['workflow'], job['params'], validate=True,
                                      remote=plugins.current_remote(), expected_target=saved.target,
                                      expected_graph_hash=job['graph_hash'])
                row.update(status='queued', prompt_id=sent['prompt_id'])
            except Exception as exc:
                row.update(status='failed', error=getattr(exc, 'code', 'submit_failed'),
                           message=exc.message if isinstance(exc, CliError) else '提交失败，请检查上游。')
            rows.append(row)
            save(row)
            if row['status'] == 'failed':
                break
        return dict(batch=ticket, items=rows, queued=sum(row['status'] == 'queued' for row in rows), total=total)

    def route(fn):
        def handler(q, body):
            if not ctx.can_write():
                raise CliError('forbidden', '只读会话不能使用生成接口。')
            return fn(body or {})
        return handler

    def local_route(fn):
        def handler(q, body):
            if ctx.current_role() != 'admin' or not ctx.is_loopback() or not ctx.can_write():
                raise CliError('forbidden', '智能搭配仅限本机管理员。')
            if not isinstance(body, dict):
                raise CliError('bad_param', '请求格式错误。')
            return fn(body, generated=True)
        handler.local_browser_only = True
        handler.no_store = True
        return handler

    # 与既有离线 mix.preview 能力分离，避免远端和网关触发衣橱调用。
    for action, fn in [('draw-preview', preview), ('draw-submit', submit)]:
        ctx.register_route('POST', '/api/extractor/v1/mix/' + action, local_route(fn))

    ctx.register_route('GET', '/api/extractor/v1/mix/sources',
                       lambda: plugins.call_capability('asset.libraries', {}, plugin='intake')['result'])
    ctx.register_route('GET', '/api/extractor/v1/mix/history', history)
    ctx.register_capability('style.random', _random_style, title='从统一索引抽取画风', kind='source',
                            description='按库和标签抽取结构化画风，不排队。单条可直接读取 style。',
                            payload={'style_library': '', 'style_tag': '', 'count': 1, 'unique': True, 'seed': ''},
                            result={'items': '画风及来源列表', 'seed': '抽取种子'},
                            admin_only=True, public=lambda result: result)
    for action, fn in [('preview', preview), ('submit', submit)]:
        ctx.register_route('POST', '/api/extractor/v1/mix/' + action, route(fn))
        ctx.register_capability('mix.' + action, fn, title='随机组合 · ' + action, admin_only=True,
                                public=lambda result: result)
