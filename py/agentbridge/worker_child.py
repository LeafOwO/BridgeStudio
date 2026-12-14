"""由 worker.py 以独立解释器启动。导入插件、setup、调用、投影均在这里发生。"""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys

if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agentbridge import config, plugins
from agentbridge.output import CliError
from agentbridge.worker import MAX_FRAME, encode


def load(init):
    root = Path(init['root'])
    config.load(init['config'])
    plugins._in_worker = True  # 禁止从 worker 再发现整套安装，尤其不能递归启动自己
    private = root / 'deps'
    if private.is_dir():
        if not private.resolve().is_relative_to(root):
            raise ValueError('deps 不能指向插件目录外')
        sys.path.insert(0, str(private))
    ctx = plugins.PluginContext(root.name, root, init['manifest'])
    plugins._setup_local(ctx, Path(init['entry']))
    if ctx._commands or ctx._hooks or ctx._panels or ctx._statics:
        raise ValueError('process 插件只支持 JSON 能力和路由')
    if not (ctx._capabilities or ctx._routes):
        raise ValueError('process 插件没有注册能力或路由')
    caps = [{k: v for k, v in cap.items() if k not in ('handler', 'public')} for cap in ctx._capabilities]
    routes = {(method, path): fn for method, path, fn in ctx._routes}
    return ctx, routes, dict(capabilities=caps, routes=list(routes))


def dispatch(ctx, routes, request):
    target = request['target']
    with plugins.request_context(request['role'], request['remote']):
        if isinstance(target, list):
            return plugins.call_route(routes[tuple(target)], request['payload'], request['body'])
        cap = next(c for c in ctx._capabilities if c['name'] == target)
        value = plugins._invoke(cap['handler'], request['payload'])
        return cap['public'](value) if cap['public'] else value


def main():
    # 复制原始管道后移走 fd 0/1，print、原生库日志和 input 不会占用协议通道。
    reader = os.fdopen(os.dup(0), 'rb')
    writer = os.fdopen(os.dup(1), 'wb')
    with open(os.devnull, 'rb') as empty:
        os.dup2(empty.fileno(), 0)
    os.dup2(2, 1)
    with reader, writer:
        try:
            ctx, routes, schema = load(json.loads(reader.readline(MAX_FRAME + 1)))
            ready = encode({'result': schema})
        except Exception as exc:
            writer.write(encode({'failure': f'{type(exc).__name__}: {exc}'[:400]}))
            return
        writer.write(ready)
        writer.flush()
        for line in iter(lambda: reader.readline(MAX_FRAME + 1), b''):
            try:
                try:
                    reply = {'result': dispatch(ctx, routes, json.loads(line))}
                except CliError as exc:
                    reply = {'error': dict(code=exc.code, message=exc.message, hint=exc.hint, data=exc.data)}
                frame = encode(reply)
            except Exception as exc:
                frame = encode({'failure': f'插件执行或结果编码失败：{type(exc).__name__}'})
            writer.write(frame)
            writer.flush()


if __name__ == '__main__':
    main()
