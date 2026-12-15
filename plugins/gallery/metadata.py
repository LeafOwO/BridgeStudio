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


_MAX_READ = 4 * 1024 * 1024
_MAX_TAG = 1024 * 1024
_MAX_TEXT = 16 * 1024
_MAX_NODES = 2048
_MAX_LINKS = 8192
_PNG = b'\x89PNG\r\n\x1a\n'
_IMAGES = {'.png', '.jpg', '.jpeg', '.webp'}
_VIDEO = {'.mp4', '.mov', '.webm', '.mkv'}
_FIELDS = {'prompt', 'workflow', 'parameters', 'comment', 'description', 'source', 'software'}


def _check(condition):
    if not condition:
        raise ValueError('Invalid or oversized media metadata')


class _Reader:
    """所有容器共用累计预算；偏移只来自结构化块头，不扫描像素或音视频数据。"""

    def __init__(self, file):
        self.file = file
        self.end = os.fstat(file.fileno()).st_size
        self.remaining = _MAX_READ
        self.calls = 16384
        self.text_left = 2 * _MAX_TAG
        self.fields = {}
        self.duplicate = False
        self.size = ()

    def read(self, pos, length):
        _check(0 <= length <= self.remaining and 0 <= pos <= self.end - length and self.calls > 0)
        self.remaining -= length
        self.calls -= 1
        self.file.seek(pos)
        data = self.file.read(length)
        _check(len(data) == length)
        return data

    def tag(self, name, data, compressed=False):
        name = name.lower()
        if name not in _FIELDS:
            return
        limit = min(self.text_left, _MAX_TAG)
        if compressed:
            # 不用 flush：它的 length 并非输出上限。重复键也要计费。
            stream = zlib.decompressobj()
            data = stream.decompress(data, limit + 1)
            _check(stream.eof and not stream.unused_data and not stream.unconsumed_tail)
        _check(len(data) <= limit)
        self.text_left -= len(data)
        try:
            text = data.decode('utf-8-sig')
        except UnicodeError:
            text = data.decode('latin1')  # PNG tEXt
        if text.strip('\0 '):
            self.duplicate |= name in self.fields
            self.fields[name] = text.rstrip('\0')


def _size(width, height):
    _check(0 < min(width, height) and max(width, height) <= 32768 and width * height <= 100_000_000)
    return width, height


def _png(reader):
    _check(reader.read(0, 8) == _PNG)
    pos, pixels = 8, False
    while pos < reader.end:
        length, kind = struct.unpack('>I4s', reader.read(pos, 8))
        start, end = pos + 8, pos + 12 + length
        _check(end <= reader.end and (pos == 8) == (kind == b'IHDR'))
        if kind in (b'IHDR', b'tEXt', b'zTXt', b'iTXt', b'IEND'):
            _check(length <= _MAX_TAG + 256)
            block = reader.read(start, length + 4)
            data = block[:-4]
            _check(zlib.crc32(data, zlib.crc32(kind)) == int.from_bytes(block[-4:], 'big'))
            if kind == b'IHDR':
                _check(length == 13)
                reader.size = _size(*struct.unpack_from('>II', data))
            elif kind == b'IEND':
                _check(not length and pixels and end == reader.end)
                return
            else:
                key, sep, value = data.partition(b'\0')
                _check(sep and 1 <= len(key) <= 79)
                compressed = kind == b'zTXt'
                if kind == b'iTXt':
                    _check(value[:2] in (b'\0\0', b'\1\0'))
                    compressed = bool(value[0])
                    _, _, value = value[2:].split(b'\0', 2)
                elif compressed:
                    _check(value.startswith(b'\0'))
                    value = value[1:]
                reader.tag(key.decode('latin1'), value, compressed)
        elif kind == b'IDAT' and length:
            pixels = True
        pos = end
    raise ValueError('Missing IEND')


def _exif(reader, blob):
    """TIFF 主 IFD 与 Exif 子 IFD。只收 UserComment、绘图描述和 ComfyUI 前缀字段。"""
    data = blob.removeprefix(b'Exif\0\0')
    if data[:2] not in (b'II', b'MM'):
        return
    order = '<' if data[:2] == b'II' else '>'
    magic, first = struct.unpack_from(order + 'HI', data, 2)
    _check(magic == 42)
    offsets = [first]
    for offset in offsets:
        count, = struct.unpack_from(order + 'H', data, offset)
        _check(count <= 512)
        for i in range(count):
            pos = offset + 2 + i * 12
            tag, typ, size, pointer = struct.unpack_from(order + 'HHII', data, pos)
            if tag == 0x8769 and len(offsets) == 1 and pointer != first:
                offsets.append(pointer)
            if tag not in (0x9286, 0x010E, 0x010F, 0x0110) or typ not in (1, 2, 7):
                continue
            start = pos + 8 if size <= 4 else pointer
            _check(start + size <= len(data) and size <= reader.text_left)
            value = data[start:start + size].removeprefix(b'ASCII\0\0\0')
            if value.startswith(b'UNICODE\0'):
                body = value[8:]
                encoding = 'utf-16' if body[:2] in (b'\xfe\xff', b'\xff\xfe') else 'utf-16-le'
                for codec in (encoding, 'utf-16-be'):
                    text = body.decode(codec, 'replace').rstrip('\0')
                    if 'Steps:' in text or text.lstrip().startswith('{'):
                        break
                value = text.encode('utf-8')
            if value[:7].lower() == b'prompt:':
                reader.tag('prompt', value[7:])
            elif value[:9].lower() == b'workflow:':
                reader.tag('workflow', value[9:])
            elif tag in (0x9286, 0x010E):
                reader.tag('comment' if tag == 0x9286 else 'description', value)
            else:
                reader.text_left -= size


def _jpeg(reader):
    _check(reader.read(0, 2) == b'\xff\xd8')
    pos = 2
    while pos < reader.end:
        prefix, marker = reader.read(pos, 2)
        _check(prefix == 255)
        if marker in (0xDA, 0xD9):  # 起始扫描或 EOI
            return
        if marker == 255:
            pos += 1
            continue
        length = int.from_bytes(reader.read(pos + 2, 2), 'big')
        _check(length >= 2 and pos + 2 + length <= reader.end)
        if marker == 0xE1:
            data = reader.read(pos + 4, length - 2)
            if data.startswith(b'Exif\0\0'):
                _exif(reader, data)
        elif marker == 0xFE:
            reader.tag('comment', reader.read(pos + 4, length - 2))
        elif 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
            _check(length >= 7)
            height, width = struct.unpack('>HH', reader.read(pos + 5, 4))
            reader.size = _size(width, height)
        pos += 2 + length
    raise ValueError('Missing JPEG scan')


def _webp(reader):
    magic, length, kind = struct.unpack('<4sI4s', reader.read(0, 12))
    _check(magic == b'RIFF' and kind == b'WEBP' and length + 8 == reader.end)
    pos = 12
    while pos < reader.end:
        kind, length = struct.unpack('<4sI', reader.read(pos, 8))
        end = pos + 8 + length + length % 2
        _check(end <= reader.end)
        if kind == b'EXIF' and length <= _MAX_TAG:
            _exif(reader, reader.read(pos + 8, length))
        elif kind == b'VP8X' and length >= 10:
            dims = reader.read(pos + 12, 6)
            reader.size = _size(int.from_bytes(dims[:3], 'little') + 1, int.from_bytes(dims[3:], 'little') + 1)
        elif kind == b'VP8 ' and not reader.size and length >= 10:
            signature, width, height = struct.unpack('<3sHH', reader.read(pos + 11, 7))
            if signature == b'\x9d\x01\x2a':
                reader.size = _size(width & 0x3fff, height & 0x3fff)
        elif kind == b'VP8L' and not reader.size and length >= 5:
            signature, bits = struct.unpack('<BI', reader.read(pos + 8, 5))
            if signature == 0x2f:
                reader.size = _size((bits & 0x3fff) + 1, ((bits >> 14) & 0x3fff) + 1)
        pos = end


# MP4 / MOV：ffmpeg 的 iTunes comment，以及 use_metadata_tags 写出的 mdta 键表。
_ATOMS = {b'\xa9cmt': 'comment', b'\xa9des': 'description', b'desc': 'description', b'ldes': 'description'}


def _boxes(reader, pos, stop):
    while pos + 8 <= stop:
        length, kind = struct.unpack('>I4s', reader.read(pos, 8))
        start = pos + 8
        if length == 1:
            _check(start + 8 <= stop)
            length = int.from_bytes(reader.read(start, 8), 'big')
            start += 8
        elif not length:
            length = stop - pos
        end = pos + length
        _check(start <= end <= stop)
        yield kind, start, end
        pos = end


def _mp4(reader):
    def visit(pos, stop, depth):
        _check(depth <= 6)
        keys = {}
        for kind, start, end in _boxes(reader, pos, stop):
            if kind in (b'moov', b'udta', b'meta'):
                visit(start + (4 if kind == b'meta' else 0), end, depth + 1)
            elif kind == b'keys':
                for i, (ns, a, b) in enumerate(_boxes(reader, start + 8, end), 1):
                    _check(i <= 256)
                    if ns == b'mdta' and b - a <= 64:
                        keys[i.to_bytes(4, 'big')] = reader.read(a, b - a).decode('ascii', 'replace').lower()
            elif kind == b'ilst':
                for key, a, b in _boxes(reader, start, end):
                    name = keys.get(key, _ATOMS.get(key))
                    if name in _FIELDS:
                        for atom, c, d in _boxes(reader, a, b):
                            if atom == b'data' and 8 <= d - c <= _MAX_TAG + 8:
                                reader.tag(name, reader.read(c + 8, d - c - 8))
            elif kind in _ATOMS and 4 <= end - start <= _MAX_TAG + 4:
                # QuickTime udta text: length, language, payload.
                value = reader.read(start, end - start)
                if int.from_bytes(value[:2], 'big') == len(value) - 4:
                    reader.tag(_ATOMS[kind], value[4:])
    visit(0, reader.end, 0)


def _ebml(reader, pos, stop):
    """Matroska 元素的 ID 保留标志位，长度移去标志位；未知长度按父边界截止。"""
    while pos < stop:
        raw = reader.read(pos, min(12, stop - pos))
        n = 9 - raw[0].bit_length()
        _check(n <= 4 and n < len(raw))
        m = 9 - raw[n].bit_length()
        _check(m <= 8 and n + m <= len(raw))
        mask = (1 << (7 * m)) - 1
        length = int.from_bytes(raw[n:n + m], 'big') & mask
        start = pos + n + m
        end = stop if length == mask else start + length
        _check(end <= stop)
        yield int.from_bytes(raw[:n], 'big'), start, end
        pos = end


def _matroska(reader):
    def visit(pos, stop, depth):
        _check(depth <= 8)
        name = value = None
        for kind, start, end in _ebml(reader, pos, stop):
            # Segment / Tags / Tag / SimpleTag. Cluster、Tracks、Attachments 均跳过。
            if kind in (0x18538067, 0x1254C367, 0x7373, 0x67C8):
                visit(start, end, depth + 1)
            elif kind == 0x45A3 and end - start <= 64:
                name = reader.read(start, end - start).decode('ascii', 'replace').lower()
            elif kind == 0x4487 and end - start <= _MAX_TAG:
                value = (start, end - start)
        if name in _FIELDS and value:
            reader.tag(name, reader.read(*value))
    _check(reader.read(0, 4) == b'\x1aE\xdf\xa3')
    visit(0, reader.end, 0)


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
        keys = [role, 'text', 'prompt', 'caption', 'value', 'string', 'text_g', 'text_l',
                'clip_l', 'clip_g', 't5xxl', 'conditioning', 'conditioning_1', 'conditioning_2']
        sep = ' '
        if 'join' in kind and 'string' in kind:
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


def _model(nodes, ref):
    model, loras, seen = '', [], set()
    nid = _link(ref)
    while nid in nodes and nid not in seen and len(seen) < 64:
        seen.add(nid)
        kind, inputs = nodes[nid]
        if 'loader' in kind:
            model = _basename(inputs.get('ckpt_name') or inputs.get('unet_name')) or model
            name = _basename(inputs.get('lora_name'))
            if name and 'lora' in kind and len(loras) < 32:
                item = {'name': name}
                for key, src in (('model_weight', 'strength_model'), ('clip_weight', 'strength_clip')):
                    weight = _number(inputs.get(src))
                    if weight is not None:
                        item[key] = weight
                loras.append(item)
        nid = _link(inputs.get('model'))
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


def _parse(fields, png, *, details=False):
    if png and any(_text(fields.get(k), 128).casefold() == 'novelai' for k in ('software', 'source')):
        return _novelai(fields)
    # VideoHelperSuite 的 comment 常为 {prompt, workflow}；原生视频也可各自单独存标签。
    candidates = [fields.get(k) for k in ('prompt', 'workflow', 'comment', 'description', 'parameters')]
    for value in candidates:
        obj = _object(value)
        if not obj:
            continue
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
    # One bounded container reader for the small gallery view and for reroll.
    try:
        path = Path(path)
        suffix = path.suffix.lower()
        if suffix not in _IMAGES | _VIDEO or (verify is None and not path.is_file()):
            return {}, (), False
        with path.open('rb', buffering=0) as file:
            if verify is not None:
                verify(os.fstat(file.fileno()))
            reader = _Reader(file)
            if suffix == '.png':
                _png(reader)
            elif suffix in ('.jpg', '.jpeg'):
                _jpeg(reader)
            elif suffix == '.webp':
                _webp(reader)
            elif suffix in ('.mp4', '.mov'):
                _mp4(reader)
            else:
                _matroska(reader)
            if verify is not None:
                verify(os.fstat(file.fileno()))
        return reader.fields, reader.size, reader.duplicate
    except OSError:
        if verify is not None:
            raise  # A transient I/O failure must not be cached as an empty parse.
        return {}, (), False
    except (ValueError, TypeError, OverflowError, RecursionError, struct.error, zlib.error):
        return {}, (), False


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
            if 'loras' in inputs:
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
