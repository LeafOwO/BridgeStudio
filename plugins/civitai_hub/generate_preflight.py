"""Read-only checks on a graph prepared by the host; never submit here."""
from __future__ import annotations

import re
from agentbridge.output import CliError
from agentbridge.services.workflow import validate_graph


_MODEL = re.compile(r'(?:ckpt_name|checkpoint_name|unet_name|model_name|diffusion_model|vae_name|clip_name\d*|clip_vision|control_net_name|lora_name|upscale_model_name)')


def _require(condition, message):
    if not condition:
        raise CliError('workflow_validation_failed', message)


def _options(info, cls, key):
    inputs = info.get(cls, {}).get('input') or {}
    raw = (inputs.get('required') or {}).get(key) or (inputs.get('optional') or {}).get(key)
    if raw and isinstance(raw[0], list):
        return raw[0]
    if raw and raw[0] == 'COMBO' and len(raw) > 1:
        return raw[1].get('options', [])
    return []


def _match(name, choices):
    _require(isinstance(name, str) and name and isinstance(choices, list), '模型清单不可核验')
    def key(text):
        return text.replace('\\', '/').casefold()
    wanted = key(name)
    matches = [c for c in choices if isinstance(c, str) and key(c) == wanted]
    _require(len(matches) == 1, '上游缺少模型或名称有歧义，请核对完整模型名')


def check_models(graph, client, registry):
    if not client.alive():
        raise CliError('comfy_down', 'ComfyUI 离线，未提交')
    classes = {n['class_type'] for n in graph.values()}
    if any('loras' in n.get('inputs', {}) for n in graph.values()):
        classes.add('LoraLoader')
    info = client.object_info_for(sorted(classes), refresh=True)
    report = validate_graph(graph, info)
    _require(report['valid'] and not any(w.get('code') == 'unexpected_input' for w in report['warnings']),
             '节点、字段或模型预检未通过')
    for node in graph.values():
        for key, value in node.get('inputs', {}).items():
            if key == 'loras':
                for item in registry.parse_lora_specs(value):
                    if item.get('active', True):
                        _match(item['name'], _options(info, 'LoraLoader', 'lora_name'))
            elif _MODEL.fullmatch(key):
                _match(value, _options(info, node['class_type'], key))


def check_applied(spec, graph, params, mapping, registry):
    fields = {f['key']: f for f in spec['fields']}
    for key, value in params.items():
        f = fields[key]
        inputs = graph.get(str(f.get('node')), {}).get('inputs', {})
        if key != mapping.loras:
            _require(inputs.get(f['input']) == value, '工作流未按预览应用参数')
        elif f.get('input') == 'loras' and spec.get('lora_backend') != 'chain':
            # Registry emits string strengths plus widget-only flags (locked, selected, ...).
            # Compare ordered semantic values; zero is a valid independent CLIP weight.
            actual = registry.parse_lora_specs(inputs.get('loras')) if 'loras' in inputs else None
            _require(actual is not None and len(actual) == len(value) and all(
                entry['name'] == wanted['name'] and entry.get('active', True) == wanted['active'] and
                float(entry['strength']) == wanted['strength'] and
                float(entry['clipStrength']) == wanted['clipStrength']
                for entry, wanted in zip(actual, value)), 'LoRA 或双权重未正确映射')
        else:
            active = [row for row in value if row['active']]
            nodes = [n for n in graph.values() if 'lora_name' in n.get('inputs', {})]
            _require(len(nodes) == len(active), '原生 LoRA 栈未唯一映射')
            for i, row in enumerate(active, 1):
                target = graph.get(f'ab_lora_1_{i}', {}).get('inputs', {})
                _require(target.get('lora_name') == row['name'] and
                         target.get('strength_model') == row['strength'] and
                         target.get('strength_clip') == row['clipStrength'], '原生 LoRA 双权重未正确映射')
