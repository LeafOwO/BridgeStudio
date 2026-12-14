"""Optional, same-origin annotation tools; no source plugin imports."""
from agentbridge.output import CliError
from .store import Store
from .translate import Translator


def setup(ctx):
    ctx.register_static('/plugin/annotations', 'static')
    ctx.register_panel(dict(id='annotations', title='收藏与标记', order=27, icon='★'))
    store = Store(ctx.state_dir('annotations'))
    translator = Translator(store, ctx.shared_limiter(2))

    def guard(fn, *, capability=False):
        def invoke(payload):
            role, remote = ctx.current_role(), ctx.current_remote()
            cli = capability and role is None and remote is None and ctx.can_write() and ctx.is_loopback()
            if not cli and not (role == 'admin' and remote and ctx.is_loopback()):
                raise CliError('forbidden', '请从本机管理员面板操作。')
            try:
                return fn(payload)
            except CliError:
                raise
            except (TypeError, ValueError, UnicodeError):
                raise CliError('bad_param', '请求格式不正确。') from None
            except Exception:
                raise CliError('annotation_error', '标记服务暂不可用，请检查本机设置。') from None
        return invoke

    def post(name, handler):
        def route(query, body):
            if not isinstance(body, dict):
                raise CliError('bad_param', '请提交 JSON 对象。')
            return handler(body)
        route.local_browser_only = True
        ctx.register_route('POST', '/api/annotations/' + name, route)

    settings = guard(translator.settings)

    def read_settings(query):
        return settings(None)
    read_settings.local_browser_only = True
    ctx.register_route('GET', '/api/annotations/settings', read_settings)
    post('settings', settings)
    for name, fn, title, kind in [
        ('query', store.query, '按键或条件查询收藏与标记', 'source'),
        ('update', store.update, '修改标记与独立收藏', 'sink'),
        ('translate', translator.translate, '翻译明确选定的文本', 'action'),
    ]:
        post(name, guard(fn))
        ctx.register_capability('annotations.' + name, guard(fn, capability=True), title=title,
                                kind=kind, admin_only=True, scope='local')
 
