"""工作台的查询与预检；Web、CLI、能力总线共用，结果不含 graph。"""
from __future__ import annotations

import json
from pathlib import Path

from .. import config, plugins, registry
from ..comfy import ComfyClient
from ..output import CliError, emit_ok
from . import gallery, queue, run_api, workflow


def schema(payload):
    spec = registry.get(str(payload.get('workflow') or ''))
    include = ('key', 'label', 'type', 'min', 'max', 'step', 'required', 'options')
    fields = [{k: field[k] for k in include if k in field} for field in spec.get('fields', [])]
    return {'workflow': spec['id'], 'prompt_slot': spec.get('prompt_slot'), 'fields': fields}


def check(payload):
    wf = str(payload.get('workflow') or '')
    prepared = run_api.prepare_submission(wf, payload.get('params', {}), dry_run=True,
                                          remote=plugins.current_remote())
    graph = prepared['graph']
    classes = sorted({n['class_type'] for n in graph.values() if isinstance(n, dict) and n.get('class_type')})
    report = workflow.validate_graph(graph, ComfyClient(timeout=10).object_info_for(classes))
    # 白名单投影：上游错误可附带输入值，界面只需要定位信息。
    for group in ('errors', 'warnings'):
        report[group] = [{k: row[k] for k in ('node', 'class_type', 'code', 'input', 'field') if k in row}
                         for row in report.get(group, [])]
    return dict(report, workflow=wf, submitted=False)


def history(payload):
    try:
        limit = min(100, max(1, int(payload.get('limit', 20))))
    except (TypeError, ValueError):
        raise CliError('bad_param', 'limit 应为 1 至 100 的整数')
    client = ComfyClient(timeout=10)
    data = client.history_all(limit)
    items = []
    for pid, task in reversed(list(data.items())[-limit:]):
        status, _ = client.history_status(task)
        outputs = []
        for o in client.extract_outputs(task, discover_files=False, include_preview=False):
            if o.get('path') and o.get('kind') in ('image', 'video'):
                try:
                    relative = Path(o['path']).relative_to(config.output_dir()).as_posix()
                except ValueError:
                    continue
                outputs.append({'kind': o['kind'], 'file': relative})
        items.append({'prompt_id': pid, 'status': status, 'outputs': outputs})
    return {'items': items}


def reference(payload):
    """输出转为 ComfyUI input 引用，不改源文件。"""
    path = gallery._resolve(str(payload.get('file') or ''))
    if not path.is_file() or path.suffix.lower() not in ('.png', '.jpg', '.jpeg', '.webp'):
        raise CliError('bad_param', '请选择 PNG、JPEG 或 WebP 图片')
    uploaded = ComfyClient(timeout=30).upload_image(path, overwrite=False)
    return {'ref': uploaded['ref']}


def overview(payload):
    rows = registry.load_all()
    return {'default': config.load().get('default_workflow', ''),
            'workflows': [{'id': k, 'name': v.get('name', k), 'fields': len(v.get('fields', []))}
                          for k, v in rows.items()],
            'panels': [x['id'] for x in plugins.panels()],
            'plugins': [p.plugin_id for p in plugins.discover()],
            'invalid_workflows': len(registry.load_errors()), 'plugin_errors': len(plugins.errors())}


OPERATIONS = {
    'overview': (overview, '工作流与面板概览'),
    'schema': (schema, '字段及可选项，不返回默认正文'),
    'check': (check, '校验工作流与参数，不上传、不排队'),
    'history': (history, '近期执行结果与输出文件引用'),
    'reference': (reference, '将输出图上传为参考图'),
    'queue': (lambda _: queue.snapshot(), '当前队列摘要'),
    'cancel': (lambda p: queue.cancel(str(p.get('prompt_id') or '')), '取消指定任务'),
}


def execute(args):
    payload = vars(args).copy()
    if payload.get('params_file'):
        try:
            payload['params'] = json.loads(Path(args.params_file).read_text(encoding='utf-8-sig'))
        except (OSError, ValueError) as exc:
            raise CliError('bad_param', '无法读取参数 JSON') from exc
    data = OPERATIONS[args.operation][0](payload)
    emit_ok(data, as_json=not args.human, human=json.dumps(data, ensure_ascii=False, indent=2))
    return 1 if data.get('valid') is False else 0


def register(sub, root):
    commands = sub.add_parser('studio', help='创作工作台').add_subparsers(dest='operation', required=True)
    for name, (_, title) in OPERATIONS.items():
        cmd = commands.add_parser(name, help=title)
        if name in ('schema', 'check'):
            cmd.add_argument('workflow')
        if name == 'check':
            cmd.add_argument('--params-file')
        if name == 'history':
            cmd.add_argument('--limit', type=int, default=20)
        if name == 'reference':
            cmd.add_argument('file', help='输出目录中的相对文件名')
        if name == 'cancel':
            cmd.add_argument('prompt_id')
        cmd.set_defaults(handler=execute)
