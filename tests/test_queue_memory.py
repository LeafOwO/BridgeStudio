"""Offline tests for the task-memory cache and queue rerun service."""
from __future__ import annotations

import importlib.util
import json
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'py'))
from agentbridge import comfy, config, plugins
from agentbridge.output import CliError
from agentbridge.services import queue_memory


def graph(text='positive prompt', seed=7):
    return {
        '1': {'class_type': 'CLIPTextEncode', 'inputs': {'text': text}},
        '2': {'class_type': 'KSampler', 'inputs': {'seed': seed, 'steps': 20, 'positive': ['1', 0]}},
    }


def hist_success():
    return {
        'prompt': [0, 'pid', {}, {}],
        'status': {'status_str': 'success'},
        'outputs': {'9': {'images': [{'filename': 'out.png', 'subfolder': 'sub', 'type': 'output'}]}},
    }


def hist_error(interrupted=False):
    msgs = [['execution_interrupted', {}]] if interrupted else [['execution_error', {'exception_message': 'boom'}]]
    return {'prompt': [0, 'pid', {}, {}], 'status': {'status_str': 'error', 'messages': msgs}}


class FakeClient:
    def __init__(self, queue_data=None, histories=None):
        self.queue_data = queue_data if queue_data is not None else {'queue_running': [], 'queue_pending': []}
        self.histories = histories or {}
        self.queue_error = None
        self.history_errors = {}
        self.submitted = []
        self.counter = 0
        self.fail_submit = None
        self.closed = False

    def queue(self):
        if self.queue_error is not None:
            raise self.queue_error
        return self.queue_data

    def history(self, pid):
        if pid in self.history_errors:
            raise self.history_errors[pid]
        return self.histories.get(pid, {})

    def history_status(self, hist):
        status = hist.get('status') or {}
        raw = str(status.get('status_str') or 'success')
        if raw == 'error':
            msgs = status.get('messages') or []
            if any(isinstance(m, (list, tuple)) and m and m[0] == 'execution_interrupted' for m in msgs):
                return 'cancelled', 'interrupted'
            return 'error', 'boom'
        return 'success', ''

    def extract_outputs(self, hist, **kwargs):
        rows = []
        for node in (hist.get('outputs') or {}).values():
            if not isinstance(node, dict):
                continue
            for item in node.get('images') or []:
                if isinstance(item, dict):
                    rows.append({'kind': 'image', 'filename': item.get('filename'),
                                 'subfolder': item.get('subfolder', ''), 'type': 'output'})
        return rows

    def submit(self, prompt, extra_data=None, *, remember=True):
        self.submitted.append({'prompt': prompt, 'remember': remember})
        if self.fail_submit:
            if isinstance(self.fail_submit, list):
                exc = self.fail_submit.pop(0)
            else:
                exc = self.fail_submit
            if exc is not None:
                raise exc
        self.counter += 1
        pid = f'rerun-{self.counter}'
        self.queue_data.setdefault('queue_pending', []).append([90 + self.counter, pid, prompt, {}])
        return pid

    def close(self):
        self.closed = True


class MemoryTests(unittest.TestCase):
    def setUp(self):
        queue_memory.stop()
        self.tmp = tempfile.TemporaryDirectory(dir=ROOT / 'tests', prefix='qm-')
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        for target, value in ((queue_memory, 'enabled'),):
            p = patch.object(target, value, return_value=True)
            p.start()
            self.addCleanup(p.stop)
        p = patch.object(queue_memory, 'cache_dir', return_value=self.dir)
        p.start()
        self.addCleanup(p.stop)
        queue_memory.clear_cache()
        self.addCleanup(queue_memory.stop)

    def record(self, pid, text='hello', source='framework'):
        self.assertTrue(queue_memory.record_submission(pid, graph(text), source=source))

    def tasks(self):
        return queue_memory._load_tasks()

    def test_record_limit_eviction_clear_and_disabled(self):
        for i in range(105):
            self.record(f'p{i:03d}', f'prompt {i}')
        tasks = self.tasks()
        self.assertEqual(len(tasks), 100)
        self.assertEqual(tasks[0]['prompt_id'], 'p005')
        self.assertEqual(tasks[-1]['prompt_id'], 'p104')
        self.assertTrue((self.dir / 'tasks.json').is_file())
        self.assertIn('prompt 104', tasks[-1]['preview'])
        self.assertEqual(tasks[-1]['prompt']['1']['inputs']['text'], 'prompt 104')
        queue_memory.clear_cache()
        self.assertEqual(self.tasks(), [])
        self.assertFalse((self.dir / 'tasks.json').exists())
        with patch.object(queue_memory, 'enabled', return_value=False):
            self.assertFalse(queue_memory.record_submission('off-1', graph()))
            self.assertEqual(queue_memory.list_state()['enabled'], False)

    def test_poll_captures_frontend_and_marks_done_error_lost(self):
        client = FakeClient({
            'queue_running': [[0, 'live-1', graph('one'), {}]],
            'queue_pending': [[1, 'front-1', graph('two'), {'client_id': 'someone-else'}]],
        })
        info = queue_memory.poll_once(client)
        self.assertTrue(info['comfy_up'])
        self.assertEqual(info['added'], 2)
        by_id = {t['prompt_id']: t for t in self.tasks()}
        self.assertEqual(by_id['live-1']['status'], 'running')
        self.assertEqual(by_id['front-1']['status'], 'queued')
        self.assertEqual(by_id['live-1']['source'], 'comfyui')
        self.assertEqual(by_id['live-1']['prompt']['1']['inputs']['text'], 'one')
        self.assertEqual(by_id['front-1']['preview'], 'two')
        client.queue_data = {'queue_running': [], 'queue_pending': [
            [2, 'fw-1', graph('three'), {'client_id': comfy.bridge_client_id()}]]}
        queue_memory.poll_once(client)
        self.assertEqual({t['prompt_id']: t for t in self.tasks()}['fw-1']['source'], 'framework')
        client.queue_data = {'queue_running': [], 'queue_pending': []}
        client.histories = {'live-1': hist_success(), 'front-1': hist_error(), 'fw-1': hist_success()}
        queue_memory.poll_once(client)
        by_id = {t['prompt_id']: t for t in self.tasks()}
        self.assertEqual(by_id['live-1']['status'], 'done')
        self.assertEqual(by_id['front-1']['status'], 'error')
        self.assertIn('boom', by_id['front-1']['error'])
        self.assertEqual(by_id['fw-1']['status'], 'done')
        self.assertEqual(by_id['live-1']['outputs'][0]['filename'], 'out.png')
        self.assertEqual(by_id['live-1']['output_count'], 1)
        self.assertEqual(by_id['live-1']['prompt']['1']['inputs']['text'], 'one')
        self.record('fw-queued', 'four')
        empty = {'queue_running': [], 'queue_pending': []}
        client.queue_data = empty
        client.histories = {}
        queue_memory.poll_once(client)
        self.assertEqual({t['prompt_id']: t for t in self.tasks()}['fw-queued']['status'], 'queued')
        queue_memory.poll_once(client)
        lost = {t['prompt_id']: t for t in self.tasks()}['fw-queued']
        self.assertEqual(lost['status'], 'lost')
        self.assertIn('lost_at', lost)
        self.assertEqual(lost['prompt']['2']['inputs']['seed'], 7)

    def test_poll_unavailable_keeps_records_and_rerun_requires_comfy(self):
        self.record('keep-1')
        client = FakeClient()
        client.queue_error = CliError('comfy_down', 'down')
        info = queue_memory.poll_once(client)
        self.assertFalse(info['comfy_up'])
        task = self.tasks()[0]
        self.assertEqual((task['prompt_id'], task['status']), ('keep-1', 'queued'))
        with patch.object(comfy, 'ComfyClient', lambda *a, **k: client):
            with self.assertRaises(CliError) as err:
                queue_memory.rerun_unfinished()
        self.assertEqual(err.exception.code, 'comfy_down')
        self.assertEqual(self.tasks()[0]['status'], 'queued')

    def test_rerun_unfinished_resubmits_only_lost_in_original_order(self):
        for pid, text in (('active-1', 'active'), ('lost-1', 'lost one'),
                          ('lost-2', 'lost two'), ('done-1', 'done'),
                          ('cancelled-1', 'cancelled'), ('error-1', 'error'),
                          ('hist-done-1', 'hist done')):
            self.record(pid, text)
        client = FakeClient({'queue_running': [[0, 'active-1', graph('active'), {}]], 'queue_pending': []})
        client.histories = {'done-1': hist_success(), 'hist-done-1': hist_success(),
                            'cancelled-1': hist_error(True), 'error-1': hist_error()}
        queue_memory.poll_once(client)
        queue_memory.poll_once(client)
        by_id = {t['prompt_id']: t for t in self.tasks()}
        self.assertEqual(by_id['active-1']['status'], 'running')
        self.assertEqual(by_id['lost-1']['status'], 'lost')
        self.assertEqual(by_id['lost-2']['status'], 'lost')
        self.assertEqual(by_id['done-1']['status'], 'done')
        self.assertEqual(by_id['cancelled-1']['status'], 'cancelled')
        self.assertEqual(by_id['error-1']['status'], 'error')
        self.assertEqual(by_id['hist-done-1']['status'], 'done')
        rerun_client = FakeClient({'queue_running': [[0, 'active-1', graph('active'), {}]], 'queue_pending': []})
        with patch.object(comfy, 'ComfyClient', lambda *a, **k: rerun_client):
            result = queue_memory.rerun_unfinished()
        self.assertEqual(len(result['reran']), 2)
        self.assertEqual(result['skipped'], 5)
        self.assertEqual(result['failed'], [])
        self.assertEqual(result['unfinished'], 3)
        self.assertEqual([row['remember'] for row in rerun_client.submitted], [False, False])
        self.assertEqual([row['prompt']['1']['inputs']['text'] for row in rerun_client.submitted],
                         ['lost one', 'lost two'])
        self.assertTrue(rerun_client.closed)
        by_id = {t['prompt_id']: t for t in self.tasks()}
        self.assertNotIn('lost-1', by_id)
        first = by_id['rerun-1']
        self.assertEqual((first['status'], first['run_count'], first['previous_prompt_ids']),
                        ('queued', 2, ['lost-1']))
        self.assertEqual(first['outputs'], [])
        self.assertNotIn('lost_at', first)
        self.assertEqual(by_id['rerun-2']['previous_prompt_ids'], ['lost-2'])

    def test_rerun_partial_failure_and_single_task_validation(self):
        self.record('fail-a', 'first')
        self.record('fail-b', 'second')
        empty = FakeClient()
        queue_memory.poll_once(empty)
        queue_memory.poll_once(empty)
        self.assertEqual([t['status'] for t in self.tasks()], ['lost', 'lost'])
        client = FakeClient()
        client.fail_submit = [CliError('comfy_http_error', 'ComfyUI /prompt 返回 400'), None]
        with patch.object(comfy, 'ComfyClient', lambda *a, **k: client):
            result = queue_memory.rerun_unfinished()
        self.assertEqual(len(result['reran']), 1)
        self.assertEqual(len(result['failed']), 1)
        self.assertEqual(result['failed'][0]['prompt_id'], 'fail-a')
        by_id = {t['prompt_id']: t for t in self.tasks()}
        self.assertEqual(by_id['fail-a']['status'], 'lost')
        self.assertEqual(by_id['rerun-1']['previous_prompt_ids'], ['fail-b'])
        self.record('solo-1', 'solo')
        client2 = FakeClient()
        client2.histories = {'solo-1': {}}
        queue_memory.poll_once(client2)
        queue_memory.poll_once(client2)
        self.assertEqual({t['prompt_id']: t for t in self.tasks()}['solo-1']['status'], 'lost')
        with patch.object(comfy, 'ComfyClient', lambda *a, **k: client2):
            single = queue_memory.rerun_unfinished('solo-1')
            self.assertEqual(len(single['reran']), 1)
            self.assertEqual(len(client2.submitted), 1)
            with self.assertRaises(CliError) as err:
                queue_memory.rerun_unfinished('missing-1')
            self.assertEqual(err.exception.code, 'not_found')
            with self.assertRaises(CliError) as err:
                queue_memory.rerun_unfinished('../bad')
            self.assertEqual(err.exception.code, 'bad_param')

    def test_mark_cancelled_updates_state_and_terminal_is_skipped(self):
        self.record('cancel-1', 'cancel')
        self.assertTrue(queue_memory.mark_cancelled('cancel-1'))
        task = self.tasks()[0]
        self.assertEqual((task['status'], task['error']), ('cancelled', '任务已取消'))
        self.assertFalse(queue_memory.mark_cancelled('not-recorded'))
        item = queue_memory.list_state()['items'][0]
        self.assertFalse(item['can_rerun'])
        client = FakeClient()
        with patch.object(comfy, 'ComfyClient', lambda *a, **k: client):
            result = queue_memory.rerun_unfinished('cancel-1')
        self.assertEqual((len(result['reran']), result['skipped']), (0, 1))
        self.assertEqual(client.submitted, [])

    def test_comfy_submit_hook_records_and_remember_false(self):
        class Transport:
            ConnectionError = ConnectionError
            Timeout = TimeoutError
            def __init__(self):
                self.writes = []

            def Session(self):
                return self

            def post(self, url, *, json=None, timeout=None, **kwargs):
                self.writes.append((url, json))
                pid = 'sub-1' if len(self.writes) == 1 else 'sub-2'
                return types.SimpleNamespace(status_code=200, content=True, json=lambda: {'prompt_id': pid})

            def get(self, *args, **kwargs):
                raise AssertionError('unexpected get')

        transport = Transport()
        with patch.object(comfy, '_rq', return_value=transport), patch.object(
                config, 'load', return_value={'comfy_url': 'http://127.0.0.1:8188'}):
            client = comfy.ComfyClient()
            self.assertEqual(client.submit(graph('hook')), 'sub-1')
            tasks = self.tasks()
            self.assertEqual(len(tasks), 1)
            self.assertEqual(tasks[0]['prompt_id'], 'sub-1')
            self.assertEqual(tasks[0]['source'], 'framework')
            self.assertEqual(tasks[0]['prompt']['1']['inputs']['text'], 'hook')
            self.assertEqual(client.submit(graph('skip'), remember=False), 'sub-2')
            self.assertEqual(len(self.tasks()), 1)

    def test_http_adapters_validate_admin_and_shapes(self):
        root = ROOT / 'plugins' / 'queue'
        spec = importlib.util.spec_from_file_location('_queue_memory_web_api_test', root / 'web_api.py')
        api = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(api)
        self.record('api-1', 'api prompt')
        for role in ('viewer', None):
            with plugins.request_context(role):
                for call in (lambda: api.api_queue_memory({}, None),
                             lambda: api.api_queue_memory_detail({'id': ['api-1']}, None),
                             lambda: api.api_queue_rerun({}, {})):
                    with self.assertRaises(CliError) as err:
                        call()
                    self.assertEqual(err.exception.code, 'forbidden')
        with plugins.request_context('admin'):
            state = api.api_queue_memory({}, None)
            self.assertEqual((state['enabled'], state['count'], state['unfinished']), (True, 1, 1))
            self.assertNotIn('prompt', state['items'][0])
            self.assertEqual(state['items'][0]['preview'], 'api prompt')
            detail = api.api_queue_memory_detail({'id': ['api-1']}, None)
            self.assertEqual((detail['prompt_id'], detail['source']), ('api-1', 'memory'))
            self.assertEqual(detail['summary']['positive'][0]['values']['text'], 'api prompt')
            for query in ({'id': []}, {'id': ['a', 'b']}, {'x': ['1']}):
                with self.assertRaises(CliError) as err:
                    api.api_queue_memory_detail(query, None)
                self.assertEqual(err.exception.code, 'bad_param')
            for query, body in (({'x': '1'}, {}), ({}, {'other': 1}), ({}, {'prompt_id': 1}),
                                ({}, {'prompt_id': '../bad'}), ({}, [])):
                with self.assertRaises(CliError) as err:
                    api.api_queue_rerun(query, body)
                self.assertEqual(err.exception.code, 'bad_param')
            with patch.object(queue_memory, 'rerun_unfinished', return_value={'reran': []}) as rerun:
                self.assertEqual(api.api_queue_rerun({}, {}), {'reran': []})
                rerun.assert_called_once_with(None)
            with patch.object(queue_memory, 'rerun_unfinished', return_value={'reran': []}) as rerun:
                api.api_queue_rerun({}, {'prompt_id': 'api-1'})
                rerun.assert_called_once_with('api-1')

    def test_start_clears_previous_cache_and_disabled_skips_watcher(self):
        self.record('old-1')
        self.assertTrue((self.dir / 'tasks.json').is_file())
        with patch.object(queue_memory, 'enabled', return_value=False):
            self.assertFalse(queue_memory.start(clear=True))
            self.assertEqual(self.tasks(), [])
            self.assertFalse(queue_memory.watcher_status()['running'])

    def test_poll_history_error_does_not_poison_other_tasks(self):
        self.record('poison', 'bad')
        self.record('good', 'good')
        client = FakeClient()
        client.histories = {'good': hist_success()}
        client.history_errors = {'poison': CliError('comfy_timeout', 'timeout')}
        info = queue_memory.poll_once(client)
        self.assertTrue(info['comfy_up'])
        self.assertEqual(info['history_errors'], 1)
        by_id = {t['prompt_id']: t for t in self.tasks()}
        self.assertEqual(by_id['good']['status'], 'done')
        self.assertEqual(by_id['poison']['status'], 'queued')
        info = queue_memory.poll_once(client)
        self.assertTrue(info['comfy_up'])
        self.assertEqual(info['history_errors'], 1)

    def test_lost_task_reconciles_late_history_and_malformed_queue_is_rejected(self):
        self.record('late', 'late')
        client = FakeClient()
        client.queue_data = {'queue_running': [], 'queue_pending': []}
        queue_memory.poll_once(client)
        queue_memory.poll_once(client)
        self.assertEqual(self.tasks()[0]['status'], 'lost')
        client.histories = {'late': hist_success()}
        with patch.object(queue_memory, 'LOST_RECHECK_SECONDS', 0.0):
            info = queue_memory.poll_once(client)
        self.assertTrue(info['comfy_up'])
        task = self.tasks()[0]
        self.assertEqual(task['status'], 'done')
        self.assertEqual(task['outputs'][0]['filename'], 'out.png')
        self.record('malformed', 'malformed')
        client.queue_data = {'queue_running': []}
        for _ in range(3):
            info = queue_memory.poll_once(client)
            self.assertFalse(info['comfy_up'])
        self.assertEqual({t['prompt_id']: t for t in self.tasks()}['malformed']['status'], 'queued')

    def test_rerun_claim_prevents_duplicate_on_update_failure_and_timeout(self):
        self.record('claim-1', 'claim one')
        empty = FakeClient()
        queue_memory.poll_once(empty)
        queue_memory.poll_once(empty)
        client = FakeClient()
        original = queue_memory._update_record

        def fail_success_update(old_pid, fields, remove=()):
            if fields.get('status') == 'queued' and fields.get('prompt_id'):
                return False
            return original(old_pid, fields, remove)

        with patch.object(comfy, 'ComfyClient', lambda *a, **k: client), patch.object(
                queue_memory, '_update_record', side_effect=fail_success_update):
            first = queue_memory.rerun_unfinished()
        self.assertEqual(len(first['reran']), 0)
        self.assertEqual(first['failed'][0]['code'], 'record_update_failed')
        task = self.tasks()[0]
        self.assertEqual(task['status'], 'rerunning')
        self.assertEqual(len(client.submitted), 1)
        with patch.object(comfy, 'ComfyClient', lambda *a, **k: client):
            second = queue_memory.rerun_unfinished()
        self.assertEqual(len(second['reran']), 0)
        self.assertEqual(second['skipped'], 1)
        self.assertEqual(len(client.submitted), 1)
        self.record('timeout-1', 'timeout')
        queue_memory.poll_once(empty)
        queue_memory.poll_once(empty)
        timeout_client = FakeClient()
        timeout_client.fail_submit = CliError('comfy_timeout', 'timeout')
        with patch.object(comfy, 'ComfyClient', lambda *a, **k: timeout_client):
            result = queue_memory.rerun_unfinished('timeout-1')
        self.assertEqual(result['failed'][0]['code'], 'uncertain')
        self.assertEqual({t['prompt_id']: t for t in self.tasks()}['timeout-1']['status'], 'uncertain')


if __name__ == '__main__':
    unittest.main()
