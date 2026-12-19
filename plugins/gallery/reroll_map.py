"""Gallery reroll mapping.

This module is deliberately narrower than the normal run path.  It reads one
media file and one registered API workflow, then constructs a fresh graph from
the registered template.  The image-side graph is evidence only; it is never
executed, merged into a template, or used to resolve paths.
"""
from __future__ import annotations

import copy
import hashlib
import json
import math
import re
import secrets
from pathlib import Path
from decimal import Decimal

from agentbridge import registry
from agentbridge.output import CliError
from . import metadata


_MAX_SEED = (1 << 64) - 1
_KEY = re.compile('[A-Za-z_][A-Za-z0-9_]{0,127}')
_TEXT = {'CLIPTextEncode', 'CLIPTextEncodeSDXL', 'CLIPTextEncodeFlux', 'CLIPTextEncodeSD3',
         'BNK_CLIPTextEncodeAdvanced', 'PrimitiveString', 'PrimitiveStringMultiline',
         'easy positive', 'easy negative', 'JoinStringMulti', 'JoinString'}
_SAMPLERS = {'KSampler', 'KSamplerAdvanced', 'SamplerCustom', 'SamplerCustomAdvanced'}
_LATENTS = {'EmptyLatentImage', 'EmptySD3LatentImage', 'EmptyFlux2LatentImage'}
_LOADERS = {'CheckpointLoaderSimple': 'ckpt_name', 'CheckpointLoader': 'ckpt_name',
            'UNETLoader': 'unet_name', 'UnetLoaderGGUF': 'unet_name', 'UNETLoaderGGUF': 'unet_name',
            'VAELoader': 'vae_name', 'CLIPLoader': 'clip_name'}
_LORAS = {'LoraLoader', 'LoraLoaderModelOnly', 'Lora Loader (LoraManager)', 'LoraManager'}
_TYPES = {'positive': 'text', 'negative': 'text', 'seed': 'seed', 'steps': 'int', 'cfg': 'float',
          'width': 'int', 'height': 'int', 'batch_size': 'int', 'denoise': 'float',
          'model': 'select', 'vae': 'select', 'clip': 'select', 'sampler_name': 'select',
          'scheduler': 'select', 'loras': 'lora_stack', 'add_noise': 'bool', 'guidance': 'float'}
_LIMITS = {'steps': (1, 10000), 'width': (1, 32768), 'height': (1, 32768), 'batch_size': (1, 50),
           'cfg': (0, 1000), 'guidance': (0, 1000), 'denoise': (0, 1), 'seed': (0, _MAX_SEED)}
_FILE = re.compile('(^|_)(?:image|mask|audio|video|file|filename|filepath|path|dir|directory|url|uri|folder)(?:$|_)', re.I)
_PATH = re.compile('^(?:[a-z]:|/|~/|[a-z][a-z0-9+.-]*://|file:|data:)|(?:^|/)[.][.](?:$|/)', re.I)


class _Blocked(ValueError):
    pass


def _require(condition, reason='工作流参数或映射无效。'):
    if not condition:
        raise _Blocked(reason)


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False, allow_nan=False).encode()


def _digest(spec, template):
    raw = {k: v for k, v in spec.items() if k != '_file'}
    return hashlib.sha256(_canonical([raw, template])).hexdigest()


def _link(value):
    return (isinstance(value, list) and len(value) == 2 and type(value[0]) in (str, int)
            and type(value[1]) is int and value[1] >= 0)


def _path(value):
    return _PATH.search(value.strip().replace(chr(92), '/'))


def _resource(name):
    return (isinstance(name, str) and 0 < len(name) <= 512 and name.strip() == name and name.isprintable()
            and not _path(name) and not re.search('[:<>"|?*]', name)
            and all(x not in ('', '.', '..') for x in name.replace(chr(92), '/').split('/')))


def _check_graph(graph):
    _require(isinstance(graph, dict) and 0 < len(graph) <= 2048, '执行图缺失或过大。')
    for node in graph.values():
        _require(isinstance(node, dict) and isinstance(node.get('inputs'), dict)
                 and isinstance(node.get('class_type'), str) and node['class_type'].strip())
        cls = node['class_type'].lower()
        _require(not re.search('(?:load|read|import|open)[ _-]*(?:image|mask|video|audio|file|latent|url|text)', cls),
                 '原图或工作流含未绑定的外部输入。')
        for port, value in node['inputs'].items():
            if _link(value):
                _require(str(value[0]) in graph, '执行图存在断开的连线。')
                continue
            if port != 'filename_prefix' and _FILE.search(port) and not _number(value):
                _require(value in ('', None, False), '原图或工作流含未绑定的外部输入。')
            if port in ('ckpt_name', 'unet_name', 'clip_name', 'vae_name', 'lora_name'):
                _require(_resource(value), '原图或工作流中的模型名无效。')
            if port == 'batch_size':
                _require(type(value) is int and 1 <= value <= 50, '批次大小无效。')
            if port == 'loras' and 'lora' in cls:
                _value({'type': 'lora_stack', 'key': 'loras'}, _stack(value))
            if isinstance(value, str):
                _require(not _path(value), '原图或工作流含路径或外部地址。')


def _role(spec, field, cls):
    # A key alias cannot authorize unrelated widgets or arbitrary node classes.
    key, port = field['key'], field['input']
    if cls in _TEXT and (port in {'text', 'value', 'positive', 'negative', 'text_g', 'text_l', 'clip_l',
                                  'clip_g', 't5xxl'} or re.fullmatch('string_[0-9]{1,4}', port)):
        if key == spec.get('negative_slot') or key.lower() in {'negative', 'negative_prompt', 'neg', 'avoid', 'uc'}:
            return 'negative'
        if key == spec.get('prompt_slot') or key.lower() in {'positive', 'positive_prompt', 'pos', 'text', 'prompt', 'caption'}:
            return 'positive'
        if port in ('positive', 'negative'):
            return port
    if cls in _SAMPLERS and port in ('positive', 'negative', 'add_noise'):
        return port
    if cls in _SAMPLERS | {'RandomNoise'} and port in ('seed', 'noise_seed'):
        return 'seed'
    if cls in _SAMPLERS | {'BasicScheduler'} and port in ('steps', 'denoise', 'scheduler'):
        return port
    if cls in _SAMPLERS | {'KSamplerSelect'} and port == 'sampler_name':
        return port
    if cls in _SAMPLERS | {'CFGGuider'} and port in ('cfg', 'cfg_scale'):
        return 'cfg'
    if cls == 'FluxGuidance' and port == 'guidance':
        return port
    if cls in _LATENTS and port in ('width', 'height', 'batch_size'):
        return port
    if _LOADERS.get(cls) == port:
        return {'vae_name': 'vae', 'clip_name': 'clip'}.get(port, 'model')
    if cls in _LORAS and port == ('lora_name' if cls in ('LoraLoader', 'LoraLoaderModelOnly') else 'loras'):
        return 'loras'
    return None


def _number(x):
    return type(x) in (int, float) and math.isfinite(x)


def _field(raw, role, value, default):
    key = raw['key']
    typ = {'textarea': 'text', 'loras': 'lora_stack'}.get(raw.get('type'), raw.get('type', 'text'))
    _require(typ == _TYPES[role], '字段类型与生成参数不匹配：' + key)
    f = dict(key=key, label=str(raw.get('label') or key), type=typ)
    if role in _LIMITS:
        lo, hi = _LIMITS[role]
        for name, bound in (('min', lo), ('max', hi), ('step', 1)):
            if name == 'step' and name not in raw and typ == 'float':
                continue
            n = raw.get(name, bound)
            if typ == 'seed' and isinstance(n, str) and re.fullmatch('[0-9]{1,20}', n):
                n = int(n)
            _require(_number(n) and (typ == 'float' or type(n) is int))
            n = max(n, lo) if name == 'min' else min(n, hi) if name == 'max' else n
            f[name] = str(n) if typ == 'seed' and n > (1 << 53) - 1 else n
        _require(Decimal(str(f['min'])) <= Decimal(str(f['max'])) and float(f.get('step', 1)) > 0)
    if typ == 'select':
        # Offline lookup: only registered values, never extend options with media input.
        opts = raw.get('options') or list(dict.fromkeys([value, default]))
        _require(isinstance(opts, list) and 0 < len(opts) <= 8192 and all(_resource(x) for x in opts),
                 '工作流选项缺失或无效：' + key)
        f['options'] = list(dict.fromkeys(opts))
    return f


def _bindings(spec, graph):
    defaults = spec.get('defaults', {})
    _require(isinstance(defaults, dict) and isinstance(spec.get('fields'), list))
    has_variants = bool(registry.variants(spec)) or any(
        isinstance(f, dict) and (f.get('virtual') or f.get('variants') or f.get('targets'))
        for f in spec.get('fields') or []
    )
    _require(not has_variants, '该工作流包含运行模式或多变体字段，当前重抽功能暂不支持。')
    keys, locations, roles, bindings = set(), set(), set(), {}
    for raw in spec['fields']:
        _require(isinstance(raw, dict) and isinstance(raw.get('key'), str) and _KEY.fullmatch(raw['key']))
        key = raw['key']
        _require(key not in keys and key not in {'__proto__', 'prototype', 'constructor'}, '工作流字段重复或无效。')
        keys.add(key)
        _require(raw.get('type') != 'image', '工作流含未绑定的图片输入。')
        nid, port = str(raw.get('node', '')), raw.get('input')
        _require(nid in graph and isinstance(port, str) and port in graph[nid]['inputs'], '字段缺少有效落点：' + key)
        node = graph[nid]
        _require((nid, port) not in locations, '工作流字段共用同一落点：' + key)
        locations.add((nid, port))
        role = _role(spec, raw, node['class_type'])
        if role is None:
            _require(key not in defaults or defaults[key] == node['inputs'][port], '非生成字段含覆盖值：' + key)
            continue  # frozen; never publish or apply other widgets
        _require(role not in roles, '工作流存在重复或歧义映射：' + key)
        roles.add(role)
        value = node['inputs'][port]
        _require(not _link(value), '已连线的输入不能覆盖：' + key)
        if role == 'batch_size' and (raw.get('min'), raw.get('max'), raw.get('step')) == (64, 2048, 16):
            # Older setup.auto_fields copied the width grid onto batch. Never round 1 to 64.
            _require(type(value) is int and 1 <= value <= 50, '批次大小无效。')
            continue
        if role == 'loras':
            _require(sum(n['class_type'] in _LORAS for n in graph.values()) == 1,
                     '多个 LoRA 节点不能绑定为同一个栈。')
        if role == 'loras' and port == 'lora_name':
            _require('strength_model' in node['inputs'] and all(not _link(node['inputs'].get(k))
                     for k in ('strength_model', 'strength_clip')), '原生 LoRA 权重缺失或已连线。')
        if role == 'seed':
            _require(type(value) is int, '模板种子必须是整数。')
        if role == 'loras' and port == 'loras':
            _require(isinstance(value, list) or isinstance(value, dict) and '__value__' in value,
                     'LoRA 栈必须有明确的数组落点。')
        if role in ('positive', 'negative'):
            _require(type(value) is str, '文本落点不能是结构化输入。')
        f = _field(raw, role, value, defaults.get(key, value))
        bindings[role] = (f, nid, port)
    _require('seed' in bindings, '工作流没有唯一可写的种子字段。')
    return bindings


def _value(f, v):
    typ = f['type']
    error = '请检查字段类型、范围与可选值：' + f['key']
    if typ == 'text':
        _require(isinstance(v, str) and len(v) <= 16384 and chr(0) not in v and not _path(v), error)
        v.encode('utf8')
        return v
    if typ == 'bool':
        _require(type(v) is bool, error)
        return v
    if typ == 'select':
        _require(type(v) is str and v in f['options'], error)
        return v
    if typ == 'lora_stack':
        _require(isinstance(v, list) and len(v) <= 32, error)
        result = []
        for item in v:
            _require(isinstance(item, dict) and set(item) == {'name', 'strength', 'clipStrength'}
                     and _resource(item['name']) and all(_number(item[k]) and abs(item[k]) <= 100
                     for k in ('strength', 'clipStrength')), error)
            result.append(dict(name=item['name'], strength=float(item['strength']), clipStrength=float(item['clipStrength'])))
        return result
    if typ == 'seed':
        _require(isinstance(v, str) and re.fullmatch('(?:0|[1-9][0-9]{0,19})', v), error)
        n, lo, hi, step = map(int, (v, f['min'], f['max'], f['step']))
        _require(lo <= n <= hi and (n - lo) % step == 0, error)
        return v
    _require(_number(v) and (typ == 'float' or type(v) is int) and f['min'] <= v <= f['max'], error)
    if 'step' in f:
        _require((Decimal(str(v)) - Decimal(str(f['min']))) % Decimal(str(f['step'])) == 0, error)
    return float(v) if typ == 'float' else v


def _stack(raw):
    if isinstance(raw, dict):
        raw = raw.get('__value__', raw.get('loras'))
    _require(isinstance(raw, list) and len(raw) <= 32, 'LoRA 栈结构不受支持。')
    result = []
    for item in raw:
        _require(isinstance(item, dict) and item.get('active', True) is True and item.get('on', True) is True,
                 '存在禁用或无法识别的 LoRA 条目。')
        model = item.get('strength', item.get('model_weight', 1.0))
        clip = item.get('clipStrength', item.get('clip_weight', model))
        _require(type(model) in (float, int, str) and type(clip) in (float, int, str))
        _require(_resource(item.get('name')) and math.isfinite(float(model)) and math.isfinite(float(clip)),
                 'LoRA 名称或权重无效。')
        result.append(dict(name=item['name'], strength=float(model), clipStrength=float(clip)))
    return result


def _read(graph, binding):
    f, nid, port = binding
    inputs = graph[nid]['inputs']
    value = inputs[port]
    if f['type'] == 'seed' and type(value) is int:
        return str(value)
    if port == 'lora_name':
        weight = inputs['strength_model']
        return [dict(name=value, strength=weight, clipStrength=inputs.get('strength_clip', weight))]
    if port == 'loras':
        return _stack(value)
    return value


def _write(graph, binding, v):
    f, nid, port = binding
    inputs = graph[nid]['inputs']
    if port == 'lora_name':
        _require(len(v) == 1, '原生 LoRA 加载器只能使用一项。')
        entry = v[0]
        inputs[port] = entry['name']
        inputs['strength_model'] = entry['strength']
        if 'strength_clip' in inputs:
            inputs['strength_clip'] = entry['clipStrength']
        else:
            _require(entry['strength'] == entry['clipStrength'], '仅 Model 节点无法承载独立 CLIP 权重。')
    elif port == 'loras':
        # Preserve the template's representation and its private widget flags. Never
        # import flags, arbitrary keys or disabled rows from the media evidence.
        raw = inputs[port]
        rows = raw.get('__value__') if isinstance(raw, dict) else raw
        _require(isinstance(rows, list))
        _stack(rows)
        updated = []
        for i, item in enumerate(v):
            original = rows[i] if i < len(rows) else {}
            row = dict(original, name=item['name'])
            for key in ('strength', 'clipStrength'):
                weight = item[key]
                if key not in original and key == 'clipStrength' and weight == item['strength'] and original:
                    continue
                if isinstance(original.get(key), str):
                    row[key] = original[key] if float(original[key]) == weight else str(weight)
                else:
                    row[key] = weight
            updated.append(row)
        inputs[port] = dict(raw, __value__=updated) if isinstance(raw, dict) else updated
    else:
        inputs[port] = int(v) if f['type'] == 'seed' else v


def _exact(evidence, template, bindings):
    # Reconstruct each permitted delta; never skip a source widget, link, node or extra key.
    if not evidence or set(evidence) != set(template):
        return None
    test = copy.deepcopy(template)
    values = {}
    try:
        for f, nid, port in bindings.values():
            binding = f, nid, port
            value = _value(f, _read(evidence, binding))
            values[f['key']] = value
            _write(test, binding, value)
            if f['type'] == 'float' and type(evidence[nid]['inputs'][port]) is int:
                test[nid]['inputs'][port] = int(value)
            if port == 'lora_name':
                for weight in ('strength_model', 'strength_clip'):
                    if type(evidence[nid]['inputs'].get(weight)) is int:
                        test[nid]['inputs'][weight] = int(test[nid]['inputs'][weight])
        def clean(graph):
            return {k: {p: v for p, v in node.items() if p != '_meta'} for k, node in graph.items()}
        if _canonical(clean(test)) == _canonical(clean(evidence)):
            return values
    except (KeyError, TypeError, ValueError, OverflowError):
        pass
    return None


def _source(parsed):
    values = dict(parsed.get('settings', {}))
    for k in ('positive', 'negative', 'model', 'vae', 'clip'):
        if parsed.get(k):
            values[k] = parsed[k]
    if parsed.get('loras'):
        values['loras'] = _stack(parsed['loras'])
    return values


def _random_seed(f, old):
    lo, hi, step = map(int, (f['min'], f['max'], f['step']))
    count = (hi - lo) // step + 1
    _require(count > 1, '种子范围没有其他可选值。')
    index = secrets.randbelow(count - 1)
    if lo + index * step >= int(old):
        index += 1
    return str(lo + index * step)


def _mapped_value(role, f, value):
    if f['type'] != 'select':
        return _value(f, value)
    alias = {'euler a': 'euler_ancestral', 'k_euler_ancestral': 'euler_ancestral', 'k_euler': 'euler',
             'dpm++ 2m': 'dpmpp_2m', 'dpm++ 2m sde': 'dpmpp_2m_sde', 'k_dpmpp_2m': 'dpmpp_2m'}
    key = value.casefold()
    if role == 'sampler_name' and value not in f['options']:
        key = alias.get(key, key)
    def match(item):
        item = item.replace(chr(92), '/').casefold()
        if role in ('model', 'vae', 'clip'):
            item = item.rsplit('/', 1)[-1]
            return item == key or item.removesuffix('.safetensors') == key
        return item == key
    matches = [item for item in f['options'] if match(item)]
    _require(len(matches) <= 1, '候选项重名，请先消除歧义。')
    return matches[0] if matches else None


def _plan(view, spec, template, bindings, exact, params, evidence):
    mapped = exact is None
    view['fields'] = [f for f, _, _ in bindings.values()]
    original, defaults = {}, []
    unused = dict(view['unmapped']) if mapped else {}
    if mapped:
        view['warnings'].append('原图与工作流不是同一份执行图，请确认映射差异。')
        _require(not evidence['ambiguous'], '原图含多个采样阶段，无法唯一映射。')
        view['warnings'].extend(evidence['warnings'])
        if evidence['from_pixels']:
            for side in ('width', 'height'):
                if side in unused:
                    unused['media_' + side] = unused.pop(side)
        parsed = evidence['parsed']
        # Only a mapped, already eligible source may explicitly clear the template text.
        if parsed.get('empty_negative'):
            unused['negative'] = ''
        if 'without_loras' in parsed and 'positive' in bindings:
            unused['positive'] = parsed['without_loras']
            view['warnings'].append('正向中的 LoRA 标签已单独列出，避免重复加载。')
    values = {}
    for role, binding in bindings.items():
        f, nid, port = binding
        key = f['key']
        if not mapped:
            value = exact[key]
        elif role in unused:
            value = _mapped_value(role, f, unused[role])
            if value is not None:
                raw = unused.pop(role)
                if raw != value:
                    view['warnings'].append(f'{key} 已按工作流候选值转换：{raw} → {value}')
        else:
            value = None
        if value is not None:
            original[key] = value
        else:
            value = (spec.get('defaults') or {}).get(key, _read(template, binding))
            if role == 'seed' and type(value) is int:
                value = str(value)
            if role == 'loras':
                value = _stack(value)
            value = _value(f, value)
            defaults.append(key)
        values[key] = value
    view.update(original=original, defaults=defaults, unmapped=unused)
    if params is None:
        seed = bindings['seed'][0]
        values[seed['key']] = _random_seed(seed, values[seed['key']])
    else:
        _require(type(params) is dict and set(params) == set(values), '请完整提交且仅提交当前可调字段。')
        values = {f['key']: _value(f, params[f['key']]) for f, _, _ in bindings.values()}
    graph = copy.deepcopy(template)
    for binding in bindings.values():
        _write(graph, binding, values[binding[0]['key']])
    _check_graph(graph)
    view.update(mode='mapped' if mapped else 'exact', params=values)
    return graph


def build(path: Path, verify, workflow: str = '', params: dict | None = None) -> tuple[dict, dict | None, str]:
    """Read a fresh template snapshot. Only the initial prepare generates randomness."""
    evidence = metadata.inspect_evidence(path, verify=verify)
    source = evidence['graph']
    parsed = evidence['parsed']
    view = dict(workflows=[], workflow='', mode='unavailable', fields=[], params={}, original={},
                unmapped={}, defaults=[], warnings=[], blocked='')
    fingerprint = ''
    try:
        view['unmapped'] = _source(parsed)
        _require(isinstance(workflow, str) and (not workflow or registry.valid_id(workflow)), '工作流标识无效。')
        view['workflow'] = workflow
        with registry.spec_lock():
            specs = registry.load_all(refresh=True)
            view['workflows'] = [{'id': k, 'title': str(s.get('name') or k)} for k, s in sorted(specs.items())]
            _require(not evidence['blocked'], evidence['blocked'])
            _require(not evidence['external'], '原图含未绑定的外部输入。')
            _require(parsed.get('source') and set(view['unmapped']) - {'width', 'height'}, '没有可用的原图生成参数。')
            if source:
                _check_graph(source)
            _require(not workflow or workflow in specs, '工作流已移除或无效。')
            selected = None
            for wid, spec in sorted(specs.items()):
                if (workflow and wid != workflow) or (not workflow and not source):
                    continue
                try:
                    template = registry.load_graph(spec)
                    fp = _digest(spec, template)
                    if workflow:
                        fingerprint = fp
                    _check_graph(template)
                    bindings = _bindings(spec, template)
                    exact = _exact(source, template, bindings)
                except (ValueError, KeyError, TypeError, OSError, CliError, OverflowError, RecursionError):
                    if workflow:
                        raise
                    continue
                if workflow or exact is not None:
                    _require(selected is None, '匹配到多个工作流，请明确选择。')
                    selected = wid, spec, template, bindings, exact, fp
        _require(selected is not None, '请先选择一个已注册的工作流。')
        wid, spec, template, bindings, exact, fingerprint = selected
        view['workflow'] = wid
        graph = _plan(view, spec, template, bindings, exact, params, evidence)
        return view, graph, fingerprint
    except _Blocked as exc:
        view['blocked'] = str(exc)
    except (ValueError, KeyError, TypeError, OSError, CliError, OverflowError, RecursionError, ArithmeticError):
        view['blocked'] = '工作流或原图参数无效，请重新检查。'
    # A blocked plan has no form. Keep every copyable original visible in the diff.
    view['unmapped'].update(view['original'])
    return view, None, fingerprint
