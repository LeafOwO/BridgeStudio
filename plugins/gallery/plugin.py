"""Delete this directory and the command disappears; the rest of the framework is unaffected."""

from pathlib import Path
from agentbridge import config
from agentbridge.services import gallery as svc
from agentbridge.output import CliError


def _list(p):
    from .web_api import output_scope
    count, offset = p.get('limit', 24), p.get('offset', 0)
    query, fav = p.get('query', ''), p.get('favorite', False)
    if (type(count) is not int or not 1 <= count <= 200 or type(offset) is not int or
            not 0 <= offset <= 1000000 or not isinstance(query, str) or len(query) > 256 or type(fav) is not bool):
        raise CliError('bad_param', '请检查分页和筛选条件')
    root = config.output_dir()
    rows = svc._scan(root, count + 1, offset, query, fav) if root.is_dir() else []
    items = []
    for row in rows[:count]:
        relative = (Path(row['subfolder']) / row['filename']).as_posix()
        item = {key: row.get(key) for key in ('filename', 'kind', 'size', 'mtime', 'w', 'h')}
        items.append(dict(item, relative=relative, favorite=row['fav']))
    return {'scope': output_scope(root), 'items': items, 'more': len(rows) > count, 'offset': offset}


def _favorite(p):
    enabled, file = p.get('enabled'), p.get('file')
    if type(enabled) is not bool or not isinstance(file, str) or not file or Path(file).anchor:
        raise CliError('bad_param', '需提供相对文件名和收藏开关')
    return {'favorite': svc.set_favorite(file, enabled)['fav']}


def setup(ctx):
    from .web_api import HANDLERS
    from .shelf import register
    from . import extra
    register(ctx)
    extra.register(ctx)
    ctx.web_handlers = HANDLERS
    ctx.register_command(svc.register)
    add = ctx.register_capability

    add('gallery.list', _list, title='筛选输出作品', kind='source', admin_only=True, scope='local')
    add('gallery.favorite', _favorite, title='设置输出作品收藏', kind='action', admin_only=True, scope='local')
    add("image.latest", lambda p=None: svc.recent(int((p or {}).get("limit") or 12)),
        title="最近输出", kind="source", admin_only=True)
