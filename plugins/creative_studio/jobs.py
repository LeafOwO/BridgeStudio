"""Per-page run receipts. A durable claim always precedes the host submission."""
import json
import time
from pathlib import Path

from agentbridge import config, plugins, registry
from agentbridge.comfy import ComfyClient
from agentbridge.output import CliError
from .workspace import encode, ident, require, text, find_page, positive


class Jobs:
    def __init__(self, store):
        self.store = store

    @staticmethod
    def put(con, job):
        con.execute("UPDATE jobs SET data=? WHERE id=?", (encode(job), job['id']))

    def submit(self, p):
        token = ident(p.get('id'))
        require(p.get('confirm') is True, '尚未确认出图')
        with self.store.db() as con:
            old = con.execute("SELECT data FROM jobs WHERE id=?", (token,)).fetchone()
            if old:
                return json.loads(old[0])
            if p.get('retry'):
                row = con.execute('SELECT data FROM jobs WHERE id=?', (ident(p['retry']),)).fetchone()
                require(row, '未找到原任务')
                parent = json.loads(row[0])
                require(parent['status'] in ('error','failed') and not parent.get('retry_id'), '该任务不能重复提交')
                parent['retry_id'] = token
                self.put(con, parent)
                p = parent
                rev, doc = self.store.read(con, parent['rev'])
            else:
                rev, doc = self.store.read(con)
            require(rev == p.get('rev'), '工程已变化，重新确认后再提交', 'conflict')
            s, page = find_page(doc, ident(p.get('page')))
            wf = text(p.get('workflow'), 256)
            spec = registry.get(wf)
            params = p.get('params')
            require(isinstance(params, dict) and len(encode(params)) < 250000)
            active = {f['key'] for f in spec['fields'] if not f.get('hidden') and
                      registry.field_active(f, registry.variant_id(spec, params))}
            slot = spec.get('prompt_slot')
            require(slot in active, "当前工作流没有可写的正向提示词")
            value = text(p.get('layout') or p.get('prompt') or positive(s, page), 100000)
            require(value.strip(), '提示词为空')
            if p.get('layout'):
                params.pop('__studio_words', None)
                require(isinstance(json.loads(value), dict) and not params.get('quality_prefix'),
                        '请先清空外部质量前缀，避免破坏布局 JSON')
            params[slot] = value
            if 'negative' in active and page.get('negative'):
                params['negative'] = page['negative']
            if 'negative' not in active:
                params.pop('negative', None)
            job = dict(id=token, page=page['id'], title=page['title'], series=s['title'], rev=rev,
                       workflow=wf, params=params, text=value, prompt=p.get('prompt'), layout=p.get('layout'),
                       stamp=int(time.time()), status="uncertain", outputs=[])
            con.execute("INSERT INTO jobs VALUES(?,?,?,?)", (token,page['id'],job['stamp'],encode(job)))
        try:
            result = plugins.call_capability('run.submit', dict(workflow=wf, params=params), plugin='run')['result']
            job.update(prompt_id=ident(result.get('prompt_id')), status='queued')
        except CliError as exc:
            if exc.code in ('bad_param','workflow_invalid','workflow_not_found','capability_not_found',
                            'forbidden','workflow_validation_failed','validation_failed'):
                job.update(status='failed', code=exc.code)
        except Exception:
            pass
        with self.store.db() as con:
            self.put(con, job)
        return job

    def list(self, p):
        with self.store.db() as con:
            items = [json.loads(x[0]) for x in con.execute(
                "SELECT data FROM jobs ORDER BY rowid DESC LIMIT 100 OFFSET ?",
                (max(0, int(p.get('offset', 0))),))]
        return dict(items=items)

    def refresh(self, p):
        with self.store.db() as con:
            row = con.execute("SELECT data FROM jobs WHERE id=?", (ident(p.get('id')),)).fetchone()
            require(row, '任务不存在')
            job = json.loads(row[0])
        pid = job.get('prompt_id')
        require(pid, '回执未知，请在任务中心核对')
        client = ComfyClient(timeout=6)
        record = client.history(pid)
        raw = (record.get('status') or {}).get('status_str')
        if raw not in ('success','completed','error','cancelled'):
            return job
        job['status'] = ('done' if raw in ('success','completed') else
                         'cancelled' if raw == 'cancelled' else client.history_status(record)[0])
        if job['status'] == 'done':
            job['outputs'] = []
            for item in client.extract_outputs(record, discover_files=False, include_preview=False):
                if not item.get('path'):
                    continue
                try:
                    job['outputs'].append(Path(item['path']).resolve().relative_to(
                        config.output_dir().resolve()).as_posix())
                except ValueError:
                    continue
        with self.store.db() as con:
            latest = json.loads(con.execute("SELECT data FROM jobs WHERE id=?", (job['id'],)).fetchone()[0])
            if latest.get('retry_id'):
                job['retry_id'] = latest['retry_id']
            self.put(con, job)
        return job
