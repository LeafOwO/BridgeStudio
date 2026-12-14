"""HTTP adapters for gallery; the host owns access checks and legacy URLs."""
from __future__ import annotations

import hashlib
import os
import mimetypes
from pathlib import Path
import urllib.parse

from agentbridge import config, pathsafe
from agentbridge.services import gallery


def output_scope(root):
    return hashlib.sha256(os.path.normcase(str(root.resolve())).encode('utf-8')).hexdigest()[:24]


def api_images(web, q):
    limit = web.integer(q, "limit", 24, 1, 200)
    offset = web.integer(q, "offset", 0, 0, 10**6)
    root = config.output_dir()
    scope = output_scope(root)
    if not root.exists():
        return web.ok({"count": 0, "offset": offset, "limit": limit, "items": [], "root": str(root), "scope": scope})

    rows = web.media_rows(root)
    favorites = gallery.load_fav()
    exact = web.first(q, 'file')
    if exact:
        rows = [row for row in rows if row['rel'] == exact]
    query = web.first(q, 'q').strip().casefold()
    kind = web.first(q, 'kind')
    if query:
        rows = [row for row in rows if query in row['rel'].casefold()]
    if kind in ('video', 'image'):
        rows = [row for row in rows if (row['path'].suffix.lower() in web.video_ext) == (kind == 'video')]
    if web.first(q, 'fav') == '1':
        rows = [row for row in rows if str(row['path']) in favorites]
    items = []
    for row in rows[offset : offset + limit]:
        p: Path = row["path"]
        items.append(
            {
                "name": p.name,
                "path": str(p),
                "kind": "video" if p.suffix.lower() in web.video_ext else "image",
                "mtime": int(row["mtime"]),
                "size": row["size"],
                "relative": row["rel"], "scope": scope, "favorite": str(p) in favorites,
                "url": "/api/image?path=" + urllib.parse.quote(row["rel"]),
            }
        )
    return web.ok({"count": len(rows), "offset": offset, "limit": limit, "items": items, "root": str(root), "scope": scope})


def api_favorite(web, q, body):
    if 'scope' in body and body['scope'] != output_scope(config.output_dir()):
        return web.err('stale_root', '输出目录已更换，请刷新图库后重试。', status=409)
    result = gallery.set_favorite(str(body.get('file') or ''), body.get('enabled') is True)
    return web.ok({'favorite': result['fav']})


def api_image(web, q):
    rel = web.first(q, "path")
    if not rel:
        return web.err("bad_param", "缺少 path", status=404)
    root = config.output_dir()
    target = pathsafe.resolve_within(root, rel)
    if target is None or not target.is_file():
        return web.err("not_found", "文件不存在或不在输出目录内", status=404)
    if target.suffix.lower() not in web.media_ext:
        # 只放媒体文件：不给 .json/.md/.txt 之类借道（哪怕它们恰好在输出目录里）
        return web.err("not_found", "只允许读取图片 / 视频文件", status=404)
    mime = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
    return 200, {"Content-Type": mime, "Cache-Control": "max-age=60"}, web.file_payload(target, root)


HANDLERS = {
    'api_images': api_images,
    'api_favorite': api_favorite,
    'api_image': api_image,
}
