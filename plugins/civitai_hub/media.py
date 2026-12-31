"""Anonymous, fixed-CDN still previews. No source bytes or metadata leave this module."""
from __future__ import annotations

import http.client
import io
import re
import ssl
import time

from . import client
from .client import ClientError

_HOST = 'image.civitai.com'
_ORIGIN = 'https://' + _HOST
_MAX_BYTES = 8 * 1024 * 1024
_MAX_PIXELS = 16_000_000
_FORMATS = {'image/jpeg': 'JPEG', 'image/png': 'PNG', 'image/webp': 'WEBP'}


def valid_url(url):
    # Accept only a literal CDN authority and simple asset/transform path components.
    # Never decode or rewrite escaped separators, userinfo, ports, queries or fragments.
    if not isinstance(url, str) or len(url) > 2048 or not url.startswith(_ORIGIN + '/'):
        return False
    path = url[len(_ORIGIN):]
    if not re.fullmatch(r'(?:/[A-Za-z0-9_-][A-Za-z0-9_.,=~-]*)+', path):
        return False
    name = path.rsplit('/', 1)[1].lower()
    return '.' not in name or name.endswith(('.png', '.jpg', '.jpeg', '.webp'))


def suitable(row):
    # Older public rows may omit the rating; never override an explicit restrictive flag.
    rating = row.get('nsfw', False)
    if row.get('type', 'image') != 'image' or (rating is not False and rating != 'None'):
        return False
    level = row.get('nsfwLevel', 'None')
    return ((type(level) is int and level in (0, 1)) or
            (isinstance(level, str) and level.casefold() in ('none', 'sfw', 'pg', '0', '1')))


def _download(path, deadline, host=_HOST):
    headers = {'Accept': ', '.join(_FORMATS), 'Accept-Encoding': 'identity'}
    with client._https(host, path, headers, deadline) as (status, h, chunks):
        # The image service can return an object reference rather than image bytes.
        # Consume only its fixed public object ID; never fetch an arbitrary Location.
        if status == 301 and host == _HOST:
            ref = re.fullmatch(r'https://blobs-b2\.civitai\.com/file/blobs-managed-public/([A-Za-z0-9]{26})',
                               h.get('Location', ''))
            if ref:
                return _download('/file/blobs-managed-public/' + ref[1], deadline, 'blobs-b2.civitai.com')
        if 300 <= status < 400:
            raise ClientError('redirect', status)
        if 500 <= status < 600:
            raise ClientError('server', status)
        if status != 200:
            raise ClientError({401: 'unauthorized', 403: 'forbidden', 404: 'missing',
                               429: 'rate_limited'}.get(status, 'http'), status)
        fmt = _FORMATS.get(h.get('Content-Type', '').split(';')[0].strip().lower())
        if not fmt or h.get('Content-Encoding', 'identity').lower() != 'identity':
            raise ClientError('format')
        length = h.get('Content-Length')
        if length is not None:
            if not re.fullmatch('[0-9]+', length):
                raise ClientError('format')
            if len(length) > 12 or int(length) > _MAX_BYTES:
                raise ClientError('too_large')
        raw = bytearray()
        for chunk in chunks:
            client._remaining(deadline)
            if len(raw) + len(chunk) > _MAX_BYTES:
                raise ClientError('too_large')
            raw.extend(chunk)
        if not raw or (length is not None and len(raw) != int(length)):
            raise ClientError('format')
        return raw, fmt


def _thumbnail(raw, fmt, edge=160):
    try:
        from PIL import Image
    except ImportError:
        raise ClientError('unavailable') from None
    try:
        with Image.open(io.BytesIO(raw), formats=(fmt,)) as image:
            if image.width * image.height > _MAX_PIXELS:
                raise ClientError('too_large')
            if image.format != fmt or getattr(image, 'n_frames', 1) != 1:
                raise ClientError('format')
            image.load()
            image.thumbnail((edge, edge), Image.Resampling.LANCZOS)
            # A fresh image, not a copy of info (EXIF, ICC, XMP, prompt, comments).
            pixels = image.convert('RGBA')
            with Image.frombytes('RGBA', pixels.size, pixels.tobytes()) as clean:
                out = io.BytesIO()
                clean.save(out, 'WEBP', quality=75, method=4)
                return out.getvalue()
    except ClientError:
        raise
    except (Image.DecompressionBombError, Image.DecompressionBombWarning):
        raise ClientError('too_large') from None
    except Exception:
        # Pillow plugins use different exception types for invalid containers and codecs.
        raise ClientError('format') from None


def preview(url: str, *, edge=160) -> bytes:
    """Recheck a ticket's URL; never follow Location or retry another origin."""
    if not valid_url(url):
        raise ClientError('bad_param')
    deadline = time.monotonic() + 12
    try:
        raw, fmt = _download(url[len(_ORIGIN):], deadline)
        client._remaining(deadline)
        result = _thumbnail(raw, fmt, edge)
        client._remaining(deadline)
        return result
    except ssl.SSLError:
        raise ClientError('tls') from None
    except OSError:
        raise ClientError('network') from None
    except (ValueError, http.client.HTTPException):
        raise ClientError('format') from None
