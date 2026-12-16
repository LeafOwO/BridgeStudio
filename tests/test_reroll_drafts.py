"""Draft lifecycle and last-moment changes without an upstream or a user installation."""
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / p) for p in ('py', 'plugins')]
TEMP = tempfile.TemporaryDirectory(dir=ROOT.parent, prefix='reroll-state-')
unittest.addModuleCleanup(TEMP.cleanup)
for key in list(os.environ):
    if key.startswith(('AGENT_BRIDGE_', 'INTAKE_', 'EXTRACTOR_', 'TAG_LIBRARY_', 'PREVIZ_')):
        del os.environ[key]
os.environ.update(AGENT_BRIDGE_HOME=TEMP.name, AGENT_BRIDGE_ROOT=str(ROOT))
from agentbridge import plugins
from agentbridge.output import CliError
from gallery import reroll as rr


class DraftTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=TEMP.name)
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.owner = 'a' * 64
        self.source = {'scope': 'default', 'relative': 'dawn.png', 'version': '1:2:3:4'}
        self.binding = 'A'
        self.mode = 'exact'
        self.params = {'seed': '18446744073709551615', 'positive': 'synthetic-secret-prompt'}
        self.sent = []
        self.routes = {}
        rr.register(self)
        for mock in [patch.object(rr.folders, '_home', return_value=self.home),
                     patch.object(rr, '_build', side_effect=self.build),
                     patch.object(rr.run_api, 'submit_reroll', self.upstream, create=True)]:
            mock.start()
            self.addCleanup(mock.stop)

    def register_route(self, method, path, fn):
        self.assertEqual(method, 'POST')
        self.assertTrue(fn.local_browser_only and fn.browser_session_only)
        self.routes[path.rsplit('/', 1)[1]] = fn

    def build(self, source, workflow, params=None):
        values = params if params is not None else self.params
        view = dict(workflow='test', mode=self.mode, params=values)
        return view, {'1': {'class_type': 'Synthetic', 'inputs': values}}, self.binding

    def upstream(self, graph, before_send):
        before_send()
        self.sent.append(graph)
        return dict(status='queued', prompt_id='receipt-' + '9' * 80)

    def call(self, op, **body):
        with plugins.request_context('admin', '127.0.0.1', browser_check=lambda: self.owner):
            return plugins.call_route(self.routes[op], {}, body)

    def prepare(self):
        view = self.call('prepare', source=self.source)
        return dict(draft_id=view['draft_id'], preview_id=view['preview_id'], params=view['params'],
                    confirm=True, accept_mapped=False)

    def test_expiry(self):
        req = self.prepare()
        with rr._db() as db:
            db.execute('UPDATE drafts SET expires=0')
        with self.assertRaises(CliError):
            self.call('submit', **req)
        self.assertFalse(self.sent)

    def test_non_browser_and_nested_context_are_not_bound(self):
        with plugins.request_context('admin', '127.0.0.1', browser_check=lambda: self.owner):
            self.assertEqual(plugins.browser_session_tag(), self.owner)
            with plugins.request_context('admin', '127.0.0.1'), self.assertRaises(CliError):
                self.routes['prepare']({}, {'source': self.source})
            self.assertEqual(plugins.browser_session_tag(), self.owner)
        self.assertIsNone(plugins.browser_session_tag())

    def test_wrong_session_cannot_access_draft_or_receipt(self):
        req = self.prepare()
        original = self.owner
        self.owner = 'b' * 64
        with self.assertRaises(CliError):
            self.call('submit', **req)
        self.owner = original
        self.call('submit', **req)
        self.owner = 'c' * 64
        with self.assertRaises(CliError):
            self.call('status', draft_id=req['draft_id'])

    def test_fields_rejected_before_send(self):
        req = self.prepare()
        for keys in ({'graph': {}}, {'confirm': 1}, {'accept_mapped': 1}, {'params': []},
                     {'preview_id': 'invalid'}, {'params': dict(self.params, seed='0')}):
            with self.assertRaises(CliError):
                self.call('submit', **{**req, **keys})
        self.assertFalse(self.sent)

    def test_approximation_confirmation(self):
        self.mode = 'mapped'
        req = self.prepare()
        with self.assertRaises(CliError):
            self.call('submit', **req)
        self.assertFalse(self.sent)
        req['accept_mapped'] = True
        self.assertEqual(self.call('submit', **req)['status'], 'queued')

    def test_preview_replaces_parameters(self):
        req = self.prepare()
        result = self.call('preview', draft_id=req['draft_id'], params=dict(self.params, seed='0'))
        with self.assertRaises(CliError):
            self.call('submit', **req)
        self.assertFalse(self.sent)
        req.update(params=result['params'], preview_id=result['preview_id'])
        self.call('submit', **req)
        self.assertEqual(self.sent[0]['1']['inputs']['seed'], '0')

    def test_revision_is_bound_even_when_values_change_back(self):
        req = self.prepare()
        self.call('preview', draft_id=req['draft_id'], params=dict(self.params, seed='1'))
        view = self.call('preview', draft_id=req['draft_id'], params=self.params)
        self.assertNotEqual(req['preview_id'], view['preview_id'])
        with self.assertRaises(CliError):
            self.call('submit', **req)
        self.assertFalse(self.sent)

    def test_failed_preview_revokes_ready(self):
        req = self.prepare()
        self.binding = 'changed'
        with self.assertRaises(CliError):
            self.call('preview', draft_id=req['draft_id'], params=self.params)
        self.assertEqual(self.call('status', draft_id=req['draft_id'])['status'], 'preview_required')

    def test_receipt_ignored_update(self):
        req = self.prepare()
        with rr._db() as db:
            db.execute('CREATE TRIGGER ignore_update BEFORE UPDATE ON receipts BEGIN SELECT RAISE(IGNORE); END')
        self.assertEqual(self.call('submit', **req)['status'], 'unknown')
        self.assertEqual(self.call('submit', **req)['status'], 'unknown')
        self.assertEqual(len(self.sent), 1)

    def test_final_check_is_under_write_lock(self):
        req = self.prepare()
        seen = []

        def check(*args):
            with rr._db() as db:
                db.execute('PRAGMA busy_timeout=0')
                try:
                    db.execute('BEGIN IMMEDIATE')
                except rr.sqlite3.OperationalError:
                    seen.append('locked')
                else:
                    seen.append('unlocked')
            return self.build(*args)
        with patch.object(rr, '_build', side_effect=check):
            self.call('submit', **req)
        self.assertEqual(seen, ['unlocked', 'locked'])

    def test_revocation_during_preflight(self):
        req = self.prepare()

        def revoke(graph, claim):
            self.owner = None
            return self.upstream(graph, claim)
        with patch.object(rr.run_api, 'submit_reroll', revoke), self.assertRaises(CliError):
            self.call('submit', **req)
        self.assertFalse(self.sent)

    def test_binding_changed_during_preflight(self):
        req = self.prepare()

        def change(graph, claim):
            self.binding = 'B'
            return self.upstream(graph, claim)
        with patch.object(rr.run_api, 'submit_reroll', change), self.assertRaises(CliError):
            self.call('submit', **req)
        self.assertFalse(self.sent)

    def test_preview_change_during_preflight(self):
        req = self.prepare()

        def change(graph, claim):
            self.call('preview', draft_id=req['draft_id'], params=dict(self.params, seed='7'))
            return self.upstream(graph, claim)
        with patch.object(rr.run_api, 'submit_reroll', change), self.assertRaises(CliError):
            self.call('submit', **req)
        self.assertFalse(self.sent)

    def test_concurrent_confirmation_and_storage(self):
        req = self.prepare()
        barrier = threading.Barrier(4)

        def concurrent(graph, claim):
            barrier.wait(timeout=8)
            return self.upstream(graph, claim)
        with patch.object(rr.run_api, 'submit_reroll', concurrent), ThreadPoolExecutor(4) as pool:
            receipts = list(pool.map(lambda _: self.call('submit', **req), range(4)))
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(len({r['request_id'] for r in receipts}), 1)
        status = self.call('status', draft_id=req['draft_id'])
        self.assertEqual(status['prompt_id'], 'receipt-' + '9' * 80)
        self.assertEqual(self.call('submit', **req), status)
        self.assertNotIn(b'synthetic-secret-prompt', (self.home / 'reroll.sqlite3').read_bytes())
        with rr._db() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM drafts').fetchone()[0], 0)

    def test_receipt_write_failure_rolls_back_consumption(self):
        req = self.prepare()
        with rr._db() as db:
            db.execute("CREATE TRIGGER reject BEFORE INSERT ON receipts BEGIN SELECT RAISE(ABORT,'test'); END")
        with self.assertRaises(CliError):
            self.call('submit', **req)
        self.assertFalse(self.sent)
        self.assertEqual(self.call('status', draft_id=req['draft_id'])['status'], 'ready')

    def test_disconnect_after_claim_is_not_retryable(self):
        req = self.prepare()

        def disconnect(graph, claim):
            claim()
            self.sent.append(graph)
            raise TimeoutError()
        with patch.object(rr.run_api, 'submit_reroll', disconnect):
            receipt = self.call('submit', **req)
        self.assertEqual(receipt['status'], 'unknown')
        self.assertEqual(self.call('submit', **req)['request_id'], receipt['request_id'])
        self.assertEqual(len(self.sent), 1)


if __name__ == '__main__':
    unittest.main(verbosity=2)
