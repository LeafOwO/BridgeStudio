"""Local desk drafts and ephemeral model overrides. Never edit the workflow files."""
import hashlib
import json
import re
import sqlite3
import time
from contextlib import closing

from .. import plugins, registry
from ..comfy import ComfyClient, list_options
from ..output import CliError
from . import lora

COMPONENT = 'studio_component_'
LOADERS = {
    'UNETLoader': ('unet_name',),
    'CheckpointLoaderSimple': ('ckpt_name',),
    'CheckpointLoader': ('ckpt_name',),
    'CLIPLoader': ('clip_name',),
    'DualCLIPLoader': ('clip_name1', 'clip_name2'),
    'TripleCLIPLoader': ('clip_name1', 'clip_name2', 'clip_name3'),
    'QuadrupleCLIPLoader': ('clip_name1', 'clip_name2', 'clip_name3', 'clip_name4'),
    'VAELoader': ('vae_name',),
}


def require(ok, message='草稿格式无效'):
    if not ok:
        raise CliError('bad_param', message)


def _encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def component_fields(spec, graph, variant):
    mapped = {registry.field_target(f, variant): f for f in spec['fields'] if registry.field_active(f, variant)}
    for nid, node in graph.items():
        cls = node.get('class_type')
        for port in LOADERS.get(cls, ()):
            value = node.get('inputs', {}).get(port)
            if not isinstance(value, str):
                continue  # A link is not a model selector.
            field = mapped.get((str(nid), port))
            if field and (field.get('hidden') or field.get('virtual') or field.get('type') not in ('select', 'text')):
                continue
            identity = _encode([variant, str(nid), cls, port])
            key = COMPONENT + hashlib.sha256(identity.encode()).hexdigest()[:24]
            if not field and key in registry.field_map(spec):
                continue
            yield dict(key=field['key'] if field else key, mapped=bool(field), type='select',
                       node=str(nid), input=port, loader=cls, default=value, variant=variant)


def with_options(fields):
    classes = sorted({f['loader'] for f in fields})
    info = ComfyClient(timeout=10).object_info_for(classes) if classes else {}
    return [dict(f, options=[x for x in list_options(info, f['loader'], f['input']) if isinstance(x, str)])
            for f in fields]


def components(payload):
    spec = registry.get(payload.get('workflow'))
    values = {spec.get('variant_field'): payload.get('variant')}
    variant = registry.variant_id(spec, values)
    return dict(items=with_options(list(component_fields(spec, registry.load_graph(spec, values), variant))))


def extend_components(spec, graph, variant, requested):
    fields = [f for f in component_fields(spec, graph, variant) if not f['mapped'] and f['key'] in requested]
    require(len(fields) == len(requested), '组件映射已变化，请重新选择工作流')
    choices = with_options(fields)
    require(all(f['options'] for f in choices), '无法核对模型组件，请检查 ComfyUI')
    return dict(spec, fields=[*spec['fields'], *choices])


def _text(s, limit=200000):
    return isinstance(s, str) and len(s) <= limit and '\0' not in s


def _words(values, limit=128):
    require(isinstance(values, list) and len(values) <= limit and
            all(_text(w, 256) and w.strip() and not re.search(r'[,\n\r，]', w) for w in values),
            '请检查 LoRA 触发词，单个词最长 256 字符')
    return values


def _identity(name):
    return re.sub(r'\.(?:safetensors|ckpt|pt|bin)$', '', name.replace('\\', '/').lower())


def _hub_words(name):
    try:
        result = plugins.call_capability('lorahub.list', dict(mode='local', q=_identity(name), limit=100),
                                         plugin='lora_hub')['result']
    except CliError:
        return []
    if result['total'] > len(result['items']):
        return []
    key = _identity(name)
    rows = [r for r in result['items'] if any(_identity(path) == key or
            ('/' not in key and _identity(path).split('/')[-1] == key) for path in r['locations'])]
    if len(rows) != 1:
        return []
    return lora.trigger_words({'trained_words': [w for source in rows[0]['sources']
                               if source.get('provider') == 'civitai' and source.get('matched_by') == 'sha256'
                               for w in (source.get('words') or [])]})


def lookup_triggers(payload):
    names = payload.get('names')
    require(isinstance(names, list) and 1 <= len(names) <= 128 and all(_text(n, 512) and n.strip() for n in names))
    try:
        inventory = lora.scan_loras(with_meta=True)
    except CliError:
        inventory = []
    index = {}
    for item in inventory:
        path = _identity(item.get('rel') or item['name'])
        for key in {path, path.split('/')[-1]}:
            index.setdefault(key, []).append(item)
    result = []
    for name in names:
        matches = index.get(_identity(name), [])
        if len(matches) > 1:
            result.append(dict(words=[], ambiguous=True))
            continue
        words = lora.trigger_words(matches[0]) if matches else []
        result.append(dict(words=words or _hub_words((matches[0].get('rel') if matches else None) or name)))
    return dict(items=result)


def merge_words(spec, params):
    """Only expand the submitted positive prompt, never the saved source or layout JSON."""
    params = params.copy()
    words = _words(params.pop('__studio_words'), 1024)
    slot = spec.get('prompt_slot')
    prompt = params.get(slot)
    require(slot and _text(prompt), '没有可联动的正向提示词')
    if prompt.lstrip().startswith(('{', '[')):
        try:
            if isinstance(json.loads(prompt), (dict, list)):
                return params
        except ValueError:
            pass

    def key(word):
        return re.sub(r'[\s_]+', ' ', word).strip().lower()

    seen = {key(w) for w in re.split(r'[,，\r\n]', prompt)}
    extra = []
    for word in words:
        if key(word) and key(word) not in seen:
            extra.append(word.strip())
            seen.add(key(word))
    if extra:
        params[slot] = ', '.join(filter(None, [prompt.rstrip(' \t\n\r,，'), *extra]))
    return params


def _check_stack(group):
    require(isinstance(group, dict) and set(group) == {'stack', 'dirty'} and type(group['dirty']) is bool)
    stack = group['stack']
    require(isinstance(stack, list) and len(stack) <= 128)
    for item in stack:
        require(isinstance(item, dict) and not set(item) - {'name', 'strength', 'clipStrength', 'active', 'trigger'})
        require(_text(item.get('name'), 512) and item['name'] and type(item.get('active')) is bool)
        for k in ('strength', 'clipStrength'):
            require(type(item.get(k)) in (int, float), '请填完 LoRA 权重再保存')
        if 'trigger' in item:
            t = item['trigger']
            require(isinstance(t, dict) and set(t) == {'enabled', 'words', 'disabled'} and type(t['enabled']) is bool)
            require(set(_words(t['disabled'])) <= set(_words(t['words'])))


def _check_data(data, spec, graphs, slots):
    require(isinstance(data, dict) and set(data) == {
        'positive', 'negative', 'fields', 'loraActiveKey', 'loraDrafts', 'autoTriggers', 'components'})
    require(_text(data['positive']) and _text(data['negative']) and type(data['autoTriggers']) is bool)
    fields = registry.field_map(spec)
    require(isinstance(data['fields'], list))
    for pair in data['fields']:
        require(isinstance(pair, list) and len(pair) == 2 and _text(pair[0], 512))
        k, v = pair
        field = fields.get(k)
        require(field and not field.get('hidden') and field.get('type') != 'loras' and (_text(v) or type(v) is bool))
        if field.get('type') == 'image':
            require(_text(v, 512) and not re.search(r'[:\\]|^/|(?:^|/)\.\.(?:/|$)', v), '只可保存已上传的相对图片引用')
    groups = data['loraDrafts']
    require(isinstance(groups, dict))
    allowed = {f['key'] for f in fields.values() if f.get('type') == 'loras' and not f.get('hidden')}
    if set(groups) - allowed:
        for variant, graph in graphs.items():
            allowed.update(f['key'] for f in lora.studio_fields(graph, variant))
    key = data['loraActiveKey']
    require(set(groups) <= allowed and (key is None or (_text(key, 512) and key in groups)))
    for group in groups.values():
        _check_stack(group)
    changes = data['components']
    require(isinstance(changes, dict) and set(changes) <= {f['key'] for f in slots if not f['mapped']}
            and all(_text(v, 1024) for v in changes.values()))


def draft(base, p):
    """Compare-and-swap per workflow. A cleared row keeps its revision to prevent stale writes."""
    require(isinstance(p, dict) and _text(p.get('workflow'), 256))
    spec = registry.get(p['workflow'])
    graphs = {v: registry.load_graph(spec, {spec['variant_field']: v}) for v in registry.variants(spec)}
    if not graphs:
        graphs[None] = registry.load_graph(spec)
    slots = [f for v, graph in graphs.items() for f in component_fields(spec, graph, v)]
    shape = [spec.get(k) for k in ('fields', 'defaults', 'prompt_slot', 'variant_field', 'default_variant', 'lora_backend')]
    fingerprint = hashlib.sha256(_encode([shape, list(graphs.items())]).encode()).hexdigest()
    action = p.get('action', 'load')
    require(action in ('load', 'save', 'clear'))
    if action == 'save':
        try:
            raw = _encode(p.get('data'))
        except (ValueError, TypeError, RecursionError):
            raise CliError('bad_param', '草稿格式无效') from None
        require(len(raw.encode()) <= 512*1024, '草稿超过 512 KiB')
        _check_data(p.get('data'), spec, graphs, slots)
    base.mkdir(exist_ok=True, parents=True)
    with closing(sqlite3.connect(base/'drafts.sqlite3', timeout=5)) as db, db:
        db.execute('CREATE TABLE IF NOT EXISTS drafts (id TEXT PRIMARY KEY, rev INTEGER, fingerprint TEXT, data TEXT, updated INTEGER)')
        if action != 'load':
            db.execute('BEGIN IMMEDIATE')
        row = db.execute('SELECT rev,fingerprint,data,updated FROM drafts WHERE id=?', (spec['id'],)).fetchone()
        rev, saved, data, stamp = row or (0, None, None, None)
        if action == 'load':
            return dict(rev=rev, fingerprint=fingerprint, stale=bool(data and saved != fingerprint),
                        data=json.loads(data) if data else None, updated=stamp, slots=slots)
        if p.get('fingerprint') != fingerprint or type(p.get('rev')) is not int or p['rev'] != rev:
            raise CliError('conflict', '工作流或其他窗口的草稿已更新，请刷新后再保存')
        stamp = int(time.time())
        db.execute('INSERT OR REPLACE INTO drafts VALUES (?,?,?,?,?)',
                   (spec['id'], rev+1, fingerprint, raw if action == 'save' else None, stamp))
        return dict(rev=rev+1, updated=stamp)
