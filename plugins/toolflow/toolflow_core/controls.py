"""布局只引用现成键，节点绑定由本地代码产生。"""
import json
import secrets

from agentbridge import registry
from agentbridge.output import CliError
from agentbridge.services import lora
from agentbridge.services.workflow import _input_spec
from agentbridge.services.workflow_fields import SAMPLERS, _ordered_nodes, prompt_sources, workflow_inputs

MANAGER = 'Lora Loader (LoraManager)'


def require(test, message):
    if not test:
        raise CliError('bad_param', message)


def normalize_rows(raw):
    require(isinstance(raw, list) and len(raw) <= 1000, '每个管理器最多 1000 条 LoRA')
    for row in raw:
        require(isinstance(row, dict) and isinstance(row.get('name'), str) and
                0 < len(row['name'].strip()) <= 1024, '请填写 LoRA 名称')
        for flag in ('locked', 'expanded', 'selected', 'active'):
            require(isinstance(row.get(flag, False), bool), 'LoRA 开关必须为布尔值')
    entries = registry.parse_lora_specs(raw)
    for entry, original in zip(entries, raw):
        for key in ('locked', 'expanded', 'selected'):
            entry[key] = original.get(key, False)
    return entries


def control(key, label, group, default, *, kind=None, options=None, advanced=False, when=None, **extra):
    if options:
        kind = 'select'
    if not kind:
        kind = {bool: 'bool', int: 'int', float: 'float', str: 'text'}.get(type(default))
    return dict(key=key, label=label, section=group, type=kind, default=default,
                advanced=advanced, options=options or [], when=when or {}, **extra)


def literal(info, cls, name, value, key, label, section, **extra):
    schemas = info.get(cls, {}).get('input', {})
    raw = schemas.get('required', {}).get(name) or schemas.get('optional', {}).get(name)
    typ, options, opts = _input_spec(raw)
    kind = {'FLOAT': 'float', 'INT': 'int', 'BOOLEAN': 'bool'}.get(typ)
    if name in ('seed', 'noise_seed') and isinstance(value, int):
        kind = 'seed'
    elif opts.get('multiline') or name in ('text', 'prompt'):
        kind = 'textarea'
    limits = {k: opts[k] for k in ('min', 'max') if isinstance(opts.get(k), (float, int))}
    return control(key, label, section, value, kind=kind, options=options,
                   input=name, cls=cls, **extra, **limits)


def values_for(fields, edits):
    require(isinstance(edits, dict), '参数应为对象')
    index = {f['key']: f for f in fields}
    require(not set(edits) - index.keys(), '包含未知参数，请重新加载工作流')
    result = {k: f.get('default') for k, f in index.items()}
    registry.validate_workflow_value(edits)
    for key, value in edits.items():
        f = index[key]
        if f['type'] == 'loras':
            result[key] = normalize_rows(value)
            continue
        require(type(value) in (bool, str, int, float), '参数需要标量')
        if f['type'] == 'slot':
            require(isinstance(value, str), '画风编号需要字符串')
        if f['type'] == 'bool':
            require(type(value) is bool, '开关需要布尔值')
        if f['type'] in ('text', 'textarea', 'image', 'string'):
            require(isinstance(value, str), '文本参数需要字符串')
        if f.get('options'):
            require(any(type(value) == type(v) and value == v for v in f['options']), f"{f['label']} 不在可选范围内")
        result[key] = registry.coerce(f, value)
    return result


def variant_params(fields, values, edits, variant):
    params = {}
    for field in fields:
        if not registry.field_active(field, variant):
            continue
        key = field['key']
        defaults = field.get('variant_defaults') or {}
        value = values[key] if key in edits else defaults.get(variant, values[key])
        if field['type'] == 'seed' and value in (-1, '-1'):
            value = secrets.randbits(50)
        elif key not in edits and variant not in defaults:
            continue
        params[key] = value
    return params


def _image_style_fields(graph, variant, variant_key, fields, occupied):
    """Reuse the studio's native loader slots, without duplicating an existing manager or mapping."""
    native = {key for key, node in graph.items() if node['class_type'] in ('LoraLoader', 'LoraLoaderModelOnly')}
    if native:
        if any(vid == variant and nid in native for vid, nid, _ in occupied):
            return
    elif any(f['type'] == 'loras' and registry.field_active(f, variant) for f in fields) or any(
            node['class_type'] in registry.MANAGER_STACKS for node in graph.values()):
        return
    slots = lora.studio_fields(graph, variant)
    if native and (len(slots) != len(native) or not all(f['default_items'] for f in slots)):
        return
    # Keep older layout indices stable, but make the stack the only editor of its loader weights.
    for f in fields:
        if f.get('node') in native and f.get('input') in ('lora_name', 'strength_model', 'strength_clip'):
            if registry.field_active(f, variant):
                f['hidden'] = True
    for slot in slots:
        slot.update(section='画风', default=registry.parse_lora_specs(slot['default_items']))
        if variant:
            slot['when'] = {variant_key: [variant]}
        fields.append(slot)


def _control_sources(graph, images, key_for):
    """Follow the image and ControlNet ports independently. Never infer roles from loader order."""
    slots = {item['node']: item for item in images}
    if not slots:
        return

    def upstream(ref):
        if isinstance(ref, list) and len(ref) == 2 and ref[1] == 0:
            return str(ref[0])
        return None

    for node in graph.values():
        if node['class_type'] not in ('ControlNetApply', 'ControlNetApplyAdvanced'):
            continue
        ins = node['inputs']
        model = upstream(ins.get('control_net'))
        loader = graph.get(model, {}).get('inputs', {})
        hint = dict(key=key_for(model, 'control_net_name'))
        if isinstance(loader.get('control_net_name'), str):
            hint['name'] = loader['control_net_name'].replace(chr(92), '/').split('/')[-1]
        source = upstream(ins.get('image'))
        seen = set()
        while source in graph and source not in seen:
            if source in slots:
                slots[source].setdefault('controls', []).append(hint)
                break
            seen.add(source)
            step = graph[source]
            cls = step['class_type']
            if 'preprocessor' in cls.lower() or cls in ('Canny', 'DepthAnythingV2'):
                hint['preprocessor'] = cls
            elif cls not in ('ImageScale', 'ImageScaleBy', 'ImageScaleToTotalPixels', 'ImageCrop',
                              'ImagePadForOutpaint', 'ImageFlip', 'ImageRotate', 'Reroute'):
                break
            source = upstream(step['inputs'].get('image'))


def _input_tools(graph, vid, fields, extras, keys, variant_key):
    """Resolve editor controls by actual target, including old graphs with no registered fields."""
    targets = {registry.field_target(f, vid): f for f in fields if registry.field_active(f, vid)}
    images = []
    layouts = []
    extra_keys = {field['key'] for field in extras}
    ordered = _ordered_nodes(graph)
    active = dict(ordered)
    for slot in workflow_inputs(graph, [], ordered=ordered):
        if slot['type'] != 'image':
            continue
        nid = slot['node']
        f = targets.get((nid, 'image'))
        if not f:
            continue
        if f['key'] in extra_keys:
            if not registry.valid_input_ref(f.get('default')):
                f['default'] = ''
            f.update(type='image', image_role=slot['image_role'], dynamic_image=True,
                     section='图片输入', label=slot['label'], hint=slot['hint'], advanced=False)
        if f.get('dynamic_image'):
            images.append(dict(key=f['key'], label=slot['label'], role=slot['image_role'], node=nid, hint=slot['hint']))

    def key_for(nid, name):
        field = targets.get((nid, name))
        return field['key'] if field else None

    def dimension(nid, name):
        source = graph[nid]['inputs'].get(name)
        if isinstance(source, list) and len(source) == 2 and source[1] == 0:
            parent = str(source[0])
            if graph.get(parent, {}).get('class_type') in ('PrimitiveInt', 'ImpactInt'):
                return key_for(parent, 'value')
        return key_for(nid, name)

    def add_layout(nid, name, kind, **options):
        field = targets.get((nid, name))
        if not field:
            return
        field.update(type='textarea', advanced=False, section='MOSS 构图', label=f'布局 JSON · #{nid}')
        if kind != 'moss':
            options['edit_size'] = all(type(graph[nid]['inputs'].get(name)) is int and options[name]
                                       for name in ('width', 'height'))
        layouts.append(dict(kind=kind, key=field['key'], node=nid, **options))

    _control_sources(active, images, key_for)
    sources = prompt_sources(active, [])
    prompts = []
    for port, title in sources['positive'].items():
        key = key_for(*port)
        if key and key != 'quality_prefix' and port not in sources['negative']:
            prompts.append(dict(key=key, node=port[0], title=title or port[1]))
    sizes = []
    box_editors = {}
    for nid, node in graph.items():
        cls = node['class_type']
        ins = node['inputs']
        if nid in active and 'width' in ins and 'height' in ins:
            width, height = dimension(nid, 'width'), dimension(nid, 'height')
            if width and height and width != height and ('Latent' in cls or (width, height) == ('width', 'height')):
                sizes.append(dict(node=nid, width=width, height=height))
        if nid in active and cls == 'ResolutionSelector':
            ratio, mp = key_for(nid, 'aspect_ratio'), key_for(nid, 'megapixels')
            if ratio and mp:
                sizes.append(dict(node=nid, ratio=ratio, megapixels=mp, multiple=key_for(nid, 'multiple')))
        if images and cls in (*SAMPLERS, 'BasicScheduler'):
            for name, label in [('denoise', '去噪强度'), ('start_at_step', '起始步'), ('end_at_step', '结束步')]:
                f = targets.get((nid, name))
                if f and type(ins.get(name)) in (int, float):
                    f.update(advanced=False, section='重绘与采样', label=f'{label} · #{nid}')
                    if name == 'denoise' and f['key'] in extra_keys:
                        f.update(type='float', min=0, max=1, step=0.01)
        if nid not in active:
            continue
        if cls == 'MOSS_Layout_Editor':
            add_layout(nid, 'layout_state', 'moss')
        elif cls == 'MossImagePromptBuilderKJ':
            add_layout(nid, 'elements_data', 'kj', width=dimension(nid, 'width'), height=dimension(nid, 'height'),
                       prompt=key_for(nid, 'prompt'), mode=key_for(nid, 'import_mode'),
                       imported=key_for(nid, 'import_json'), linked_import=isinstance(ins.get('import_json'), list),
                       upstream=bool(ins.get('bboxes')))
        elif cls == 'MOSSImageLayoutPrompt':
            ref = ins.get('element')
            if not isinstance(ref, list) or len(ref) != 2 or ref[1] != 2:
                continue
            parent = str(ref[0])
            if graph.get(parent, {}).get('class_type') != 'CreateBoundingBoxes':
                continue
            if parent in box_editors:
                # Shared geometry has no unique consumer prompt or character numbering.
                box_editors[parent].update(prompt=None, characters=None, linked_characters=True)
                continue
            source = graph[parent]['inputs']
            raw = source.get('editor_state')
            if isinstance(raw, dict) and isinstance(raw.get('__value__'), list) and (parent, 'editor_state') not in targets:
                # Append new widget fields after the existing controls to keep saved layout indices stable.
                key = f'adapt_boxes_{len(keys)}'
                while key in keys:
                    key += '_'
                keys.add(key)
                f = control(key, '', '', json.dumps(raw['__value__'], ensure_ascii=False), kind='textarea',
                            input='editor_state', cls='CreateBoundingBoxes', node=parent, box_widget=True)
                if vid:
                    f.update(variants=[vid], when={variant_key: [vid]})
                targets[parent, 'editor_state'] = f
                fields.append(f)
                extras.append(f)
            if (parent, 'editor_state') not in targets:
                continue
            add_layout(parent, 'editor_state', 'core', width=dimension(parent, 'width'), height=dimension(parent, 'height'),
                       prompt=key_for(nid, 'prompt'), characters=key_for(nid, 'character_boxes'),
                       linked_characters=isinstance(ins.get('character_boxes'), list), upstream=bool(source.get('bboxes')))
            box_editors[parent] = layouts[-1]
    return dict(variant=vid, images=images, layouts=layouts, prompts=prompts, sizes=sizes)


def generic(spec, client):
    """已有字段优先，补齐各变体中未映射的字面输入。"""
    detail = registry.describe(spec)
    variant_key = spec.get('variant_field')
    variants = registry.variants(spec)
    graphs = {vid: registry.load_graph(spec, {variant_key: vid} if vid else {})
              for vid in (variants or [None])}
    classes = sorted({n['class_type'] for graph in graphs.values() for n in graph.values()})
    info = client.object_info_for(classes) if len(classes) <= 128 and client.alive() else {}
    fields = []
    extras = []
    occupied = set()
    for f in detail['fields']:
        if f.get('lora_draft_error') or f.get('lora_error'):
            continue
        connected = False
        for vid, graph in graphs.items():
            if not registry.field_active(f, vid):
                continue
            nid, inp = registry.field_target(f, vid)
            occupied.add((vid, nid, inp))
            node = graph.get(nid, {})
            if node:
                value = node['inputs'].get(inp)
                if isinstance(value, list) and len(value) == 2 and type(value[1]) is int:
                    require(f['key'] not in spec.get('defaults', {}), f"#{nid}.{inp} 已连线，默认参数会覆盖连线")
                    connected = True
                f['cls'] = node['class_type']
                if not f.get('options') and not f.get('choices'):
                    if (inp == 'image' and node['class_type'] in ('LoadImage', 'LoadImageMask')
                            and f['type'] in ('text', 'string', 'select', 'image') and isinstance(value, str)):
                        role = 'mask' if node['class_type'] == 'LoadImageMask' else 'image'
                        f.update(type='image', dynamic_image=True, image_role=role)
                        if not registry.valid_input_ref(f.get('default')):
                            f['default'] = ''
                    f['options'] = literal(info, node['class_type'], inp, None, '', '', '')['options']
        if connected:
            continue
        if f['key'] == variant_key:
            f['default'] = registry.variant_id(spec)
        if f.get('variants') and variant_key:
            f['when'] = {variant_key: f['variants']}
        if f['type'] == 'loras':
            f['default'] = registry.parse_lora_specs(f.get('default_items', []))
        if f.get('choices'):
            f['options'] = [item['value'] for item in f['choices']]
        if len(detail['fields']) > 10:
            common = {variant_key, 'positive', 'prompt', 'aspect_ratio', 'width', 'height', 'batch', 'megapixels'}
            f.setdefault('advanced', f['key'] not in common and f['type'] not in ('image', 'loras'))
        f.setdefault('section', '常用参数')
        f.setdefault('label', f['key'])
        fields.append(f)
    keys = set(registry.field_map(spec))
    topology = []
    for vi, (vid, graph) in enumerate(graphs.items()):
        for ni, (nid, node) in enumerate(graph.items()):
            cls = node['class_type']
            links = {}
            topology.append([vi, nid, cls, links])
            for ii, (name, val) in enumerate(node['inputs'].items()):
                if isinstance(val, list) and len(val) == 2 and type(val[1]) is int:
                    links[name] = val
                    continue
                if (vid, nid, name) in occupied or name.startswith('__'):
                    continue
                if cls in registry.MANAGER_STACKS and name == 'text' and 'loras' in node['inputs']:
                    continue
                key = f'adapt_{vi}_{ni}_{ii}'
                while key in keys:
                    key += '_'
                if cls in registry.MANAGER_STACKS and name == 'loras':
                    f = control(key, f'画风 #{nid}', '画风', registry.parse_lora_specs(val),
                                kind='loras', input=name, cls=cls, advanced=len(fields) >= 10)
                elif type(val) in (int, float, str, bool):
                    f = literal(info, cls, name, val, key, name, f'{cls} · {nid}', advanced=True)
                else:
                    continue
                keys.add(key)
                f['node'] = nid
                if vid:
                    f.update(variants=[vid], when={variant_key: [vid]})
                fields.append(f)
                extras.append(f)
    if len(fields) <= 8:
        for field in extras:
            field['advanced'] = False
    if not any(k.startswith(lora.STUDIO_PREFIX) for k in keys):
        for vid, graph in graphs.items():
            _image_style_fields(graph, vid, variant_key, fields, occupied)
    tools = [_input_tools(graph, vid, fields, extras, keys, variant_key) for vid, graph in graphs.items()]
    # The console uploads first. Legacy image fields must treat its result as an input reference too.
    registered = registry.field_map(spec)
    for f in fields:
        original = registered.get(f['key'])
        if f.get('dynamic_image') and original and not original.get('image_role'):
            extras.append(dict(original, type='image', image_role=f['image_role']))
    return dict(kind='generic', fields=fields, extras=tuple(extras), graphs=graphs, input_tools=tools,
                topology=topology, slots={}, notes=[], variant=variant_key, prompt_slot=spec.get('prompt_slot'))
