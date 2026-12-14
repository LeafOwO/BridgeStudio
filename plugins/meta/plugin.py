"""Delete this directory and the command disappears; the rest of the framework is unaffected."""

from agentbridge.services import meta as svc


def setup(ctx):
    ctx.register_command(svc.register)
    add = ctx.register_capability
    ctx.register_route('POST', '/api/meta/restart-worker', restart_worker)
    from agentbridge import plugins

    add("system.plugins", lambda p=None: {"plugins": plugins.summary()},
        title="插件列表", kind="inventory")
    add("system.config", lambda p=None: svc.public_config(),
        title="配置（脱敏）", kind="inventory", admin_only=True)


def restart_worker(query, body):
    from agentbridge import plugins
    from agentbridge.output import CliError

    if plugins.current_role() != 'admin' or not plugins.is_loopback(plugins.current_remote()):
        raise CliError('forbidden', '仅本机管理员可重置插件进程。')
    pid = str(body.get('plugin') or '')
    plugins.restart_worker(pid)
    return {'plugin': pid, 'reset': True}
