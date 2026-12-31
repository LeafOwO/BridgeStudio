"""只读媒体标签，投影为 transferEdit 参数；不解码帧、不执行工作流、不访问插件状态。"""
from __future__ import annotations

import hashlib
import json
import math
import re
import runpy
from collections import deque
from functools import lru_cache
from itertools import islice
from pathlib import Path

from agentbridge import MAX_PROMPT_CHARS, config, style_record
from agentbridge.media_meta import _MAX_LINKS, _MAX_NODES, _MAX_TAG, _check, read_container_tags, split_gallery_loras


@lru_cache(maxsize=1)
def inspector():
    # Load the bundled parser alone, without importing ComfyUI.
    path = config.ROOT / 'companions' / 'ComfyUI-Image-Meta-Inspector' / 'parsers.py'
    return runpy.run_path(str(path))


class PromptTooLong(ValueError):
    def __init__(self, reason=''):
        super().__init__(reason or f'提示词超过 {MAX_PROMPT_CHARS:,} 字符，无法完整提取。')


def _text(value, limit=MAX_PROMPT_CHARS):
    if limit == MAX_PROMPT_CHARS and isinstance(value, str) and len(value) > limit:
        raise PromptTooLong()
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
    if not text.startswith('{'):
        return {}
    try:
        # 结构预算仅计算容器，提示词里的权重括号、嵌套 JSON 文本不算节点。
        if text.count('{') + text.count('[') > 32768:
            pos = containers = 0
            token = re.compile(r'["{\[]')
            while match := token.search(text, pos):
                pos = match.end()
                if match[0] == '"':
                    _, pos = json.decoder.scanstring(text, pos)
                else:
                    containers += 1
                    if containers > 32768:
                        return {}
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
    model = next((_text(v, 160) for v in (obj.get('model'), obj.get('model_name'), fields.get('source'))
                  if re.search(r'(?i)(?:nai|novelai|stable diffusion).*\d', _text(v, 160))), '')
    return _result('novelai', positive, negative, settings, _basename(model))


def _basename(value):
    return _text(value, 512).replace('\\', '/').rsplit('/', 1)[-1]


_PATH = re.compile('^(?:[a-z]:|/|~/|[a-z][a-z0-9+.-]*://|file:|data:)|(?:^|/)[.][.](?:$|/)', re.I)


def _path(value):
    return _PATH.search(value.strip().replace(chr(92), '/'))


def _resource(name):
    return (isinstance(name, str) and 0 < len(name) <= 512 and name.strip() == name and name.isprintable()
            and not _path(name) and not re.search('[:<>"|?*]', name)
            and all(x not in ('', '.', '..') for x in name.replace(chr(92), '/').split('/')))


def _resource_key(value):
    # 私有重抽证据只保留合法的相对资源键，常规图库仍使用文件名。
    return value if _resource(value) else _basename(value)


def _a1111(text, *, details=False):
    text = _text(text, _MAX_TAG).replace('\r\n', '\n').replace('\r', '\n')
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
    model = (_resource_key if details else _basename)(values.get('model'))
    result = _result('a1111', parts[0].strip(), parts[1].strip() if len(parts) == 2 else '',
                     settings, model)
    if details:
        _a1111_details(values, result)
        if len(parts) == 2 and _explicit_blank(parts[1]):
            result['empty_negative'] = True
    return result


# API 图与 UI 图共用遍历。UI 只映射已知控件位置，不从任意文本/备注猜提示词。
_WIDGETS = {
    'ksampler': 'seed steps cfg sampler_name scheduler denoise',
    'ksampleradvanced': 'add_noise noise_seed steps cfg sampler_name scheduler start_at_step end_at_step return_with_leftover_noise',
    'cliptextencode': 'text', 'cliptextencodesdxl': 'w h x y tw th text_g text_l',
    'cliptextencodeflux': 'clip_l t5xxl', 'cliptextencodesd3': 'clip_l clip_g t5xxl',
    'cliptextencodehunyuandit': 'bert mt5xl', 'joinstringmulti': 'inputcount delimiter return_list',
    'stringconcatenate': 'string_a string_b delimiter', 'primitiveint': 'value', 'primitivefloat': 'value',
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
                        if name and edge:
                            values[name] = links.get(edge)
            inputs = values
        if not isinstance(inputs, dict) or len(inputs) > 256:
            return {}
        total += len(inputs)
        if total > _MAX_LINKS:
            return {}
        nodes[nid] = kind, inputs
    return nodes


def _selected(nodes, value, depth=0):
    """Follow only deterministic switch choices. Never guess among multiple connected inputs."""
    if depth > 20:
        return None
    kind, inputs = nodes.get(_link(value), ('', {}))
    if kind == 'easy anythingindexswitch':
        index = _selected(nodes, inputs.get('index'), depth + 1)
        if type(index) is int and 0 <= index < 256:
            return _selected(nodes, inputs.get('value' + str(index)), depth + 1)
        return None
    if kind == 'any switch (rgthree)':
        connected = [v for k, v in inputs.items() if k.startswith('any_') and v is not None]
        return _selected(nodes, connected[0], depth + 1) if len(connected) == 1 else None
    if kind in ('impactint', 'primitiveint', 'primitiveboolean', 'primitivefloat', 'primitivenode'):
        return inputs.get('value') if value[1] == 0 else None
    return value


def _sampler(nodes):
    # 从实际保存节点逆向找最近采样段；缺保存节点时使用图中首个采样器。
    candidates, pending = [], deque()
    for nid, (kind, _) in nodes.items():
        if ('ksampler' in kind and 'select' not in kind) or 'samplercustom' in kind:
            candidates.append(nid)
        if kind == 'savelatent':  # 保存的是中间 latent，不是图库媒体的输出端。
            continue
        if kind.startswith('save') or 'videocombine' in kind or kind == 'bridgestudiosaveimage':
            pending.append(nid)
    fallback = nodes[candidates[0]][1] if candidates else {}
    known, seen = set(candidates), set()
    while pending:
        nid = pending.popleft()
        if nid in known:
            return nodes[nid][1]
        if nid not in seen and nid in nodes:
            seen.add(nid)
            kind, inputs = nodes[nid]
            if kind in ('easy anythingindexswitch', 'any switch (rgthree)'):
                # An unresolved route must not fall back to an arbitrary sampler on another branch.
                fallback = {}
                selected = _link(_selected(nodes, [nid, 0]))
                if selected:
                    pending.append(selected)
                continue
            if kind == 'easy blocker' and _selected(nodes, inputs.get('continue')) is False:
                fallback = {}
                continue
            pending.extend(_link(v) for v in inputs.values() if _link(v))
    return fallback


def _explicit_blank(value):
    # A filtered, missing or unresolved value is not an instruction to clear a prompt.
    return isinstance(value, str) and len(value) <= MAX_PROMPT_CHARS and not value.strip()


def _conditioning(nodes, ref, role):
    # 先占位断环，再按边复用结果。实际拼接保留重复段、段间空白和分隔符。
    memo, remaining = {}, _MAX_TAG

    def visit(value, depth):
        nonlocal remaining
        if depth > 32:
            return None
        nid = _link(value)
        source = nodes.get(nid)
        if source and source[0] in ('easy anythingindexswitch', 'any switch (rgthree)'):
            return visit(_selected(nodes, value), depth + 1)
        # 先按来源输出槽选路，再按节点去重；同一节点的两个输出可以交叉接线。
        if source and source[0] in ('controlnetapplyadvanced', 'inpaintmodelconditioning'):
            if value[1] not in (0, 1):
                return None
            port = ('positive', 'negative')[value[1]]
            return visit(source[1].get(port), depth + 1)
        if not nid:
            return value if _explicit_blank(value) or _text(value) else None
        if nid not in nodes:
            return None
        if nid not in memo:
            memo[nid] = None
            result = resolve(*nodes[nid], depth)
            remaining -= len(result or '')
            if remaining < 0:
                raise PromptTooLong('提示词拼接超过累计展开预算。')
            memo[nid] = result
        return memo[nid]

    def resolve(kind, inputs, depth):
        active = inputs.get('active')
        if 'conditioningzeroout' in kind or active is False or (
                isinstance(active, str) and active.strip().lower() in ('false', '0', 'no')):
            return None
        native = kind == 'stringconcatenate'
        join = native or ('join' in kind and 'string' in kind)
        if join or 'promptcomposer' in kind:
            if native:
                keys = ['string_a', 'string_b']
            else:
                indexed = [(int(m[1]), k) for k in inputs if (m := re.fullmatch(r'(?:string|text)_?([0-9]{1,4})', k))]
                keys = [k for _, k in sorted(indexed)]
            sep = visit(inputs.get('delimiter', '' if native else ' '), depth + 1)
            if sep is None:
                return None
        else:
            for key in ('layout_json', 'prompt_json', 'json_prompt', 'bbox_prompt', 'bbox_json', 'layout',
                        'moss_prompt', role, 'text', 'prompt', 'value', 'string'):
                raw = inputs.get(key)
                if isinstance(raw, dict):
                    raw = json.dumps(raw, ensure_ascii=False)
                if isinstance(raw, str) and raw.lstrip().startswith(('{', '[')):
                    return raw if _text(raw) else None
            keys = [role, 'text', 'prompt', 'caption', 'value', 'string', 'text_g', 'text_l', 'clip_l',
                    'clip_g', 't5xxl', 'bert', 'mt5xl', 'conditioning', 'conditioning_1', 'conditioning_2']
            sep = ' '
        parts, count, blank = [], 0, False
        for key in keys:
            if not join and key not in inputs:
                continue
            part = visit(inputs.get(key), depth + 1)
            if part is None:
                if join:
                    return None
                continue
            if not join and kind not in ('primitivestring', 'primitivestringmultiline', 'cr text'):
                if _explicit_blank(part):
                    blank = True
                    continue
                if part in parts:
                    continue
            count += len(part) + (len(sep) if parts else 0)
            if count > MAX_PROMPT_CHARS:
                raise PromptTooLong()
            parts.append(part)
        return sep.join(parts) if parts or blank else None

    text = visit(ref, 0)
    return text.strip() if text is not None else None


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


def _stack(inputs, name_of=_basename):
    for name, mw, cw, origin in _stack_entries(inputs):
        weight = _number(mw)
        clip = weight if cw is None else _number(cw)
        name = name_of(name)
        if name and weight is not None and clip is not None:
            yield dict(name=name, model_weight=weight, clip_weight=clip, origin=origin)


def _loader_slots(kind, inputs):
    # Keep the strict enabled checks for structured Manager, rgthree and ZML slots.
    if any(key in inputs for key in ('lora_loader_data', 'loras', 'lora_data', 'lora_list')) or any(
            isinstance(v, dict) and re.fullmatch(r'lora_?\d+', k, re.I) for k, v in inputs.items()):
        yield from _stack(inputs)
        return
    if 'lora_stack' in inputs and not _link(inputs['lora_stack']):
        yield from _stack(inputs)
        return
    # Reuse the inspector's flat/indexed slots, Easy-Use switches, WeiLin and CR stacks.
    if any(re.match(r'loras\.|lora_(?:str|name_?\d|\d)', key) for key in inputs):
        slots = {k: v for k, v in inputs.items() if k not in ('text', 'lora_syntax', 'lora_name', 'lora_名称')}
        for row in inspector()['_loras_of_node']({'inputs': slots}):
            name = _basename(row['name'])
            if name:
                yield dict(name=name, model_weight=_number(row['model_weight']),
                           clip_weight=_number(row['clip_weight']), origin=row['origin'])
    elif 'lora' in kind:
        text = inputs.get('lora_syntax') or inputs.get('text')
        if isinstance(text, str):
            yield from split_gallery_loras({'positive': text}).get('loras', [])


def _model(nodes, ref, name_of=_basename, *, gallery=False):
    model, loras, seen = '', [], set()
    nid = _link(_selected(nodes, ref))
    while nid in nodes and nid not in seen and len(seen) < 64:
        seen.add(nid)
        kind, inputs = nodes[nid]
        if 'loader' in kind:
            model = name_of(_selected(nodes, inputs.get('ckpt_name') or inputs.get('unet_name')
                                        or inputs.get('model_name') or inputs.get('diffusion_model'))) or model
            name = name_of(inputs.get('lora_name') or inputs.get('lora_名称'))
            if name and 'lora' in kind and len(loras) < 32 and (not gallery or inputs.get('enabled') is not False):
                item = {'name': name}
                for key, src in (('model_weight', 'strength_model'), ('clip_weight', 'strength_clip')):
                    raw_w = inputs.get(src)
                    if raw_w is None and (src == 'strength_model' or 'lora_名称' in inputs):
                        raw_w = inputs.get('模型_强度')
                    weight = _number(_selected(nodes, raw_w))
                    if weight is not None:
                        item[key] = weight
                loras.append(item)
        nid = _link(_selected(nodes, inputs.get('model') or inputs.get('模型')))
        if not gallery:
            # Only original structured evidence is eligible for exact rerolls.
            loras.extend(reversed(list(islice(_stack(inputs, name_of), 32 - len(loras)))))
            continue
        loras.extend(reversed(list(islice(_loader_slots(kind, inputs), 32 - len(loras)))))
        stack = _link(_selected(nodes, inputs.get('lora_stack') or inputs.get('optional_lora_stack')))
        while stack in nodes and stack not in seen and len(seen) < 64 and len(loras) < 32:
            seen.add(stack)
            source, ports = nodes[stack]
            loras.extend(reversed(list(islice(_loader_slots(source, ports), 32 - len(loras)))))
            stack = _link(_selected(nodes, ports.get('lora_stack') or ports.get('optional_lora_stack')))
    return model, loras[::-1]


def _model_chain(nodes, sampler):
    # Walk the selected output's latent/image path, ignoring unrelated loaders and preview branches.
    models, seen = [], set()
    for _ in range(64):
        guider = nodes.get(_link(sampler.get('guider')), ('', {}))[1]
        if 'latent_image' in sampler or 'guider' in sampler:
            model, _ = _model(nodes, sampler.get('model', guider.get('model')))
            if model and model not in models:
                models.append(model)
        ref = next((sampler[k] for k in ('latent_image', 'samples', 'pixels', 'images', 'image', 'in')
                    if _link(sampler.get(k))), None)
        key = _link(_selected(nodes, ref))
        if not key or key not in nodes or key in seen:
            break
        seen.add(key)
        sampler = nodes[key][1]
    return models[::-1]


def _topology(nodes):
    """Match wiring, not filenames or prompt contents. Collapse only Studio-inserted LoRA chains."""
    if not nodes or len(nodes) > 512:
        return None
    inserted = {nid for nid, (kind, _) in nodes.items() if kind in ('loraloader', 'loraloadermodelonly')
                and re.fullmatch('bs_lora_[0-9]+_[0-9]+_*', nid)}
    if len(nodes) - len(inserted) > 64:
        return None
    result = []
    for nid, (kind, inputs) in nodes.items():
        if nid in inserted:
            continue
        links = []
        for port, value in inputs.items():
            parent = _link(value)
            if not parent:
                continue
            seen = set()
            while parent in inserted:
                if parent in seen or value[1] not in (0, 1):
                    return None
                seen.add(parent)
                value = nodes[parent][1].get(('model', 'clip')[value[1]])
                parent = _link(value)
            if parent not in nodes or not isinstance(port, str):
                return None
            links.append((port, parent, value[1]))
        result.append((nid, kind, tuple(sorted(links))))
    return tuple(sorted(result))


@lru_cache(maxsize=1)
def _builtin_templates():
    # Only shipped templates. No custom libraries, filenames from metadata, or running backends.
    root = Path(__file__).resolve().parents[2] / 'workflows' / '_builtin'
    templates = {}
    for wid in ('moss', 'anima', 'krea2', 'mimi_moss_k2', 'mimi_moss_k2_native'):
        try:
            title = _text(json.loads((root / (wid + '.json')).read_text(encoding='utf-8')).get('name'), 160)
            for file in root.glob(wid + '.*api.json'):
                shape = _topology(_nodes(json.loads(file.read_text(encoding='utf-8'))))
                if shape and title:
                    templates[shape] = title if shape not in templates else ''
        except (OSError, ValueError, AttributeError, RecursionError):
            continue
    return templates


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
    model, loras = _model(nodes, sampler.get('model', guider.get('model')),
                          _resource_key if details else _basename, gallery=not details)
    if pos or neg or settings or loras:
        result = _result('comfyui', pos, neg, settings, model, loras)
        if not details:
            chain = _model_chain(nodes, sampler)
            if len(chain) > 1:
                result['model_chain'] = chain
            match = _builtin_templates().get(_topology(nodes))
            if match:
                result['workflow_match'] = match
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
        while len(fields) > 1 and len(weights) < 2 and re.fullmatch(r"[-+]?(?:\d+(?:\.\d+)?|\.\d+)", fields[-1].strip()):
            weights.insert(0, fields.pop())
        name = ":".join(fields).strip()
        if not name:
            continue
        model_weight = _number(weights[0]) if weights else 1.0
        clip_weight = _number(weights[1]) if len(weights) > 1 else model_weight
        out.append({"name": name, "model_weight": model_weight, "clip_weight": clip_weight,
                    "origin": "swarmui"})
    return out


def workflow_identity(graph):
    """A saved UI workflow can retain its ID across edits. Also require the same node inventory."""
    uid = _text(graph.get('id'), 36).lower()
    nodes = graph.get('nodes')
    if (not re.fullmatch(r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}', uid)
            or not uid.strip('0-') or not isinstance(nodes, list) or not 0 < len(nodes) <= _MAX_NODES):
        return ''
    kinds = {}
    for node in nodes:
        if not isinstance(node, dict):
            return ''
        key = _text(_id(node.get('id')), 128)
        kind = _text(node.get('type'), 128)
        if not key or not kind or key in kinds:
            return ''
        kinds[key] = kind
    return hashlib.sha256(json.dumps([uid, kinds], sort_keys=True).encode()).hexdigest()


def _workflow_name(workflow):
    # ComfyUI 常把执行图放在 prompt，界面图和标题另存为 workflow。
    # 不把图内节点标题、自由文本或本机路径当成工作流名。
    if not isinstance(workflow.get('nodes'), list):
        return ''
    extra = workflow.get('extra')
    for container in (workflow, extra if isinstance(extra, dict) else {}):
        for key in ('workflow_name', 'workflowName', 'name', 'title'):
            name = _basename(container.get(key))
            if name and name.isprintable() and len(name) <= 160:
                return name
    return ''


def _parse(fields, png, *, details=False):
    if png and any(_text(fields.get(k), 128).casefold() == 'novelai' for k in ('software', 'source')):
        return _novelai(fields)
    # VideoHelperSuite 的 comment 常为 {prompt, workflow}；原生视频也可各自单独存标签。
    workflow = _object(fields.get('workflow'))
    for field in ('prompt', 'workflow', 'comment', 'description', 'parameters'):
        obj = workflow if field == 'workflow' else _object(fields.get(field))
        if not obj:
            continue
        p = obj.get("sui_image_params")
        if isinstance(p, dict):
            settings = _settings({**p, "cfg": p.get("cfgscale", p.get("cfg")), "sampler_name": p.get("sampler")})
            negative = p.get('negativeprompt', p.get('negative_prompt'))
            model = (_resource_key if details else _basename)(p.get('model'))
            result = _result('swarmui', p.get('prompt'), negative, settings, model, _swarmui_loras(p.get('loras'))[:32])
            if details and _explicit_blank(negative):
                result['empty_negative'] = True
            return result
        nested = _object(obj.get('workflow'))
        for graph in (obj, _object(obj.get('prompt')), nested):
            if graph:
                result = _comfy(graph, details=details)
                if result:
                    title = _workflow_name(workflow) or _workflow_name(nested) or _workflow_name(graph)
                    if title:
                        result.pop('workflow_match', None)
                        result['workflow_name'] = title
                    elif not details and not result.get('workflow_match'):
                        identity = workflow_identity(workflow) or workflow_identity(nested) or workflow_identity(graph)
                        if identity:
                            result['workflow_identity'] = identity
                    return result
    for key in ('parameters', 'comment', 'description'):
        result = _a1111(fields.get(key), details=details)
        if result:
            return result
    return None


def inspect_media(path: Path, *, verify=None) -> dict:
    """只检查调用方已校验的本地媒体；正文超限返回警告，空或不支持时返回四个空字段。

    source 为 comfyui / novelai / a1111。settings 只含可回填键，seed 始终为十进制字符串。
    视频只读标准 MP4/MOV 文本项与 Matroska 标签，不猜测媒体帧中偶然出现的 JSON。
    """
    fields, size, duplicate = read_container_tags(path, verify)
    try:
        png = Path(path).suffix.lower() == '.png'
        if png and 'bridge_style' in fields:
            recipe = style_record.from_png(fields['bridge_style'])
            if duplicate or recipe is None:
                return _result()
            result = _result('comfyui')
            result['bridge_style'] = recipe
            stacks = {side: recipe.get(side + '_all', recipe[side]) for side in ('moss', 'k2')}
            result['loras'] = [dict(row, stage=group['stage']) for group in style_record.groups(stacks)
                               for row in group['loras']]
        else:
            result = _parse(fields, png)
        if result and size and not {'width', 'height'} & result['settings'].keys():
            result['settings'].update(zip(('width', 'height'), size))
        return split_gallery_loras(result) if result else _result()
    except PromptTooLong as exc:
        return dict(_result(), warning=str(exc))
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
        choices = {_resource_key(inputs.get(port)) for _, inputs in nodes.values() if _basename(inputs.get(port))}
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
                items.extend(_stack(inputs, _resource_key))
            elif 'loras' in inputs:
                raw = inputs['loras']
                if isinstance(raw, dict):
                    raw = raw.get('__value__', raw.get('loras'))
                _check(isinstance(raw, list) and len(raw) <= 32)
                for item in raw:
                    _check(isinstance(item, dict))
                    if item.get('active', True) is False:
                        continue
                    name = _resource_key(item.get('name'))
                    model = _number(item.get('strength', 1.0))
                    clip = _number(item.get('clipStrength', model))
                    _check(name and model is not None and clip is not None)
                    items.append(dict(name=name, model_weight=model, clip_weight=clip))
            elif 'lora_name' in inputs:
                name = _resource_key(inputs['lora_name'])
                model = _number(_selected(nodes, inputs.get('strength_model')))
                clip = 0.0 if kind == 'loraloadermodelonly' else _number(_selected(nodes, inputs.get('strength_clip')))
                _check(name and model is not None and clip is not None)
                items.append(dict(name=name, model_weight=model, clip_weight=clip))
            groups.append(items)
        ref = inputs.get('model')
    if groups:
        parsed['loras'] = [x for group in reversed(groups) for x in group]
        _check(len(parsed['loras']) <= 32)


def inspect_evidence(path: Path, *, verify) -> dict:
    """Private evidence only: never cache, return over HTTP, or execute the media graph."""
    fields, size, duplicate = read_container_tags(path, verify)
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
    except PromptTooLong as exc:
        blocked = str(exc)
    except (ValueError, TypeError, OverflowError, RecursionError, KeyError):
        blocked = '原图参数损坏、重复或存在歧义，请检查原图。'
        graph = None
    return dict(parsed=parsed, graph=graph, blocked=blocked, warnings=warnings,
                from_pixels=from_pixels, ambiguous=ambiguous, external=external)


__all__ = ['inspect_media', 'inspect_evidence']
