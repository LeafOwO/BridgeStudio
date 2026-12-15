"""媒体元数据共享底座：有界容器读取、图片尺寸、EXIF 子 IFD 与有限解压。

以 gallery 的累计预算 `_Reader` 为真源，纯标准库实现。gallery 直接复用；
intake 独立运行为可选依赖（导入失败时使用自身回退实现），宿主内共用同一份边界逻辑。
"""
from __future__ import annotations

import os
import struct
import zlib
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
_ATOMS = {b'\xa9cmt': 'comment', b'\xa9des': 'description', b'desc': 'description', b'ldes': 'description'}


def _check(condition):
    if not condition:
        raise ValueError('Invalid or oversized media metadata')


def _decompress_exact(blob: bytes, limit: int) -> bytes:
    stream = zlib.decompressobj()
    out = stream.decompress(blob, limit + 1)
    _check(len(out) <= limit and stream.eof and not stream.unused_data and not stream.unconsumed_tail)
    return out


def bounded_decompress(blob: bytes, limit: int = 16 * 1024 * 1024) -> bytes:
    """有界解压单个压缩文本块：超限、尾随数据或损坏返回空串。"""
    try:
        return _decompress_exact(bytes(blob), int(limit))
    except (ValueError, TypeError, zlib.error, OverflowError):
        return b''


def sniff_image(data) -> str:
    if not isinstance(data, (bytes, bytearray)) or not data:
        return ''
    if bytes(data[:8]) == _PNG:
        return 'png'
    if bytes(data[:3]) == b'\xff\xd8\xff':
        return 'jpg'
    if bytes(data[:4]) == b'RIFF' and bytes(data[8:12]) == b'WEBP':
        return 'webp'
    return ''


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
            data = _decompress_exact(data, limit)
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
                value = reader.read(start, end - start)
                if int.from_bytes(value[:2], 'big') == len(value) - 4:
                    reader.tag(_ATOMS[kind], value[4:])
    visit(0, reader.end, 0)


def _ebml(reader, pos, stop):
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


def read_container_tags(path, verify=None):
    """有界读取图片/视频容器标签，返回 (fields, size, duplicate)。"""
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
            raise
        return {}, (), False
    except (ValueError, TypeError, OverflowError, RecursionError, struct.error, zlib.error):
        return {}, (), False


def _png_size(data):
    try:
        offset = 8
        total = len(data)
        while offset + 8 <= total:
            length = struct.unpack(">I", data[offset:offset + 4])[0]
            ctype = bytes(data[offset + 4:offset + 8])
            body_start = offset + 8
            body_end = body_start + length
            if length > total or body_end > total:
                break
            if ctype == b"IHDR" and length >= 8:
                width, height = struct.unpack(">II", bytes(data[body_start:body_start + 8]))
                return [int(width), int(height)]
            if ctype == b"IDAT":
                break
            if ctype == b"IEND":
                break
            offset = body_end + 4
    except (struct.error, ValueError, IndexError):
        pass
    return [0, 0]


def _jpeg_size(data):
    index = 2
    total = len(data)
    while index + 4 <= total:
        if data[index] != 0xFF:
            index += 1
            continue
        marker = data[index + 1]
        if marker in (0xD8, 0xD9) or 0xD0 <= marker <= 0xD7:
            index += 2
            continue
        if index + 4 > total:
            break
        (length,) = struct.unpack(">H", data[index + 2:index + 4])
        if length < 2:
            break
        if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
            segment = data[index + 4:index + 2 + length]
            if len(segment) >= 5:
                height, width = struct.unpack(">HH", segment[1:5])
                return [int(width), int(height)]
            break
        index += 2 + length
    return [0, 0]


def _webp_size(data):
    try:
        offset = 12
        total = len(data)
        while offset + 8 <= total:
            fourcc = bytes(data[offset:offset + 4])
            (length,) = struct.unpack("<I", data[offset + 4:offset + 8])
            body = data[offset + 8:offset + 8 + length]
            if fourcc == b"VP8X" and len(body) >= 10:
                width = int.from_bytes(body[4:7], "little") + 1
                height = int.from_bytes(body[7:10], "little") + 1
                return [width, height]
            if fourcc == b"VP8 " and len(body) >= 10:
                width = struct.unpack("<H", body[6:8])[0] & 0x3FFF
                height = struct.unpack("<H", body[8:10])[0] & 0x3FFF
                return [int(width), int(height)]
            if fourcc == b"VP8L" and len(body) >= 5:
                if body[0] != 0x2F:
                    break
                bits = int.from_bytes(body[1:5], "little")
                width = (bits & 0x3FFF) + 1
                height = ((bits >> 14) & 0x3FFF) + 1
                return [int(width), int(height)]
            offset += 8 + length + (length & 1)
    except (struct.error, ValueError, IndexError):
        pass
    return [0, 0]


def image_size(data) -> list[int]:
    kind = sniff_image(data)
    if kind == "png":
        return _png_size(data)
    if kind == "jpg":
        return _jpeg_size(data)
    if kind == "webp":
        return _webp_size(data)
    return [0, 0]


def tiff_user_comment(tiff: bytes) -> str:
    """TIFF 主 IFD + Exif 子 IFD（0x8769）中的 UserComment / ImageDescription。"""
    if len(tiff) < 8:
        return ""
    order = tiff[:2]
    if order == b"II":
        endian = "<"
    elif order == b"MM":
        endian = ">"
    else:
        return ""
    try:
        (magic,) = struct.unpack(endian + "H", tiff[2:4])
        if magic != 42:
            return ""
        (ifd_offset,) = struct.unpack(endian + "I", tiff[4:8])
        if ifd_offset + 2 > len(tiff):
            return ""
        offsets = [ifd_offset]
        seen_offsets: set[int] = set()
        while offsets:
            offset = offsets.pop(0)
            if offset in seen_offsets or len(seen_offsets) >= 2 or offset + 2 > len(tiff):
                continue
            seen_offsets.add(offset)
            (count,) = struct.unpack(endian + "H", tiff[offset:offset + 2])
            for index in range(min(count, 512)):
                entry = offset + 2 + index * 12
                if entry + 12 > len(tiff):
                    return ""
                tag, dtype, amount = struct.unpack(endian + "HHI", tiff[entry:entry + 8])
                value_field = tiff[entry + 8:entry + 12]
                if tag == 0x8769:
                    if dtype in (3, 4, 13) and amount == 1:
                        (sub_offset,) = struct.unpack(endian + "I", value_field)
                        if sub_offset not in seen_offsets and sub_offset != offset:
                            offsets.append(sub_offset)
                    continue
                if tag not in (0x9286, 0x010E):
                    continue
                if amount <= 4:
                    payload = value_field[:amount]
                else:
                    (value_offset,) = struct.unpack(endian + "I", value_field)
                    if value_offset + amount > len(tiff):
                        continue
                    payload = tiff[value_offset:value_offset + amount]
                if tag == 0x9286 and payload[:8] in (b"UNICODE\x00", b"ASCII\x00\x00\x00"):
                    prefix, payload = payload[:8], payload[8:]
                    if prefix.startswith(b"UNICODE"):
                        try:
                            return payload.decode("utf-16-le", "replace").strip("\x00").strip()
                        except (UnicodeDecodeError, ValueError):
                            return ""
                    return payload.decode("latin-1", "replace").strip("\x00").strip()
                if tag == 0x010E:
                    text = payload.decode("latin-1", "replace").strip("\x00").strip()
                    if "Steps:" in text:
                        return text
    except (struct.error, ValueError):
        return ""
    return ""
