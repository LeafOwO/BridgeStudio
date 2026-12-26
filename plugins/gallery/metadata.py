"""只读媒体标签，投影为 transferEdit 参数；不解码帧、不执行工作流、不访问插件状态。"""
from __future__ import annotations

import json
import math
import os
import re
import struct
import zlib
from collections import deque
from pathlib import Path


from agentbridge import media_meta as _shared_media_meta
from agentbridge.media_meta import _FIELDS, _MAX_LINKS, _MAX_NODES, _MAX_TAG, _MAX_TEXT, _check

_IMAGES = {'.png', '.jpg', '.jpeg', '.webp'}
_VIDEO = {'.mp4', '.mov', '.webm', '.mkv'}


def _text(value, limit=_MAX_TEXT):
    if not isinstance(value, str) or len(value) > limit or '\0' in value:
        return ''
    try:
        value.encode('utf-8')  # JSON 转义产生的孤立代理码位不能进索引
    except UnicodeError:
        return ''
    return value.strip()


def _object(value):
    if isinstance(value, dict):
        return value
    if not isinstance(value, str) or len(value) > _MAX_TAG:
        return {}
    text = value.strip()
    if not text.startswith('{') or text.count('{') + text.count('[') > 32768:
        return {}
    try:
        obj = json.loads(text, parse_int=lambda s: int(s) if len(s) <= 40 else None,
                         parse_constant=lambda _: None)
        return obj if isinstance(obj, dict) else {}
    except (ValueError, RecursionError):
        return {}


def _decimal(value):
    if type(value) is int:
        return str(value)
    if isinstance(value, str) and len(value) <= 40 and re.fullmatch(r'[+-]?[0-9]+', value.strip()):
        return str(int(value))
    return ''


def _number(value):
    if type(value) not in (int, float, str) or isinstance(value, str) and len(value) > 64:
        return None
    try:
        number = float(value)
    except (ValueError, OverflowError):
        return None
    return number if math.isfinite(number) and abs(number) <= 1_000_000 else None


def _settings(values):
    out = {}
    seed = _decimal(values.get('seed'))
    if seed:
        out['seed'] = seed
    for key in ('steps', 'width', 'height'):
        number = int(_decimal(values.get(key)) or 0)
        if 0 < number <= (100000 if key == 'steps' else 32768):
            out[key] = number
    for key in ('cfg', 'denoise'):
        value = _number(values.get(key))
        if value is not None:
            out[key] = value
    for key in ('sampler_name', 'scheduler'):
        value = _text(values.get(key), 128)
        if value and value.isprintable():
            out[key] = value
    return out


def _result(source='', positive='', negative='', settings=None, model='', loras=()):
    data = dict(positive=_text(positive), negative=_text(negative), settings=settings or {}, source=source)
    if model:
        data['model'] = model
    if loras:
        data['loras'] = loras
    return data


def _novelai(fields):
    obj = _object(fields.get('comment'))
    settings = _settings(dict(seed=obj.get('seed'), steps=obj.get('steps'), cfg=obj.get('scale'),
                              sampler_name=obj.get('sampler'), scheduler=obj.get('noise_schedule'),
                              width=obj.get('width'), height=obj.get('height')))
    positive = _text(obj.get('prompt')) or _text(fields.get('description'))
    negative = _text(obj.get('uc')) or _text(obj.get('negative_prompt'))
    # 即使 Comment 损坏，也只保留明确标识的来源和可用的回退字段。
    return _result('novelai', positive, negative, settings)


def _basename(value):
    return _text(value, 512).replace('\\', '/').rsplit('/', 1)[-1]


def _a1111(text, *, details=False):
    text = _text(text, 65536).replace('\r\n', '\n').replace('\r', '\n')
    match = None
    for match in re.finditer(r'(?im)^[ \t]*Steps[ \t]*:[ \t]*[0-9][^\n]*', text):
        pass
    if not match:
        return None
    # 只读取参数行的顶层键；避免把附加 JSON、引用字段里的 Seed 等当作采样值。
    values, quote, depth, start = {}, False, 0, 0
    line = match[0] + ','
    for i, char in enumerate(line):
        if char == '"' and (not i or line[i-1] != '\\'):
            quote = not quote
        elif not quote:
            if char in '[{(':
                depth += 1
            elif char in ']})':
                depth = max(0, depth - 1)
            elif char == ',' and not depth:
                key, _, value = line[start:i].partition(':')
                values[key.strip().lower()] = value.strip().strip('"')
                start = i + 1
    raw = dict(steps=values.get('steps'), cfg=values.get('cfg scale'), seed=values.get('seed'),
               sampler_name=values.get('sampler'), scheduler=values.get('schedule type') or values.get('scheduler'),
               denoise=values.get('denoising strength'))
    size = re.fullmatch(r'([0-9]{1,6})\s*[xX×]\s*([0-9]{1,6})', values.get('size', ''))
    if size:
        raw.update(width=size[1], height=size[2])
    settings = _settings(raw)
    if 'steps' not in settings or not {'seed', 'cfg', 'sampler_name'} & settings.keys():
        return None
    parts = re.split(r'(?im)^[ \t]*Negative prompt[ \t]*:', text[:match.start()], maxsplit=1)
    result = _result('a1111', parts[0], parts[1] if len(parts) == 2 else '', settings, _basename(values.get('model')))
    if details:
        _a1111_details(values, result)
        if len(parts) == 2 and _explicit_blank(parts[1]):
            result['empty_negative'] = True
    return result


# API 图与 UI 图共用遍历。UI 只映射已知控件位置，不从任意文本/备注猜提示词。
_WIDGETS = {
    'ksampler': 'seed steps cfg sampler_name scheduler denoise',
    'ksampleradvanced': 'add_noise noise_seed steps cfg sampler_name scheduler start end leftover',
    'cliptextencode': 'text', 'cliptextencodesdxl': 'w h x y tw th text_g text_l',
    'cliptextencodeflux': 'clip_l t5xxl', 'cliptextencodesd3': 'clip_l clip_g t5xxl',
    'checkpointloadersimple': 'ckpt_name', 'checkpointloader': 'config ckpt_name',
    'unetloader': 'unet_name', 'loraloader': 'lora_name strength_model strength_clip',
    'loraloadermodelonly': 'lora_name strength_model', 'emptylatentimage': 'width height',
    'emptysd3latentimage': 'width height', 'primitivestring': 'value', 'primitivestringmultiline': 'value',
    'primitivenode': 'value', 'randomnoise': 'noise_seed', 'ksamplerselect': 'sampler_name',
    'basicscheduler': 'scheduler steps denoise', 'cfgguider': 'cfg', 'fluxguidance': 'guidance',
}


def _id(value):
    return str(value) if type(value) in (str, int) and len(str(value)) <= 128 else ''


def _link(value):
    if isinstance(value, list) and len(value) == 2 and type(value[1]) is int:
        return _id(value[0])
    return ''


def _nodes(obj):
    ui = isinstance(obj.get('nodes'), list)
    raw = obj['nodes'] if ui else obj
    if len(raw) > _MAX_NODES:
        return {}
    links, nodes = {}, {}
    if ui:
        edges = obj.get('links') or []
        if not isinstance(edges, list) or len(edges) > _MAX_LINKS:
            return {}
        for edge in edges:
            if isinstance(edge, list) and len(edge) >= 4:
                links[_id(edge[0])] = [_id(edge[1]), edge[2]]
            elif isinstance(edge, dict):
                links[_id(edge.get('id'))] = [_id(edge.get('origin_id')), edge.get('origin_slot', 0)]
    total = 0
    for key, node in (enumerate(raw) if ui else raw.items()):
        if not isinstance(node, dict) or (ui and node.get('mode') in (2, 4)):
            continue
        nid = _id(node.get('id') if ui else key)
        kind = _text(node.get('type' if ui else 'class_type'), 128).lower()
        if not nid or not kind:
            continue
        inputs = node.get('inputs') or {}
        if ui:
            widgets = node.get('widgets_values')
            values = dict(widgets) if isinstance(widgets, dict) else {}
            if isinstance(widgets, list):
                names = _WIDGETS.get(kind, '').split()
                # 新旧 UI 控件序列有无 control_after_generate 两种形式。
                index = 1 if kind == 'ksampler' else 2
                if kind in ('ksampler', 'ksampleradvanced') and len(widgets) > index and (
                        len(widgets) > len(names) or _text(widgets[index], 32).lower() in
                        ('fixed', 'randomize', 'increment', 'decrement')):
                    names.insert(index, '_control')
                values.update(zip(names, widgets))
            if isinstance(inputs, list):
                for port in inputs:
                    if isinstance(port, dict):
                        name, edge = _text(port.get('name'), 128), _id(port.get('link'))
                        if name and edge and edge in links:
                            values[name] = links[edge]
            inputs = values
        if not isinstance(inputs, dict) or len(inputs) > 256:
            return {}
        total += len(inputs)
        if total > _MAX_LINKS:
            return {}
        nodes[nid] = kind, inputs
    return nodes


def _sampler(nodes):
    # 从实际保存节点逆向找最近采样段；缺保存节点时使用图中首个采样器。
    candidates, pending = [], deque()
    for nid, (kind, _) in nodes.items():
        if ('ksampler' in kind and 'select' not in kind) or 'samplercustom' in kind:
            candidates.append(nid)
        if kind.startswith('save') or 'videocombine' in kind:
            pending.append(nid)
    known, seen = set(candidates), set()
    while pending:
        nid = pending.popleft()
        if nid in known:
            return nodes[nid][1]
        if nid not in seen and nid in nodes:
            seen.add(nid)
            pending.extend(_link(v) for v in nodes[nid][1].values() if _link(v))
    return nodes[candidates[0]][1] if candidates else {}


def _explicit_blank(value):
    # A filtered, missing or unresolved value is not an instruction to clear a prompt.
    return isinstance(value, str) and len(value) <= _MAX_TEXT and not value.strip()


def _conditioning(nodes, ref, role):
    # 单次遍历每个节点最多一次。JoinString 多次引用、环和超深链均不会指数展开。
    seen = set()

    def visit(value, depth):
        if depth > 32:
            return None
        nid = _link(value)
        if not nid:
            return '' if _explicit_blank(value) else (_text(value) or None)
        if nid in seen or nid not in nodes:
            return None
        seen.add(nid)
        kind, inputs = nodes[nid]
        if 'conditioningzeroout' in kind:
            return None
        for key in ('layout_json', 'prompt_json', 'json_prompt', 'bbox_prompt', 'bbox_json', 'layout', 'moss_prompt', role, 'text', 'prompt', 'value', 'string'):
            raw = inputs.get(key)
            if isinstance(raw, dict):
                raw = json.dumps(raw, ensure_ascii=False)
            if isinstance(raw, str) and raw.lstrip().startswith(('{', '[')):
                return _text(raw) or None
        keys = [role, 'text', 'prompt', 'caption', 'value', 'string', 'text_g', 'text_l',
                'clip_l', 'clip_g', 't5xxl', 'conditioning', 'conditioning_1', 'conditioning_2']
        sep = ' '
        active = inputs.get('active')
        if active is False or (isinstance(active, str) and active.strip().lower() in ('false', '0', 'no')):
            return None
        if ('join' in kind and 'string' in kind) or 'promptcomposer' in kind:
            indexed = [(int(m[1]), k) for k in inputs if (m := re.fullmatch(r'(?:string|text)_?([0-9]{1,4})', k))]
            keys = [k for _, k in sorted(indexed)]
            delim = inputs.get('delimiter')
            if isinstance(delim, str) and len(delim) <= 64:
                sep = delim
        parts, count, blank = [], 0, False
        for key in keys:
            if key in inputs:
                part = visit(inputs[key], depth + 1)
                if part == '':
                    blank = True
                if part:
                    count += len(part) + (len(sep) if parts else 0)
                    if count > _MAX_TEXT:
                        return None
                    parts.append(part)
        return sep.join(dict.fromkeys(parts)) if parts or blank else None
    return visit(ref, 0)


def _stack_entries(inputs):
    """Read structured loader slots only. Never infer an enabled Zml item from its name."""
    def unwrap(v):
        return v.get("__value__", v) if isinstance(v, dict) else v

    def pick(row, *keys):
        return next((unwrap(row[k]) for k in keys if k in row and unwrap(row[k]) is not None), None)

    def visit(value, depth=0):
        value = unwrap(value)
        if depth > 8:
            return
        if isinstance(value, list):
            for v in value:
                yield from visit(v, depth + 1)
        elif isinstance(value, dict):
            if any(k in value for k in ("item_type", "lora", "name", "lora_name", "file_name", "filename", "path")):
                yield value
            else:
                for v in value.values():
                    yield from visit(v, depth + 1)

    for key, val in inputs.items():
        strict = key == "lora_loader_data"
        slot = re.fullmatch(r"lora_?\d+", key, re.I)
        if not (strict or slot or key in ("loras", "lora_stack", "lora_list", "lora_data")):
            continue
        raw = unwrap(val)
        if isinstance(raw, str):
            if len(raw) > 4 * 1024 * 1024:
                continue
            try:
                raw = json.loads(raw)
            except (ValueError, RecursionError):
                continue
        if isinstance(raw, dict):
            raw = raw.get("entries", raw.get("loras", raw))
        for row in visit(raw):
            if strict and (row.get("item_type") != "lora" or row.get("enabled") is not True):
                continue
            if row.get("item_type", "lora") != "lora" or any(
                    str(unwrap(row.get(k, True))).lower() in ("false", "0", "no", "off", "") for k in ("enabled", "on", "active")):
                continue
            name = pick(row, "lora_name", "lora", "name", "filename", "file_name", "path")
            if not isinstance(name, str) or not name.strip():
                continue
            mw = pick(row, "weight", "model_weight", "strength", "strength_model", "model_strength", "lora_weight", "stength")
            cw = pick(row, "clip_weight", "clipStrength", "strength_clip", "clip_strength", "strengthTwo")
            yield name.strip(), mw if mw is not None else 1.0, cw, "lora_manager" if key == "loras" else key


def _stack(inputs):
    for name, mw, cw, origin in _stack_entries(inputs):
        weight = _number(mw)
        clip = weight if cw is None else _number(cw)
        if _basename(name) and weight is not None and clip is not None:
            yield dict(name=_basename(name), model_weight=weight, clip_weight=clip, origin=origin)


def _model(nodes, ref):
    model, loras, seen = '', [], set()
    nid = _link(ref)
    while nid in nodes and nid not in seen and len(seen) < 64:
        seen.add(nid)
        kind, inputs = nodes[nid]
        if 'loader' in kind:
            model = _basename(inputs.get('ckpt_name') or inputs.get('unet_name')) or model
            name = _basename(inputs.get('lora_name') or inputs.get('lora_名称'))
            if name and 'lora' in kind and len(loras) < 32:
                item = {'name': name}
                for key, src in (('model_weight', 'strength_model'), ('clip_weight', 'strength_clip')):
                    raw_w = inputs.get(src)
                    if raw_w is None and (src == 'strength_model' or 'lora_名称' in inputs):
                        raw_w = inputs.get('模型_强度')
                    weight = _number(raw_w)
                    if weight is not None:
                        item[key] = weight
                loras.append(item)
        loras.extend(reversed(list(_stack(inputs))[:max(0, 32 - len(loras))]))
        nid = _link(inputs.get('model')) or _link(inputs.get('模型'))
    return model, loras[::-1]


def _comfy(obj, *, details=False):
    nodes = _nodes(obj)
    sampler = _sampler(nodes)
    if not sampler:
        return None

    def parent(key):
        return nodes.get(_link(sampler.get(key)), ('', {}))[1]

    def resolve(value, key):
        for _ in range(16):
            if not _link(value):
                return value
            src = nodes.get(_link(value), ('', {}))[1]
            value = next((src[k] for k in (key, 'value', 'seed', 'noise_seed', 'number', 'string') if k in src), None)
        return None

    guider, noise, sigmas = parent('guider'), parent('noise'), parent('sigmas')
    positive = sampler.get('positive', guider.get('positive', guider.get('conditioning')))
    negative = sampler.get('negative', guider.get('negative'))
    raw = {k: sampler.get(k, sigmas.get(k)) for k in ('steps', 'scheduler', 'denoise')}
    raw['seed'] = sampler.get('seed', sampler.get('noise_seed', noise.get('noise_seed')))
    raw['cfg'] = sampler.get('cfg', guider.get('cfg'))
    raw['sampler_name'] = sampler.get('sampler_name', sampler.get('sampler'))
    latent = parent('latent_image')
    for k in ('width', 'height'):
        raw[k] = latent.get(k, sampler.get(k))
    settings = _settings({k: resolve(v, k) for k, v in raw.items()})
    pos = _conditioning(nodes, positive, 'positive')
    neg = _conditioning(nodes, negative, 'negative')
    model, loras = _model(nodes, sampler.get('model', guider.get('model')))
    if pos or neg or settings or loras:
        result = _result('comfyui', pos, neg, settings, model, loras)
        if details and neg == '':
            result['empty_negative'] = True
        return result
    return None


def _swarmui_loras(raw):
    """SwarmUI 的 loras 字段："name:w1:w2, name:w, name"。"""
    if not isinstance(raw, str):
        return []
    out = []
    for part in raw.split(","):
        part = part.strip()
        if not part:
            continue
        fields = part.split(":")
        weights: list[str] = []
        while len(fields) > 1 and len(weights) < 2 and re.fullmatch(r"\s*[-+]?\d*\.?\d+\s*", fields[-1]):
            weights.insert(0, fields.pop())
        name = ":".join(fields).strip()
        if not name:
            continue
        model_weight = _number(weights[0]) if weights else 1.0
        clip_weight = _number(weights[1]) if len(weights) > 1 else model_weight
        out.append({"name": name, "model_weight": model_weight, "clip_weight": clip_weight,
                    "origin": "swarmui"})
    return out


def _parse(fields, png, *, details=False):
    if png and any(_text(fields.get(k), 128).casefold() == 'novelai' for k in ('software', 'source')):
        return _novelai(fields)
    # VideoHelperSuite 的 comment 常为 {prompt, workflow}；原生视频也可各自单独存标签。
    candidates = [fields.get(k) for k in ('prompt', 'workflow', 'comment', 'description', 'parameters')]
    for value in candidates:
        obj = _object(value)
        if not obj:
            continue
        p = obj.get("sui_image_params")
        if isinstance(p, dict):
            settings = _settings({**p, "cfg": p.get("cfgscale", p.get("cfg")), "sampler_name": p.get("sampler")})
            return _result("swarmui", p.get("prompt"), p.get("negativeprompt") or p.get("negative_prompt"),
                           settings, _basename(p.get("model")), _swarmui_loras(p.get("loras"))[:32])
        for graph in (obj, _object(obj.get('prompt')), _object(obj.get('workflow'))):
            if graph:
                result = _comfy(graph, details=details)
                if result:
                    return result
    for key in ('parameters', 'comment', 'description'):
        result = _a1111(fields.get(key), details=details)
        if result:
            return result
    return None


def _read_tags(path, verify):
    return _shared_media_meta.read_container_tags(path, verify)


def inspect_media(path: Path, *, verify=None) -> dict:
    """只检查调用方已校验的本地媒体；空、超限、无标记或不支持时返回四个空字段。

    source 为 comfyui / novelai / a1111。settings 只含可回填键，seed 始终为十进制字符串。
    视频只读标准 MP4/MOV 文本项与 Matroska 标签，不猜测媒体帧中偶然出现的 JSON。
    """
    fields, size, _ = _read_tags(path, verify)
    try:
        result = _parse(fields, Path(path).suffix.lower() == '.png')
        if result and size and not {'width', 'height'} & result['settings'].keys():
            result['settings'].update(zip(('width', 'height'), size))
        return result or _result()
    except (ValueError, TypeError, OverflowError, RecursionError):
        return _result()


def _unique(pairs):
    result = dict(pairs)
    _check(len(result) == len(pairs))
    return result


def _strict_object(text):
    # Do not compare a lossy parse (duplicate keys, NaN or integers replaced with None).
    obj = json.loads(text, object_pairs_hook=_unique)
    json.dumps(obj, ensure_ascii=False, allow_nan=False).encode('utf8')
    return obj if isinstance(obj, dict) else {}


def _api_evidence(fields):
    # UI widgets and free-form comments never grant an exact match.
    if 'prompt' not in fields:
        return None
    obj = _strict_object(fields['prompt'])
    if not obj or 'nodes' in obj and isinstance(obj['nodes'], list):
        return None
    _check(len(obj) <= _MAX_NODES and all(isinstance(n, dict) and isinstance(n.get('inputs'), dict)
           and isinstance(n.get('class_type'), str) and n['class_type'].strip() for n in obj.values()))
    _check(len(_nodes(obj)) == len(obj))
    return obj


_WEIGHT = r'[+-]?(?:[0-9]{1,16}(?:[.][0-9]{0,16})?|[.][0-9]{1,16})'
_TAG = re.compile(rf'<lora:([^:<>]{{1,256}}):({_WEIGHT})(?::({_WEIGHT}))?>', re.I)


def _a1111_details(values, parsed):
    if values.get('vae'):
        parsed['vae'] = _basename(values['vae'])
    for name, key in [('batch size', 'batch_size'), ('clip skip', 'clip_skip'), ('hires steps', 'hires_steps')]:
        n = int(_decimal(values.get(name)) or 0)
        if 0 < n <= 100000:
            parsed['settings'][key] = n
    prompt = parsed['positive']
    tags = list(_TAG.finditer(prompt))
    _check(len(tags) == prompt.lower().count('<lora:') <= 32)
    if tags:
        parsed['loras'] = [dict(name=t[1], model_weight=float(t[2]), clip_weight=float(t[3] or t[2]))
                           for t in tags]
        parsed['without_loras'] = _TAG.sub('', prompt).strip()


def _extra_comfy(nodes, parsed):
    sampler = _sampler(nodes)
    def ins(ref):
        return nodes.get(_link(ref), ('', {}))[1]

    latent = ins(sampler.get('latent_image'))
    batch = int(_decimal(latent.get('batch_size')) or 0)
    if 0 < batch <= 100000:
        parsed['settings']['batch_size'] = batch
    for port in ('start_at_step', 'end_at_step', 'add_noise', 'return_with_leftover_noise'):
        value = sampler.get(port)
        if type(value) is bool or type(value) is int and abs(value) <= 100000:
            parsed['settings'][port] = value
        elif value in ('enable', 'disable'):
            parsed['settings'][port] = value == 'enable'
    for port, key in (('vae_name', 'vae'), ('clip_name', 'clip')):
        choices = {_basename(inputs.get(port)) for _, inputs in nodes.values() if _basename(inputs.get(port))}
        if len(choices) == 1:
            parsed[key] = choices.pop()
    # Preserve application order across native and Manager loaders.
    ref = sampler.get('model', ins(sampler.get('guider')).get('model'))
    seen, groups = set(), []
    while _link(ref) in nodes:
        nid = _link(ref)
        _check(nid not in seen and len(seen) < 64)
        seen.add(nid)
        kind, inputs = nodes[nid]
        if 'lora' in kind:
            items = []
            if 'lora_loader_data' in inputs or any(k in inputs for k in ('lora_stack', 'lora_list', 'lora_data')) or 'power lora' in kind:
                items.extend(_stack(inputs))
            elif 'loras' in inputs:
                raw = inputs['loras']
                if isinstance(raw, dict):
                    raw = raw.get('__value__', raw.get('loras'))
                _check(isinstance(raw, list) and len(raw) <= 32)
                for item in raw:
                    _check(isinstance(item, dict))
                    if item.get('active', True) is False:
                        continue
                    name = _basename(item.get('name'))
                    model = _number(item.get('strength', 1.0))
                    clip = _number(item.get('clipStrength', model))
                    _check(name and model is not None and clip is not None)
                    items.append(dict(name=name, model_weight=model, clip_weight=clip))
            elif 'lora_name' in inputs:
                name = _basename(inputs['lora_name'])
                model = _number(inputs.get('strength_model', 1.0))
                clip = _number(inputs.get('strength_clip', model))
                _check(name and model is not None and clip is not None)
                items.append(dict(name=name, model_weight=model, clip_weight=clip))
            groups.append(items)
        ref = inputs.get('model')
    if groups:
        parsed['loras'] = [x for group in reversed(groups) for x in group]
        _check(len(parsed['loras']) <= 32)


def inspect_evidence(path: Path, *, verify) -> dict:
    """Private evidence only: never cache, return over HTTP, or execute the media graph."""
    fields, size, duplicate = _read_tags(path, verify)
    parsed, graph, blocked, warnings = _result(), None, '', []
    from_pixels = ambiguous = external = False
    try:
        png = Path(path).suffix.lower() == '.png'
        parsed = _parse(fields, png, details=True) or _result()
        _check(not duplicate)
        if parsed['source'] == 'comfyui':
            graph = _api_evidence(fields)
            candidates = [graph] if graph else [_object(fields.get(k)) for k in
                                                 ('prompt', 'workflow', 'comment', 'description', 'parameters')]
            for obj in candidates:
                for candidate in (obj, _object(obj.get('prompt')), _object(obj.get('workflow'))):
                    if not candidate:
                        continue
                    nodes = _nodes(candidate)
                    if nodes and _comfy(candidate):
                        # UI graphs may omit file widgets in the projection. Class names
                        # still identify required media that has no reroll binding.
                        external = any(re.search('(?:load|read|import|open)[ _-]*(?:image|mask|audio|video|url|file|latent|text)', kind)
                                       or any(isinstance(inputs.get(k), str) and inputs[k] for k in
                                              ('image', 'video', 'audio', 'mask', 'file', 'file_path', 'path', 'url'))
                                       for kind, inputs in nodes.values())
                        ambiguous = sum(('ksampler' in kind and 'select' not in kind) or 'samplercustom' in kind
                                        for kind, _ in nodes.values()) > 1
                        _extra_comfy(nodes, parsed)
                        break
                else:
                    continue
                break
        elif parsed['source'] == 'a1111':
            for key in ('parameters', 'comment', 'description'):
                full = _a1111(fields.get(key), details=True)
                if full:
                    parsed = full
                    break
        elif parsed['source'] == 'novelai':
            if fields.get('comment'):
                info = _strict_object(fields['comment'])
                if not parsed['negative'] and any(_explicit_blank(info.get(k)) for k in ('uc', 'negative_prompt')):
                    parsed['empty_negative'] = True
                if _text(info.get('model'), 512):
                    parsed['model'] = _basename(info['model'])
                for key in ('cfg_rescale', 'sm', 'sm_dyn', 'dynamic_thresholding'):
                    value = info.get(key)
                    if type(value) is bool or _number(value) is not None:
                        parsed['settings'][key] = value
        if parsed['source'] and size and not {'width', 'height'} & parsed['settings'].keys():
            parsed['settings'].update(zip(('width', 'height'), size))
            from_pixels = True
            warnings.append('尺寸来自媒体像素，仅供参考，未写入生成尺寸。')
    except (ValueError, TypeError, OverflowError, RecursionError, KeyError):
        blocked = '原图参数损坏、重复或存在歧义，请检查原图。'
        graph = None
    return dict(parsed=parsed, graph=graph, blocked=blocked, warnings=warnings,
                from_pixels=from_pixels, ambiguous=ambiguous, external=external)


__all__ = ['inspect_media', 'inspect_evidence']
