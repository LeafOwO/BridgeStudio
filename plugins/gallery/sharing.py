"""Local gallery copies. Only vetted paths can be redeemed by a desktop drag ticket."""
import hashlib
import io
import os
import re
import tempfile
import threading
from pathlib import Path
from urllib.parse import urlencode

from agentbridge import config
from agentbridge.output import CliError
from . import folders, metadata

_BUCKETS = {'share': 'Share', 'encrypted': 'BridgeShare'}
_TYPES = {'PNG': '.png', 'JPEG': '.jpg', 'WEBP': '.webp', 'BMP': '.bmp', 'GIF': '.gif'}
_LIMIT = 64 * 1024 * 1024
_SLOT = threading.BoundedSemaphore(1)


def check(ok, message='图片无效或已更改，请刷新后再试'):
    if not ok:
        raise CliError('bad_param', message, '请核对所选图片和分享方式')


def directory(scope):
    check(scope in _BUCKETS)
    folder = config.state_dir('gallery') / _BUCKETS[scope]
    folders._walk(folder, missing=True)
    folder.mkdir(exist_ok=True)
    folders._directory(folder)
    return folder


def resolve(scope, relative, version):
    if scope not in _BUCKETS:
        return folders.resolve(scope, relative, version)
    check(re.fullmatch(r'[a-f0-9]{64}\.(?:png|jpg|webp|bmp|gif)', relative))
    check(relative.endswith('.png'))
    path = directory(scope) / relative
    folders._file(path, version)
    with path.open('rb') as stream:
        digest = hashlib.sha256()
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(chunk)
        check(digest.hexdigest() == path.stem)
    return path


def _without_stealth(image):
    # Both row-major and column-major NovelAI variants occur in the wild.
    # Zero the complete affected bit plane only on a positive signature match.
    from PIL import Image
    for order in (None, Image.Transpose.TRANSPOSE):
        head = image.crop((0, 0, min(120, image.width), min(120, image.height)))
        if order is not None:
            head = head.transpose(order)
        for channels in ('A', 'RGB'):
            if channels == 'A' and 'A' not in head.getbands():
                continue
            plane = head.getchannel('A') if channels == 'A' else head.convert('RGB')
            bits = plane.tobytes()[:120]
            if len(bits) != 120:
                continue
            header = bytes(sum((bits[i+j] & 1) << (7-j) for j in range(8)) for i in range(0,120,8))
            if header in (b'stealth_pnginfo', b'stealth_pngcomp', b'stealth_rgbinfo', b'stealth_rgbcomp'):
                for channel in channels:
                    lut = [v | 1 if channel == 'A' and v >= 254 else v & 254 for v in range(256)]
                    if channel == 'A':
                        image.putalpha(image.getchannel(channel).point(lut))
                    else:
                        bands = list(image.split())
                        bands[image.getbands().index(channel)] = image.getchannel(channel).point(lut)
                        image = Image.merge(image.mode, bands)
    return image


def clean(raw):
    from PIL import Image, ImageOps
    with Image.open(io.BytesIO(raw), formats=list(_TYPES)) as source:
        check(source.width * source.height <= 32_000_000, '图片超过 3200 万像素')
        check(not getattr(source, 'is_animated', False), '暂不导出动图，已跳过')
        alpha = 'A' in source.getbands() or 'transparency' in source.info
        pixels = _without_stealth(source.convert('RGBA' if alpha else 'RGB'))
        orientation = source.getexif().get(274)
        if orientation:
            pixels.getexif()[274] = orientation
            pixels = ImageOps.exif_transpose(pixels)
        # Saving the original Pillow object may inherit EXIF, XMP, profiles and text.
        fresh = Image.new(pixels.mode, pixels.size)
        fresh.paste(pixels)
        out = io.BytesIO()
        fresh.save(out, format='PNG')
    data = out.getvalue()
    pos = 8
    while pos < len(data):
        check(data[pos+4:pos+8] in (b'IHDR', b'IDAT', b'IEND'), '副本仍有附加数据，已拒绝分享')
        pos += 12 + int.from_bytes(data[pos:pos+4], 'big')
    check(pos == len(data))
    return data


def encrypted(raw):
    from agentbridge import bridge_share
    check(raw.startswith(bridge_share.PNG), '加密分享需要带 ComfyUI 配方的 PNG')
    try:
        version = bridge_share.version(raw)
        if version:
            check(version in ('BS03', 'BS04'), '旧版分享图需从普通源文件重新导出')
            return raw
        inspector = metadata.inspector()
        prompt = inspector['read_png_text'](raw).get('prompt')
        check(prompt, '图片缺少 ComfyUI API 配方，无法加密分享')
        positive, reason = inspector['share_positive'](prompt, require_output=True)
        if reason:
            # BS03 requires a public label. Never publish inferred text from another branch.
            positive = 'BridgeShare · 仅配方（未公开提示词）'
        return bridge_share.encode(raw, positive)
    except (ValueError, TypeError, LookupError, AttributeError, OverflowError, RecursionError) as exc:
        raise CliError('bad_param', '无法加密分享', '请检查 PNG 格式、配方大小及敏感字段') from exc


def _item(path, scope):
    stat = folders._walk(path)
    check(folders._regular(stat))
    row = folders._row(scope, path.name, folders.version_for(stat), stat.st_size, stat.st_mtime)
    row['url'] = '/api/gallery/file?' + urlencode({k:row[k] for k in ('scope','relative','version')})
    return row


def _save(data, scope, ext):
    root = directory(scope)
    dest = root / (hashlib.sha256(data).hexdigest() + ext)
    if not dest.exists():
        with tempfile.NamedTemporaryFile(dir=root, suffix='.part', delete=False) as tmp:
            temp = Path(tmp.name)
            tmp.write(data)
        try:
            if not dest.exists():
                temp.rename(dest)
        finally:
            temp.unlink(missing_ok=True)
    row = _item(dest, scope)
    resolve(scope, dest.name, row['version'])
    return row


def listing(q):
    scope = q.get('scope', 'share')
    root = directory(scope)
    rows = []
    for path in root.iterdir():
        if not re.fullmatch(r'[a-f0-9]{64}\.(png|jpg|webp|bmp|gif)', path.name):
            continue
        try:
            rows.append(_item(path, scope))
        except (OSError, CliError):
            continue
    rows.sort(key=lambda r:r['mtime'], reverse=True)
    start = int(q.get('offset', '0')) if re.fullmatch(r'\d{1,7}', q.get('offset','0')) else 0
    return dict(items=rows[start:start+48], count=len(rows), directory=str(root))


def write(body):
    mode = body.get('mode', 'share')
    check(isinstance(mode, str) and mode in _BUCKETS, '分享模式无效')
    if not _SLOT.acquire(timeout=5):
        raise CliError('busy', '图片处理繁忙，请稍后再试')
    try:
        scope, rel, version = (body.get(k) for k in ('scope','relative','version'))
        check(all(isinstance(k,str) and 0 < len(k) <= 2048 for k in (scope,rel,version)))
        path = resolve(scope, rel, version)
        check(path.suffix.lower() in {*_TYPES.values(), '.jpeg'}, '请选择静态图片')
        limit = _LIMIT
        if mode == 'encrypted':
            from agentbridge import bridge_share
            limit = bridge_share.MAX_FILE
        with path.open('rb') as stream:
            check(folders.version_for(os.fstat(stream.fileno())) == version)
            raw = stream.read(limit + 1)
            check(folders.version_for(os.fstat(stream.fileno())) == version)
        check(len(raw) <= limit, f'原图超过 {limit // 1048576} MiB')
        data = encrypted(raw) if mode == 'encrypted' else clean(raw)
        return _save(data, mode, '.png')
    except ImportError:
        raise CliError('bad_param', '缺少图片分享组件', '请检查 Studio 安装文件') from None
    except (ValueError, OSError, SyntaxError, OverflowError):
        raise CliError('bad_param', '图片解码或副本写入失败', '请检查文件和分享目录的写入权限') from None
    finally:
        _SLOT.release()
