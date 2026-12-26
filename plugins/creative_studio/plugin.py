"""Creative Studio. The browser owns review and model authorization."""
from agentbridge.output import CliError
from .assistant import Assistant
from .workspace import Store, require
from .jobs import Jobs
from . import vision


def setup(ctx):
    store = Store(ctx.state_dir('creative_studio'))
    ai = Assistant(store)
    jobs = Jobs(store)
    ctx.register_retire(ai.retire)
    ctx.register_static('/plugin/creative_studio', 'static')
    ctx.register_panel(dict(id='creative_studio', title='创作中心', icon='✎', order=12))

    def register(name, fn):
        def handle(query, body):
            require(ctx.is_loopback() and ctx.current_role() == "admin" and ctx.can_write(),
                    '仅限本机管理员操作', 'forbidden')
            require(isinstance(body, dict))
            try:
                return fn(body)
            except CliError:
                raise
            except (ValueError, KeyError, AttributeError, IndexError, TypeError, OverflowError):
                raise CliError('bad_param', '内容格式不符合要求，请检查输入') from None
            except Exception:
                raise CliError('unavailable', '工坊操作未完成，请检查本地存储、模型或连接') from None
        handle.local_browser_only = True
        handle.no_store = True
        ctx.register_route('POST', '/api/creative_studio/' + name, handle)

    for name, fn in {
        'state':store.state, 'save':store.save, 'history':store.history, 'dismiss':store.dismiss,
        'settings':ai.settings, 'configure':ai.configure, 'start':ai.start, 'poll':ai.poll,
        'submit':jobs.submit, 'jobs':jobs.list, 'refresh':jobs.refresh,
        'models':lambda p:vision.models(store.base), 'inspect':lambda p:vision.inspect(store.base,p)
    }.items():
        register(name, fn)
    for name, fn, title in [('catalog',store.catalog,'列出工坊页面'),
                             ('page',store.page,'读取指定页文稿'),('suggest',store.suggest,'提交待确认的段落修订')]:
        ctx.register_capability('creative.'+name, fn, title=title, scope='local', admin_only=True,
                                kind='sink' if name == 'suggest' else 'inventory')
