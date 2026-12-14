"""Map intake styles onto local content IDs, without modifying either source."""
from __future__ import annotations

import hashlib
import json
import math
import re

from agentbridge import plugins
from agentbridge.output import CliError


def _source(**payload):
    try:
        return plugins.call_capability('asset.source', payload, plugin='intake')['result']
    except CliError as error:
        if error.code == 'capability_not_found':
            raise CliError('unavailable', '请启用图片入库插件后再查看画风。') from None
        raise


def _style(asset_id):
    if type(asset_id) is not int or asset_id < 1:
        raise CliError('bad_param', '画风 ID 无效。')
    style = _source(id=asset_id).get('style')
    if not isinstance(style, dict):
        raise CliError('missing', '该资源已不再是可用画风。')
    return style


def choices(offset, limit):
    ids = _source(kind='style')['ids'][::-1]
    items = []
    for key in ids[offset:offset + limit]:
        try:
            style = _style(key)
        except CliError as error:
            if error.code in ('not_found', 'missing'):
                continue
            raise
        title = style.get('slug') or style.get('model') or '画风'
        items.append({'id': key, 'title': f'#{key} · {str(title)[:100]}'})
    return {'items': items, 'total': len(ids)}


def _weight(number):
    if type(number) not in (int, float) or not -100 <= number <= 100 or not math.isfinite(number):
        raise CliError('bad_param', '请检查 Model 与 CLIP 权重。')
    return float(number)


def _target(catalog, sha):
    if not isinstance(sha, str) or not re.fullmatch('[0-9a-f]{64}', sha):
        raise CliError('bad_param', '请选择完整的本地模型。')
    row = catalog.current(sha)
    if not row or row.get('missing') or not row.get('rel'):
        raise CliError('missing', '本地 LoRA 已失联，请重新扫描。')
    return row


def _binding(asset_id, style, name):
    # Include the effective source projection: switching libraries can reuse integer IDs.
    key = json.dumps([asset_id, style.get('slug'), style.get('groups'), name], sort_keys=True, ensure_ascii=False)
    return 'style_' + hashlib.sha256(key.encode()).hexdigest()


def bind(catalog, store, asset_id, name, sha):
    style = _style(asset_id)
    if not isinstance(name, str) or not name or not any(
            entry.get('name') == name for group in style.get('groups') or [] for entry in group.get('loras') or []):
        raise CliError('stale', '画风名称已变化，请重新载入。')
    if sha:
        _target(catalog, sha)
    store.set(_binding(asset_id, style, name), sha or None)
    return {'bound': bool(sha)}


def detail(catalog, store, asset_id):
    style = _style(asset_id)
    bindings = store.all()
    groups = []
    for group in style.get('groups') or []:
        rows = []
        for entry in group.get('loras') or []:
            name = entry.get('name') or ''
            strength = entry.get('model_weight', entry.get('weight', 1.0))
            clip = entry.get('clip_weight')
            row = dict(name=name, model_weight=_weight(strength), clip_weight=_weight(strength if clip is None else clip),
                       active=entry.get('active') is not False, error='', id='', rel='')
            bound = bindings.get(_binding(asset_id, style, name))
            try:
                if not name:
                    raise CliError('missing', '空条目')
                item = _target(catalog, bound or catalog.resolve(name)['id'])
                if not item or item.get('missing'):
                    raise CliError('missing', '缺少文件')
                row.update(id=item['id'], rel=item['rel'], bound=bool(bound))
            except CliError as error:
                if error.code not in ('missing', 'not_found', 'ambiguous'):
                    raise
                row['error'] = 'ambiguous' if error.code == 'ambiguous' else 'missing'
            rows.append(row)
        groups.append({'stage': str(group.get('stage') or '默认')[:80], 'items': rows})
    return {'asset_id': asset_id, 'groups': groups}


def resolve(catalog, items):
    if not isinstance(items, list) or not 1 <= len(items) <= 128:
        raise CliError('bad_param', '每次发送 1–128 项 LoRA。')
    stack = []
    for item in items:
        if not isinstance(item, dict) or set(item) - {'id', 'strength', 'clipStrength', 'active'}:
            raise CliError('bad_param', '组合中有不支持的字段。')
        row = _target(catalog, item.get('id'))
        active = item.get('active', True)
        if type(active) is not bool:
            raise CliError('bad_param', '请确认每项的启用状态。')
        strength = _weight(item.get('strength', 1.0))
        stack.append(dict(name=row['rel'], strength=strength,
                          clipStrength=_weight(item.get('clipStrength', strength)), active=active))
    return {'items': stack, 'submitted': False}
