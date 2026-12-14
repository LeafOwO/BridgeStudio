"""经复核的统一索引写入。不接受路径，不写上传区、旧库或导入历史。"""
from __future__ import annotations

import base64
import math
import re

from . import api, resources
from .errors import CliError

_KEYS = {'positive', 'negative', 'groups', 'model', 'sampler', 'size', 'slug', 'tags',
         'targets', 'image_b64', 'keep_original'}
_SAMPLER = {'steps', 'cfg', 'sampler', 'sampler_name', 'scheduler', 'denoise', 'seed', 'seed_text'}
_MAX_IMAGE = 8 * 1024 * 1024
_LORA = re.compile(r'<lora:[^<>]+>', re.I)


def _require(valid, message):
    if not valid:
        raise CliError('bad_param', message)


def _text(value, limit=256):
    _require(isinstance(value, str) and len(value) <= limit and '\0' not in value
             and not re.search(r'[\ud800-\udfff]', value), f'文字无效或超过 {limit} 字符。')
    return value.strip()


def _number(value):
    _require(type(value) in (float, int) and abs(value) <= 1.7976931348623157e308
             and math.isfinite(value), '权重和采样参数必须是有限数值。')
    return value


def _groups(groups):
    _require(isinstance(groups, list) and len(groups) <= 128, 'LoRA 分组无效。')
    result = []
    count = 0
    for group in groups:
        _require(isinstance(group, dict) and group.keys() == {'loras'}
                 and isinstance(group['loras'], list), '每个分组仅接受 LoRA 列表。')
        count += len(group['loras'])
        _require(count <= 128, 'LoRA 数量不能超过 128。')
        rows = []
        for row in group['loras']:
            _require(isinstance(row, dict) and row.keys() <= {'name', 'model_weight', 'clip_weight', 'active'},
                     'LoRA 字段无效。')
            name = _text(row.get('name'))
            active = row.get('active', True)
            _require(name and isinstance(active, bool), '请填写 LoRA 名称并检查启用状态。')
            model = _number(row.get('model_weight', 1))
            clip = _number(row.get('clip_weight', model))
            rows.append(dict(name=name, model_weight=float(model), clip_weight=float(clip), active=active))
        if rows:
            result.append({'loras': rows})
    return result


def _sampler(raw):
    _require(isinstance(raw, dict) and raw.keys() <= _SAMPLER, '采样参数无效。')
    result = {}
    for key in ('sampler', 'sampler_name', 'scheduler'):
        if raw.get(key) is not None:
            value = _text(raw[key])
            if value:
                result[key] = value
    for key in ('steps', 'cfg', 'denoise'):
        if raw.get(key) is not None:
            value = _number(raw[key])
            if key == 'steps':
                _require(type(value) is int and value > 0, '采样步数必须为正整数。')
            result[key] = value
    # 浏览器 JSON 数值可能已舍入，显式十进制串是精确值的来源。
    seed = raw.get('seed_text')
    if seed in (None, ''):
        seed = raw.get('seed')
    if seed not in (None, ''):
        _require((type(seed) is int and -(1 << 63) <= seed < 1 << 64) or
                 (isinstance(seed, str) and re.fullmatch(r'-?[0-9]{1,20}', seed)), '种子必须为十进制整数。')
        seed = int(seed)
        _require(-(1 << 63) <= seed < 1 << 64, '种子超出 64 位范围。')
        result.update(seed=seed, seed_text=str(seed))
    return result


def _content(payload):
    size = payload.get('size', [])
    _require(isinstance(size, list) and (not size or len(size) == 2 and
             all(type(v) is int and 0 <= v <= 65535 for v in size) and bool(size[0]) == bool(size[1])),
             '尺寸需要有效的宽、高。')
    return dict(positive=_text(payload.get('positive', ''), 16384),
                negative=_text(payload.get('negative', ''), 16384),
                groups=_groups(payload.get('groups', [])), model=_text(payload.get('model', '')),
                sampler=_sampler(payload.get('sampler', {})), size=size if size != [0, 0] else [])


def _check_edit(current, incoming):
    """旧导入会多出 CLIP、VAE、阶段等派生字段，只核对本次可编辑的部分。"""
    try:
        groups = [{'loras': [{k: row[k] for k in ('name', 'model_weight', 'clip_weight', 'active') if k in row}
                             for row in group['loras']]} for group in current.get('groups', [])]
        previous = _content(dict(current, groups=groups))
        if (all(previous[key] == incoming[key] for key in previous)
                and ('slug' not in incoming or current.get('slug') == incoming['slug'])):
            return
    except (CliError, KeyError, TypeError):
        pass  # 不可比的旧记录同样不能当成保存成功。
    raise CliError('asset_conflict', '同一原图已有不同的提示词或画风，未保存本次编辑。请取消保留原图，另存为文字或仅带预览的资源。')


def _media(encoded, keep):
    # 只有受信任的本机检查器能够授权持久化原始字节，绝不读取调用方的元数据标志。
    from .inspect_media import inspect_media
    _require(isinstance(encoded, str) and 0 < len(encoded) <= 4 * ((_MAX_IMAGE + 2) // 3),
             '请提供不超过 8 MiB 的图片。')
    checked = inspect_media({'image_b64': encoded})
    preview = checked.get('preview_b64')
    _require(isinstance(preview, str) and 0 < len(preview) <= 512 * 1024, '未生成有效的微型预览。')
    try:
        thumb = base64.b64decode(preview, validate=True)
        original = (base64.b64decode(encoded, validate=True)
                    if keep and checked.get('has_metadata') is True else None)
    except ValueError:
        raise CliError('invalid_image', '图片编码无效。') from None
    return original, thumb, checked.get('source') if checked.get('has_metadata') else 'text'


def contribute(payload):
    """只保存最终复核字段；图片检查结果不能覆盖用户编辑。"""
    _require(isinstance(payload, dict) and payload.keys() <= _KEYS, '只接受复核字段、图片数据和目标库 ID。')
    keep = payload.get('keep_original', False)
    _require(isinstance(keep, bool), '保留原图必须是布尔值。')
    data = _content(payload)
    slug = _text(payload.get('slug', ''))
    tags = payload.get('tags', [])
    resources._validate_tags(tags)
    tags = [_text(tag, 80) for tag in tags]
    _require(all(tags), '标签不能为空。')
    targets = payload.get('targets')
    _require(isinstance(targets, list) and 0 < len(targets) <= 64, '请选择已启用的目标库。')
    targets = list(dict.fromkeys(_text(key) for key in targets))
    original = preview = None
    data['source'] = 'text'
    if 'image_b64' in payload:
        original, preview, data['source'] = _media(payload['image_b64'], keep)

    # 图片检查之后重取当前注册表，不接受旧的候选快照、默认别名或自定义目录。
    state = api.state_dir()
    settings, _ = api.load_settings(state)
    libraries = api.library_options(state=state, settings=settings)
    enabled = {lib['id']: lib['type'] for lib in libraries if lib.get('enabled') is True
               and lib['id'] and lib['type'] in ('prompt-json', 'style-md')}
    _require(all(key in enabled for key in targets), '目标库不存在或已停用，请刷新后重新选择。')
    kinds = {enabled[key] for key in targets}
    # 与 extractor/mix.py 的 _fields 保持一致。只检查可抽取内容，不改原文和幂等摘要。
    positive = _LORA.sub('', data['positive']).strip(' ,，\n').strip()
    if 'prompt-json' in kinds:
        _require(positive, '提示词库需要去除 LoRA 标签后仍有正文的正向提示词。纯 LoRA 请只选画风库。')
    if 'style-md' in kinds and not positive:
        _require(any(row['active'] for group in data['groups'] for row in group['loras']),
                 '画风库需要正向正文或至少一个已启用的 LoRA。')
    fields = dict(collections=targets, tags=tags, preview=preview,
                  prompt=data if 'prompt-json' in kinds else None,
                  style=dict(data, slug=slug) if 'style-md' in kinds else None)
    index = resources.open_index(state, settings)
    if original is not None:
        saved = index.import_image(original, check_edit=_check_edit, **fields)
    else:
        saved = index.import_text(**fields)
    item = index.get(saved['id'], include_deleted=True)
    return dict(id=saved['id'], duplicate=saved['duplicate'], preview_ready=item['preview_ready'],
                has_original=item['has_original'], legacy_status='disabled')
