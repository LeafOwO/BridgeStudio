"""Studio API 2 · 群聊采集箱。注册阶段只建立内存对象和面板。"""
from agentbridge import plugins
from agentbridge.output import CliError
from .inbox import Inbox, _cap


def setup(ctx):
    box = Inbox(ctx.shared_limiter(2), ctx.state_dir('qqinbox'))
    ctx.register_retire(box.retire)
    ctx.register_static('/plugin/qqinbox', 'static')
    ctx.register_panel(dict(id='qqinbox', title='群聊采集箱 · AstrBot 版', icon='▤', url='/plugin/qqinbox/', order=27))

    def route(name, handler, fields=None):
        def local(query, body):
            if ctx.current_role() != 'admin' or not ctx.current_remote() or not ctx.is_loopback():
                raise CliError('forbidden', '群聊采集箱仅限本机管理员使用。')
            if set(query or ()) - {'t'} or not isinstance(body, dict) or set(body) - set(fields or ()):
                raise CliError('bad_param', '请检查请求字段。')
            return handler(body) if fields is not None else handler()
        local.local_browser_only = True
        ctx.register_route('GET' if fields is None else 'POST', '/api/qqinbox/' + name, local)

    def start(body):
        if not any(p['plugin'] == 'intake' for p in plugins.capability_providers('asset.inspect')):
            raise CliError('unavailable', '请安装或启用本版图片入库插件，再开启采集。')
        return box.start(body)

    def clear(body):
        if body.get('confirm') is not True:
            raise CliError('bad_param', '请确认清空全部待审项。')
        return box.discard(clear=True)

    def inspect(body):
        if set(body) == {'text'}:
            return _cap('inspect', dict(text=body['text'], manual=True))
        if set(body) == {'image_b64'}:
            return _cap('inspect', body)
        raise CliError('bad_param', '请提供一段文字或一张例图。')

    route('status', box.status)
    route('items', box.items)
    route('libraries', lambda: _cap('libraries', {}))
    route('filters', box.set_filters, {'blacklist', 'starred'})
    route('start', start, {'groups', 'secret', 'port'})
    route('stop', lambda body: box.stop(), set())
    route('detail', lambda body: box.detail(body.get('id')), {'id'})
    route('inspect', inspect, {'text', 'image_b64'})
    route('discard', lambda body: box.discard(body.get('id')), {'id'})
    route('clear', clear, {'confirm'})
    route('approve', box.approve, {'id', 'confirm', 'targets', 'positive', 'negative', 'groups', 'slug',
                                   'model', 'tags', 'media', 'keep_original', 'image_b64'})
