"""Queue commands, legacy status adapters and admin-only task operations."""

from agentbridge.services import queue


def setup(ctx):
    from .web_api import (
        HANDLERS, api_cancel_pending, api_queue_memory, api_queue_memory_detail, api_queue_rerun,
    )

    ctx.web_handlers = HANDLERS
    ctx.register_command(queue.register)
    ctx.register_route('POST', '/api/queue/cancel_pending', api_cancel_pending)
    ctx.register_route('GET', '/api/queue/memory', api_queue_memory)
    ctx.register_route('GET', '/api/queue/memory/detail', api_queue_memory_detail)
    ctx.register_route('POST', '/api/queue/memory/rerun', api_queue_rerun)
    add = ctx.register_capability
    add('queue.status', lambda p: queue.snapshot(), title='队列摘要', kind='inventory')
    add('queue.cancel', lambda p: queue.cancel(str(p.get('prompt_id') or '')),
        title='定向取消', kind='action', admin_only=True)
    payload = {'type': 'object', 'required': ['prompt_id'], 'additionalProperties': False,
               'properties': {'prompt_id': {'type': 'string', 'description': '完整 ComfyUI 任务 ID'}}}
    add('queue.detail', lambda p: queue.detail(queue.payload_id(p)),
        title='单任务详情', kind='inventory', admin_only=True, payload=payload,
        description='按完整 ID 查询实际提示、参数、模型、种子和 LoRA。仅投影已知字段，数值用字符串。')
    add('queue.cancel_pending', lambda p: queue.cancel_pending(queue.payload_id(p)),
        title='移除单条等待任务', kind='action', admin_only=True, payload=payload,
        description='仅在用户确认后调用。仅删除排队中的指定 ID，不中断执行；uncertain 时先刷新，不重试。')
