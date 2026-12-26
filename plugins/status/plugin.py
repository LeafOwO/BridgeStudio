"""Status CLI, inventory and local-only ComfyUI launcher."""

from agentbridge.output import CliError, E_BAD_PARAM
from agentbridge.services import status as svc

from .launcher import Launcher


def setup(ctx):
    ctx.register_command(svc.register)
    ctx.register_capability("system.status", lambda p=None: svc.collect(bool((p or {}).get("full"))),
                            title="系统状态", kind="inventory")

    launcher = Launcher(ctx.config)

    def authorize(query):
        # CLI 的空来源也被框架视作回环，但这两个接口必须有本机 Web 会话。
        if ctx.current_role() != "admin" or not ctx.current_remote() or not ctx.is_loopback():
            raise CliError("forbidden", "仅本机管理员可访问 ComfyUI 启动器。")
        if set(query or ()) - {"t"}:  # t 由宿主验证，不传给启动器
            raise CliError(E_BAD_PARAM, "启动器不接受查询参数。")

    def get_launcher(query, body=None):
        authorize(query)
        if body:
            raise CliError(E_BAD_PARAM, "查询启动状态不接受请求体。")
        return launcher.status()

    def start_launcher(query, body):
        authorize(query)
        if body != {"action": "start"}:
            raise CliError(E_BAD_PARAM, '仅接受 {"action":"start"}。')
        return launcher.status(start=True)

    ctx.register_route("GET", "/api/status/launcher", get_launcher)
    ctx.register_route("POST", "/api/status/launcher", start_launcher)

    def logs(query, body):
        authorize(query)
        from agentbridge.services import comfy_log
        from agentbridge import config
        return comfy_log.read(config.state_dir('logs'), body)

    logs.local_browser_only = True
    ctx.register_route("POST", "/api/status/comfy-log", logs)

    def performance(query, body=None):
        authorize(query)
        from . import metrics
        return metrics.read()

    performance.local_browser_only = True
    ctx.register_route('GET', '/api/status/metrics', performance)

    def renderer(query, body):
        authorize(query)
        from agentbridge import config
        flag = config.state_dir('desktop') / 'cpu-only'
        if body:
            if set(body) != {'cpu'} or type(body['cpu']) is not bool:
                raise CliError(E_BAD_PARAM, '渲染模式无效')
            if body['cpu']:
                if not flag.exists():
                    with flag.open('xb'):
                        pass
            else:
                flag.unlink(missing_ok=True)
        return dict(cpu=flag.is_file())

    renderer.local_browser_only = True
    ctx.register_route('POST', '/api/status/renderer', renderer)
