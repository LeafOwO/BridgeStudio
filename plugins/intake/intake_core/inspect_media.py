"""采集箱的本地识别入口。只处理内存中的单张图片或一段文字，不读写资源库。"""
from __future__ import annotations

import base64
import io
import math
import re
import struct
import threading
import zlib

from . import metadata
from .errors import CliError

_MAX_BYTES = 8 * 1024 * 1024
_MAX_PIXELS = 16_000_000
_MAX_METADATA = 2 * 1024 * 1024
_MAX_TEXT = 16 * 1024
_MAX_LORAS = 128
_IMAGE_LOCK = threading.Lock()
_FORMATS = {'png': 'PNG', 'jpg': 'JPEG', 'webp': 'WEBP'}


def _check(condition, message='图片损坏或格式不受支持。'):
    if not condition:
        raise CliError('bad_param', message)


def _string(value, limit=_MAX_TEXT):
    _check(type(value) is str and len(value) <= limit and '\0' not in value,
           f'文字无效或超过 {limit} 字符。')
    value.encode('utf-8')  # 也拒绝 JSON 转义产生的孤立代理码位。
    return value.strip()


def _result(source, reason, *, positive='', negative='', groups=None, parsed=None, preview='', size=None):
    parsed = parsed or {}
    groups = groups or []
    matched = bool(positive or negative or groups)
    sampler = dict(parsed.get('sampler') or {})
    if sampler.get('seed') is not None:
        sampler['seed_text'] = str(sampler['seed'])
    if sampler.get('cfg') is not None:
        _check(math.isfinite(sampler['cfg']), '采样参数无效。')
    for key in ('sampler', 'scheduler'):
        if key in sampler:
            sampler[key] = _string(sampler[key], 256)
    return dict(has_metadata=bool(preview and matched), preview_b64=preview,
                positive=positive, negative=negative, groups=groups,
                model=_string((parsed.get('model') or {}).get('unet', ''), 256),
                sampler=sampler, size=parsed.get('size') or size or [],
                source=source, reason=reason, matched=matched)


def _groups(raw_groups):
    groups = []
    count = 0
    for group in raw_groups:
        rows = []
        for item in group['loras']:
            count += 1
            _check(count <= _MAX_LORAS, 'LoRA 数量过多。')
            name = _string(item['name'], 256)
            model, clip = item['model_weight'], item['clip_weight']
            _check(name and math.isfinite(model) and math.isfinite(clip), 'LoRA 名称或权重无效。')
            rows.append(dict(name=name, model_weight=model, clip_weight=clip, active=item['active']))
        if rows:
            groups.append({'loras': rows})
    return groups


def _pixels(size):
    width, height = size
    _check(width > 0 and height > 0 and width * height <= _MAX_PIXELS,
           '图片尺寸无效或超过 1600 万像素。')


def _png_field(kind, body, remaining):
    """只解压一次。不要 flush：其长度参数不是输出上限。"""
    key, sep, data = body.partition(b'\0')
    _check(sep and 1 <= len(key) <= 79)
    if kind == b'tEXt':
        return key, data, 0
    if kind == b'iTXt':
        _check(data[:2] in (b'\0\0', b'\1\0'))
        compressed = data[0]
        _, _, data = data[2:].split(b'\0', 2)
        if not compressed:
            return key, data, 0
    else:  # zTXt 和 iCCP 都有一个压缩方法字节。
        _check(data[:1] == b'\0')
        data = data[1:]
    stream = zlib.decompressobj()
    value = stream.decompress(data, remaining + 1)
    _check(len(value) <= remaining, 'PNG 压缩元数据展开后累计超过 2 MiB。')
    _check(stream.eof and not stream.unconsumed_tail and not stream.unused_data)
    return key, value, len(value)


def _checked_png(raw):
    """校验完整块链，包括 IDAT 后的块。下游只看像素块和白名单明文 tEXt。"""
    keep = (b'prompt', b'workflow', b'parameters', b'Comment', b'Description',
            b'Software', b'Source', b'Title')
    clean = bytearray(raw[:8])
    fields = {}
    offset, remaining = 8, _MAX_METADATA
    seen_data = False
    for index in range(8192):
        length, kind = struct.unpack_from('>I4s', raw, offset)
        end = offset + 8 + length
        _check(end + 4 <= len(raw))
        crc, = struct.unpack_from('>I', raw, end)
        _check(zlib.crc32(memoryview(raw)[offset + 4:end]) == crc)
        _check((index == 0) == (kind == b'IHDR'))
        if kind in (b'tEXt', b'iTXt', b'zTXt', b'iCCP'):
            key, body, used = _png_field(kind, raw[offset + 8:end], remaining)
            remaining -= used
            if kind != b'iCCP' and key in keep and body:
                fields[key] = body
        elif kind == b'IEND':
            _check(seen_data and length == 0 and end + 4 == len(raw))
            _check(sum(map(len, fields.values())) <= _MAX_METADATA, '绘图元数据超过 2 MiB。')
            for key, body in fields.items():
                chunk = b'tEXt' + key + b'\0' + body
                clean.extend(struct.pack('>I', len(chunk) - 4) + chunk + struct.pack('>I', zlib.crc32(chunk)))
            clean.extend(raw[offset:])
            return bytes(clean)
        elif kind in (b'IHDR', b'PLTE', b'tRNS', b'IDAT'):
            if kind == b'IHDR':
                _check(length == 13)
            if kind == b'IDAT':
                seen_data = True
            clean.extend(memoryview(raw)[offset:end + 4])
        else:
            _check(kind[:1].islower() and kind not in (b'acTL', b'fcTL', b'fdAT'))
        offset = end + 4
    raise CliError('bad_param', 'PNG 块数量过多。')


def _check_graph(fields):
    """复用解析器的图形映射，提前限制 JoinString 重复引用带来的展开量。"""
    prompt = metadata._load_json(fields['prompt'])
    nodes = {k: v for k, v in prompt.items() if isinstance(v, dict) and v.get('class_type')} \
        if isinstance(prompt, dict) else {}
    if not nodes:
        workflow = metadata._load_json(fields['workflow'])
        if isinstance(workflow, dict):
            nodes = metadata._workflow_to_nodes(workflow)
    message = '绘图节点或文字展开过于复杂。'
    _check(len(nodes) <= 2048, message)
    pending = []
    for node in nodes.values():
        inputs = node.get('inputs') or {}
        _check(isinstance(inputs, dict) and len(inputs) <= 512, message)
        if metadata._is_sampler(node):
            pending.extend((inputs.get('positive'), inputs.get('negative')))
        if 'loramanager' in str(node['class_type']).lower():
            _check_numeric_runs(inputs.get('text'))
    _check(len(pending) <= 64, message)
    # 与 _collect_text 一样只跟随文字输入；逐次计费而非按节点去重。
    work = 0
    while pending:
        ref = pending.pop()
        child = metadata._link(ref, nodes)
        if child is None:
            continue
        inputs = nodes[child].get('inputs') or {}
        work += 1 + len(inputs)
        _check(work <= 8192, message)
        for key, value in inputs.items():
            if key in ('text', 'positive', 'negative', 'value', 'string', 'prompt') or key.startswith('string_'):
                if isinstance(value, list):
                    pending.append(value)
                elif isinstance(value, str):
                    work += len(value) // 16
            elif key == 'delimiter' and isinstance(value, str):
                work += len(value) * len(inputs) // 16
        _check(work <= 8192, message)


def _check_numeric_runs(text):
    # 原解析器接受无界数字与多行空白；在调用其正则前排除超长退化输入。
    if isinstance(text, str):
        _check(not re.search(r'[0-9]{128}|\s{512}', text), '绘图参数过于复杂。')


def _preview(raw, kind, size):
    try:
        from PIL import Image
    except ImportError:
        raise CliError('unavailable', '请安装带 WebP 支持的 Pillow 后再识别图片。') from None
    with Image.open(io.BytesIO(raw), formats=(_FORMATS[kind],)) as image:
        _check(list(image.size) == size and getattr(image, 'n_frames', 1) == 1)
        image.load()
        image.thumbnail((160, 160), Image.Resampling.LANCZOS)
        # 只拷贝像素，不沿用源对象的 EXIF、ICC、XMP、comment 或其他 info。
        pixels = image.convert('RGBA')
        clean = Image.frombytes('RGBA', pixels.size, pixels.tobytes())
        output = io.BytesIO()
        clean.save(output, 'WEBP', quality=75, method=4)
    return base64.b64encode(output.getvalue()).decode('ascii')


def _has_sampling_fields(sampler):
    # EXIF 日常备注也可能含 Steps。只认同一参数行的采样字段，不用相机型号或图片尺寸佐证。
    steps, cfg = sampler.get('steps'), sampler.get('cfg')
    return (type(steps) is int and steps > 0 and
            (bool(sampler.get('sampler')) or sampler.get('seed') is not None
             or (cfg is not None and math.isfinite(cfg))))


def validate_image_bytes(raw):
    """执行与 inspect_media 相同的结构/体积/像素/图展开上限，返回清理后的 PNG 字节。"""
    if not isinstance(raw, (bytes, bytearray)):
        raise CliError('bad_param', '图片内容无效。')
    raw = bytes(raw)
    _check(0 < len(raw) <= _MAX_BYTES, '图片为空或超过 8 MiB。')
    kind = metadata.sniff_ext(raw)
    _check(kind in _FORMATS, '仅支持 PNG、JPEG、WebP 图片。')
    size = metadata._image_size(raw)
    _pixels(size)
    if kind == 'png':
        raw = _checked_png(raw)
        fields = metadata.parse_png_text(raw)
        _check_graph(fields)
        _check_numeric_runs(fields['parameters'])
    else:
        comment = metadata._jpeg_user_comment(raw) if kind == 'jpg' else metadata._webp_user_comment(raw)
        _check(len(comment) <= _MAX_METADATA, '绘图元数据超过 2 MiB。')
        _check_numeric_runs(comment)
    return raw


def validate_image_file(path):
    """按与 inspect_media 相同上限读取并校验磁盘图片。"""
    from pathlib import Path

    p = Path(path)
    try:
        size = p.stat().st_size
    except OSError:
        raise CliError('bad_param', '图片不存在或无法读取。') from None
    _check(0 < size <= _MAX_BYTES, '图片为空或超过 8 MiB。')
    try:
        data = p.read_bytes()
    except OSError:
        raise CliError('bad_param', '图片不存在或无法读取。') from None
    _check(len(data) <= _MAX_BYTES, '图片为空或超过 8 MiB。')
    return validate_image_bytes(data)


def _image(encoded):
    _check(type(encoded) is str and 0 < len(encoded) <= 4 * ((_MAX_BYTES + 2) // 3),
           '请提供不超过 8 MiB 的图片。')
    try:
        raw = base64.b64decode(encoded, validate=True)
    except Exception:  # noqa: BLE001
        raise CliError('bad_param', '图片编码无效。') from None
    raw = validate_image_bytes(raw)
    kind = metadata.sniff_ext(raw)
    size = metadata._image_size(raw)
    preview = _preview(raw, kind, size)
    parsed = metadata.parse_bytes(raw)
    if parsed['ok'] and parsed['source'] in ('a1111', 'comfyui', 'novelai', 'swarmui'):
        positive, negative = _string(parsed['positive']), _string(parsed['negative'])
        groups = _groups(parsed['groups']) or _tag_groups(positive)
        if parsed['source'] == 'novelai':
            if positive or negative or groups:
                model = str((parsed.get('model') or {}).get('unet') or '')
                label = 'NovelAI V5' if 'V5' in model else ('NovelAI V4' if 'V4' in model else 'NovelAI')
                return _result('novelai', label + ' 绘图元数据', positive=positive,
                               negative=negative, groups=groups, parsed=parsed, preview=preview)
        # 有效 LoRA 本身就是绘图信息；仅 A1111 的普通正文需要额外采样证据。
        elif groups or ((positive or negative) and
                        (parsed['source'] in ('comfyui', 'swarmui') or _has_sampling_fields(parsed['sampler']))):
            label = {'a1111': 'A1111', 'swarmui': 'SwarmUI/MooshieUI'}.get(parsed['source'], 'ComfyUI')
            return _result(parsed['source'], label + ' 绘图元数据', positive=positive, negative=negative,
                           groups=groups, parsed=parsed, preview=preview)
    return _result('none', '未发现绘图提示词或 LoRA', preview=preview, size=size)


_WEIGHT = r'[+-]?(?:[0-9]{1,16}(?:\.[0-9]{0,16})?|\.[0-9]{1,16})'
_TAG = re.compile(rf'<lora:([^:<>\r\n]{{1,256}}):[ \t]*({_WEIGHT})[ \t]*'
                  rf'(?::[ \t]*({_WEIGHT})[ \t]*)?>', re.I)
_LABEL = re.compile(
    r'(?<!\w)(?:(?P<negative>negative(?:[ \t]+prompt)?|(?:负向?|负面|反向|反面)(?:提示词?|词)?)'
    r'|(?P<style>画风|风格|style)(?:提示词|词)?'
    r'|(?:positive[ \t]+)?prompt|positive|提示词|(?:正向?|正面)(?:提示词?|词)?)'
    r'[ \t]*[:：]', re.I)
_STEPS = re.compile(r'(?<!\w)steps[ \t]*[:：][ \t]*(?=[0-9])', re.I)
_STYLE = re.compile(
    r'^(?:水彩|油画|水墨|厚涂|素描|版画|国画|工笔|赛博朋克|日系|二次元|像素|复古|动漫|写实|极简|扁平|插画|黑白漫画)'
    r'(?:画风|风格|风|画|插画|渲染|质感)?(?:$|[，,、\s])'
    r'|^(?:in the style of |(?:watercolor|oil painting|anime|ink wash|pixel art|cinematic|comic book) style\b)'
    r'|^[\w -]{1,24}(?:画风|风格| style)(?:$|[，,、])', re.I)
_CHAT = re.compile(
    r'[?？!！。]|https?://|(?:哈哈|大家|你们|今天|明天|怎么|谢谢|请问|有人|这个|那个|吃饭|好看|吗|呢|吧'
    r'|我|求|大佬|分享|喜欢|收到|辛苦|你好|好的|好嘞|这种|那种|的画风|的风格)'
    r'|\b(?:hi|hey|hello|bye|thanks|please|you|what|when|why|how|we|they|can|did|my|your|like|love)\b', re.I)


def _tag_groups(text):
    # 单次扫描，权重的两部分有独立的边界；不把 0.0 当成未填。
    rows = []
    for match in _TAG.finditer(text):
        name, model, clip = match.groups()
        rows.append(dict(name=name, model_weight=float(model),
                         clip_weight=float(clip if clip is not None else model), active=True))
    return _groups([{'loras': rows}])


def _tags(text):
    parts = [part.strip() for part in re.split('[,，、]', text) if part.strip()]
    if len(parts) < 3 or len(set(parts)) < 3:
        return False
    return all(len(part) <= 80 and len(part.split()) <= 7 and re.search(r'[^\W\d_]', part)
               and not re.search(r'[^\w\s()（）.:+\-\\/\'\[\]]', part) for part in parts)


def _split_labels(body, searchable):
    labels = list(_LABEL.finditer(searchable))
    _check(len(labels) <= 32, '提示词分段过多。')
    if not labels:
        return body, '', ''
    pos, neg = [], []
    if labels[0].lastgroup == 'negative':
        pos.append(body[:labels[0].start()].strip(' \t\n,，;；'))
    for i, label in enumerate(labels):
        end = labels[i + 1].start() if i + 1 < len(labels) else len(body)
        value = body[label.end():end].strip()
        if end < len(body):
            value = value.rstrip(',，;；').rstrip()
        if value:
            (neg if label.lastgroup == 'negative' else pos).append(value)
    reason = '画风标签' if any(m.lastgroup == 'style' for m in labels) else '提示词标签'
    return '\n'.join(filter(None, pos)), '\n'.join(neg), reason


def _text(text, manual):
    text = _string(text)
    if manual:
        # 人工编辑后，整个字段就是正向。不要再按冒号、逗号、参数或换行改写它。
        return _result('manual', '手动输入', positive=text, groups=_tag_groups(text))
    text = text.replace('\r\n', '\n').replace('\r', '\n')
    # 名为 style、negative、steps 的 LoRA 不是字段。等长遮盖后仍按原文切片。
    searchable = _TAG.sub(lambda m: ' ' * len(m[0]), text)
    steps = _STEPS.search(searchable)
    parsed = None
    if steps:
        parameters = 'Steps: ' + text[steps.end():].replace('，', ',').replace('：', ':')
        _check_numeric_runs(parameters)
        parsed = metadata.parse_a1111(parameters)
        text = text[:steps.start()].rstrip(' \t\n,，;；')
    positive, negative, reason = _split_labels(text, searchable[:len(text)])
    groups = _tag_groups(positive)
    if parsed:
        reason = 'A1111 采样参数'
    elif groups:
        reason = 'LoRA 画风'
    elif not reason and not _CHAT.search(text):
        if _STYLE.search(text):
            reason = '文字画风'
        elif _tags(text):
            reason = '逗号标签串'
    if not reason or not (positive or negative or groups):
        return _result('text', '未识别到提示词或画风')
    return _result('a1111' if parsed else 'text', reason, positive=positive,
                   negative=negative, groups=groups, parsed=parsed)


def inspect_media(payload):
    """合法输入始终返回统一字段；未知内容 matched=False，错误只抛无正文的 CliError。"""
    try:
        _check(type(payload) is dict and len(payload) in (1, 2), '请只提供一张图片或一段文字。')
        if payload.keys() == {'image_b64'}:
            with _IMAGE_LOCK:
                return _image(payload['image_b64'])
        _check(payload.keys() in ({'text'}, {'text', 'manual'}) and type(payload.get('manual', False)) is bool,
               '请只提供 image_b64 或 text 和可选的布尔值 manual。')
        return _text(payload['text'], payload.get('manual', False))
    except CliError:
        raise
    except Exception:
        # Pillow、结构化文本和不同 Python 版本抛出的异常类型不统一，不把原文带给调用方。
        raise CliError('bad_param', '媒体编码、图片内容或绘图参数无效。') from None
