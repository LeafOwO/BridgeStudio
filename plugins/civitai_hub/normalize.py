"""Whitelist projections. Image detail comes from the selected /images row, never a supplied URL."""
from __future__ import annotations

import math
import re

_SITES = ('civitai.com', 'civitai.red')
_UNSAFE = re.compile(r'(?i)[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\ud800-\udfff]|://|\b(?:file:|data:|bearer\s|[a-z]:[\\/])|\\\\')
_LORA = re.compile(r'<lora:([^<>:\r\n]{1,256}):([^<>:\s]{1,32})(?::([^<>:\s]{1,32}))?>', re.I)


def text(value, limit=256):
    if not isinstance(value, str) or len(value) > limit or _UNSAFE.search(value):
        return ''
    return value.strip()


def identifier(value):
    if isinstance(value, str) and re.fullmatch('[0-9]{1,16}', value):
        value = int(value)
    return value if type(value) is int and 0 < value < 2**53 else None


def cursor(value):
    if type(value) is int and 0 <= value < 2**64:
        return str(value)
    if isinstance(value, str) and re.fullmatch('[a-zA-Z0-9._~=:-]{1,256}', value):
        return value
    return None


def _number(value):
    if type(value) not in (int, float) and not (isinstance(value, str) and len(value) <= 32):
        return None
    try:
        n = float(value)
        return n if math.isfinite(n) else None
    except (ValueError, OverflowError):
        return None


def _rows(value):
    return value[:128] if isinstance(value, list) else []


def _groups(positive, meta):
    rows = []
    def add(name, model, clip):
        name = text(name)
        model = _number(model)
        clip = model if clip is None else _number(clip)
        if name and model is not None and clip is not None and len(rows) < 128:
            rows.append({'name': name, 'model_weight': model, 'clip_weight': clip, 'active': True})

    # An explicit tag has precedence over the same resource's often single-strength summary.
    for match in _LORA.finditer(positive):
        add(*match.groups())
    explicit = {row['name'].casefold() for row in rows}
    for res in _rows(meta.get('resources')):
        if not isinstance(res, dict) or text(res.get('type')).lower() not in ('lora', 'locon', 'dora'):
            continue
        name = text(res.get('name'))
        if name.casefold() not in explicit:
            add(name, res.get('model_weight', res.get('strength', res.get('weight', 1))),
                res.get('clip_weight', res.get('clipStrength', res.get('strength_clip'))))
    return [{'loras': rows}] if rows else []


def prompt(meta):
    meta = meta if isinstance(meta, dict) else {}
    positive = text(meta.get('prompt'), 16384)
    sampler = {}
    seed = meta.get('seed_text', meta.get('seed'))
    if isinstance(seed, str) and re.fullmatch('-?[0-9]{1,20}', seed):
        seed = int(seed)
    if type(seed) is int and -(1 << 63) <= seed < 1 << 64:
        sampler['seed_text'] = str(seed)
    if steps := identifier(meta.get('steps')):
        sampler['steps'] = steps
    for field, value in [('cfg', meta.get('cfgScale', meta.get('cfg'))), ('denoise', meta.get('denoise'))]:
        if (v := _number(value)) is not None:
            sampler[field] = v
    for field in ('sampler', 'scheduler'):
        if value := text(meta.get(field)):
            sampler[field] = value
    return {'positive': positive, 'negative': text(meta.get('negativePrompt', meta.get('negative')), 16384),
            'model': text(meta.get('Model', meta.get('model'))), 'sampler': sampler,
            'groups': _groups(positive, meta)}


def image(row, site='civitai.com'):
    if site not in _SITES or not isinstance(row, dict) or not (iid := identifier(row.get('id'))):
        return None
    fields = prompt(row.get('meta'))
    size = [identifier(row.get(k)) for k in ('width', 'height')]
    fields['size'] = size if all(n and n <= 65535 for n in size) else []
    versions = row.get('modelVersionIds')
    single = identifier(versions[0]) if isinstance(versions, list) and len(versions) == 1 else None
    source = {'site': site, 'image_id': iid, 'model_id': identifier(row.get('modelId')),
              'version_id': identifier(row.get('modelVersionId')) or single, 'post_id': identifier(row.get('postId'))}
    return {'id': iid, 'source': source, 'username': text(row.get('username'), 128), 'fields': fields,
            'created_at': text(row.get('createdAt'), 64), 'base_model': text(row.get('baseModel'), 128),
            'has_prompt': bool(fields['positive'])}


def model(row, site='civitai.com'):
    if site not in _SITES or not isinstance(row, dict) or not (mid := identifier(row.get('id'))):
        return None
    versions = []
    for version in _rows(row.get('modelVersions')):
        if isinstance(version, dict) and (vid := identifier(version.get('id'))):
            versions.append({'version_id': vid, 'name': text(version.get('name')),
                             'base_model': text(version.get('baseModel')),
                             'words': [s for word in _rows(version.get('trainedWords')) if (s := text(word))]})
    return {'id': mid, 'source': {'site': site, 'model_id': mid}, 'name': text(row.get('name')),
            'type': text(row.get('type'), 64), 'versions': versions}
