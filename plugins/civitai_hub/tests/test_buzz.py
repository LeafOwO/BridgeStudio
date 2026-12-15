"""Offline only; load the business module without running the plugin entry point."""
import importlib.util
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[3]
if str(_ROOT / 'py') not in sys.path:
    sys.path.insert(0, str(_ROOT / 'py'))
_spec = importlib.util.spec_from_file_location('tested_buzz', Path(__file__).resolve().parents[1] / 'buzz.py')
_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_mod)
Buzz = _mod.Buzz


class RateLimitError(Exception):
    status = 429


class Crash(BaseException):
    pass


class Fake:
    def __init__(self):
        self.uid = 17
        self.claimed = False
        self.images = [{'id': 42, 'userId': 8, 'viewerId': 17, 'viewerReaction': None}]
        self.following = {'complete': True, 'userId': 17, 'items': []}
        self.rows = []
        self.calls = []
        self.fail = {}
        self.on_write = None
        self.change = True

    def me(self):
        return {'id': self.uid, 'private': 'never-return-this'}

    def transactions_of_day(self, utc_day):
        self.day = utc_day
        return self.rows

    def get_buzz_account(self):
        return [{'accountType': 'yellow', 'balance': 999}]

    def get_claim_status(self, id):
        return {'userId': self.uid, 'utcDay': self.day, 'claimed': self.claimed}

    def list_images(self, limit, sort, period):
        return {'items': self.images}

    def get_following_users(self):
        return self.following

    def _write(self, *args):
        self.calls.append(args)
        if self.on_write:
            self.on_write()
        if args[0] in self.fail:
            raise self.fail[args[0]]
        return self.change

    def claim_daily_boost_reward(self):
        if self._write('claim'):
            self.claimed = True
            self.rows.append(dict(amount=25, toAccountType='blue', description='For claiming daily boost rewards'))

    def toggle_reaction(self, entity_id, entity_type, reaction):
        if self._write('react', entity_id, entity_type, reaction):
            self.images[0]['viewerReaction'] = reaction

    def toggle_follow(self, target_user_id, username):
        if self._write('follow', target_user_id, username):
            self.following['items'].append({'id': target_user_id, 'username': username})


class TestBuzz(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / 'ledger.sqlite'
        self.now = 1800000000
        self.rev = 'rev1'
        self.client = Fake()
        self.params = {'account_id': 'local-id', 'host': 'com', 'targets': {
            'images': [42], 'authors': [{'id': 8, 'username': 'AuthorTest'}]}}
        self.api = self.make()

    def make(self, enabled=True):
        def factory(key, host, timeout):
            self.assertEqual((key, host), ('synthetic-only', 'com'))
            self.assertGreater(timeout, 0)
            return self.client
        options = {} if enabled is None else {'allow_side_effects': enabled}
        return Buzz(factory, lambda a, h: 'synthetic-only', self.path, clock=lambda: self.now,
                    revision_provider=lambda a, h: self.rev, **options)

    def selection(self, *kinds):
        scan = self.api.scan(self.params)
        self.assertIn('tasks', scan)
        actions = [dict(action_id=t['action_id'], checked=True) for t in scan['tasks'] if t['kind'] in kinds]
        self.assertEqual(len(actions), len(kinds))
        return dict(scan_id=scan['scan_id'], confirm=True, actions=actions)

    def ticket(self, *kinds):
        confirmed = self.api.confirm(self.selection(*kinds))
        self.assertEqual(confirmed['status'], 'confirmed')
        self.receipt = {'run_id': confirmed['run_id']}
        return {'ticket': confirmed['ticket']}

    def states(self):
        with closing(sqlite3.connect(self.path)) as db:
            return [r[0] for r in db.execute('SELECT state FROM actions ORDER BY rowid')]

    def test_read_only_default_closed(self):
        for enabled in (None, 1, 'true', False):
            scan = self.make(enabled).scan(self.params)
            self.assertEqual(scan['status'], 'blocked')
            self.assertFalse(any(scan['capabilities'].values()))
            self.assertIsNone(scan['balance_blue'])
            self.assertNotIn('never-return-this', repr(scan))
            self.assertNotIn('synthetic-only', repr(scan))
        self.rev = None
        self.assertEqual(self.api.scan(self.params)['status'], 'blocked')
        self.assertFalse(self.path.exists())
        self.assertFalse(self.client.calls)

    def test_scan_confirm_execute_reconcile_and_replay(self):
        selected = self.selection('claim', 'react', 'follow')
        self.params['targets']['images'][0] = 500
        self.params['targets']['authors'][0]['username'] = 'Changed'
        ack = self.api.confirm(selected)
        req = {'ticket': ack['ticket']}
        self.assertEqual(self.api.confirm(selected)['status'], 'blocked')
        self.assertFalse(self.path.exists())
        self.client.on_write = lambda: self.assertEqual(self.states()[-1], 'pending')
        self.assertEqual(self.api.execute(dict(req, confirm=True))['status'], 'blocked')
        result = self.api.execute(req)
        self.assertEqual(result['status'], 'succeeded')
        self.assertEqual(self.api.status({'run_id': ack['run_id']}), result)
        self.assertEqual(result['actions'][0]['observed_delta'], 25)
        self.assertEqual(self.api.execute(req)['status'], 'blocked')
        self.assertEqual(self.client.calls, [('claim',), ('react', 42, 'image', 'Like'), ('follow', 8, 'AuthorTest')])
        self.assertEqual(self.states(), ['succeeded'] * 3)
        for private in ('synthetic-only', 'AuthorTest', 'local-id', req['ticket']):
            self.assertNotIn(private.encode(), self.path.read_bytes())

    def test_panel_tasks_receipt_and_ticket_isolation(self):
        scan = self.api.scan(self.params)
        picked = [dict(t) for t in scan['tasks'] if t['type'] in ('react', 'follow')]
        self.assertEqual(len(picked), 2)
        for task in picked:
            self.assertTrue(task['doable'] and task['label'] and task['target_summary'] and task['side_effect'])
            self.assertFalse(task['blocked'])
            self.assertEqual(task['planned_count'], 1)
            self.assertTrue(scan['capabilities'][task['type']])
        actions = [{'action_id': t['action_id'], 'checked': True} for t in picked]
        scan['tasks'][1]['target_summary'] = 'mutated'
        ack = self.api.confirm(dict(scan_id=scan['scan_id'], actions=actions, confirm=True))
        self.assertEqual(ack['tasks'], picked)
        self.assertNotEqual(ack['run_id'], ack['ticket'])
        self.assertRegex(ack['run_id'], r'^[A-Za-z0-9_.-]{1,160}$')
        lookup, req = {'run_id': ack['run_id']}, {'ticket': ack['ticket']}
        for wrong in (lookup, {'ticket': ack['run_id']}):
            self.assertEqual(self.api.execute(wrong)['status'], 'blocked')
            self.assertEqual(self.api.cancel(wrong)['status'], 'blocked')
        for wrong in (req, {'run_id': ack['ticket']}, dict(req, **lookup)):
            self.assertEqual(self.api.status(wrong)['status'], 'blocked')
        ack['tasks'][0]['image_id'] = 123
        stored = self.api.status(lookup)
        self.assertEqual(stored['status'], 'confirmed')
        stored['tasks'][0]['image_id'] = 456
        result = self.api.execute(req)
        self.assertEqual(result, self.api.status(lookup))
        self.assertEqual(result['tasks'][0]['image_id'], 42)
        self.assertEqual(result['run_id'], ack['run_id'])
        self.assertNotIn(req['ticket'], repr(result))
        self.assertEqual(self.client.calls, [('react', 42, 'image', 'Like'), ('follow', 8, 'AuthorTest')])

    def test_guard_after_pending_commit_and_unknown(self):
        req = self.ticket('claim')
        ledger = self.api._ledger
        def rotate(run, target, finish=None):
            ok = ledger(run, target, finish)
            self.rev = 'rotated'
            return ok
        self.api._ledger = rotate
        self.assertEqual(self.api.execute(req)['tasks'][0]['reason'], 'revision_changed')
        self.assertFalse(self.client.calls)
        self.api._ledger = ledger
        req = self.ticket('claim')
        self.client.on_write = lambda: setattr(self, 'rev', 'again')
        result = self.api.execute(req)
        self.assertEqual(result['status'], 'unknown')
        self.assertTrue(result['unknown'])
        self.assertEqual(self.api.status(self.receipt), result)
        self.assertEqual(self.api.execute(req)['status'], 'blocked')

    def test_blocked_proof_or_busy_ledger_no_second_confirmation(self):
        self.client.following['blocked'] = True
        scan = self.api.scan(self.params)
        self.assertFalse(scan['tasks'][2]['doable'])
        self.assertEqual(scan['tasks'][2]['reason'], 'state_unknown')
        stale = self.selection('react')
        self.client.fail['react'] = TimeoutError()
        result = self.api.execute(self.ticket('react'))
        self.assertTrue(result['unknown'])
        self.assertEqual(self.api.confirm(stale)['blocked'], ['ledger_conflict'])
        self.assertFalse(self.api.scan(self.params)['tasks'][1]['doable'])

    def test_bad_input_and_checked_only(self):
        for patch in ({'host': 'https://other.invalid'}, {'targets': {'images': [True]}},
                      {'url': 'x'}, {'targets': {'authors': [{'id': 1, 'username': 'X', 'x': 1}]}}):
            self.assertEqual(self.api.scan(dict(self.params, **patch))['status'], 'blocked')
        body = self.selection('react')
        action = body['actions'][0]
        for patch in ({'actions': []}, {'actions': [dict(action, checked=1)]}, {'confirm': 1},
                      {'actions': [dict(action, image_id=9)]}, {'actions': [dict(action, checked=False)]},
                      {'actions': [action, action]}, {'actions': [dict(action, action_id='bogus')]}):
            self.assertEqual(self.api.confirm(dict(body, **patch))['status'], 'blocked')
        req = {'ticket': self.api.confirm(body)['ticket']}
        self.assertEqual(self.api.execute(req)['status'], 'succeeded')
        self.assertEqual(self.client.calls, [('react', 42, 'image', 'Like')])

    def test_expiry_utc_revision_and_identity(self):
        plan = self.selection('claim')
        self.rev = 'rev2'
        self.assertEqual(self.api.confirm(plan)['status'], 'blocked')
        req = self.ticket('claim')
        self.rev = 'rev3'
        self.assertEqual(self.api.execute(req)['status'], 'blocked')
        req = self.ticket('claim')
        self.now += 61
        self.assertEqual(self.api.execute(req)['status'], 'blocked')
        self.now = (self.now // 86400 + 1) * 86400 - 1
        req = self.ticket('claim')
        self.now += 2
        self.assertEqual(self.api.execute(req)['status'], 'blocked')
        req = self.ticket('claim')
        self.client.uid += 1
        self.assertEqual(self.api.execute(req)['status'], 'blocked')
        self.assertEqual(self.client.calls, [])

    def test_missing_proof_and_truncated_day(self):
        self.client.rows = [dict(amount=1)] * 200
        self.assertEqual(self.api.scan(self.params)['status'], 'blocked')
        self.client.rows.clear()
        self.client.images[0].pop('viewerReaction')
        self.client.following.pop('complete')
        self.client.claimed = None
        scan = self.api.scan(self.params)
        self.assertEqual([t['state'] for t in scan['tasks']], ['unknown'] * 3)
        self.assertEqual(scan['status'], 'blocked')
        self.assertFalse(self.client.calls)

    def test_preflight_drift(self):
        req = self.ticket('react')
        self.client.images[0]['viewerReaction'] = 'Like'
        self.assertEqual(self.api.execute(req)['status'], 'blocked')
        req = self.ticket('follow')
        self.client.following['items'] = [{'id': 8, 'username': 'AuthorTest'}]
        self.assertEqual(self.api.execute(req)['status'], 'blocked')
        self.assertFalse(self.client.calls)

    def test_cancel_before_start(self):
        req = self.ticket('claim')
        result = self.api.cancel(req)
        self.assertEqual(result['status'], 'canceled')
        self.assertEqual(result['run_id'], self.receipt['run_id'])
        self.assertEqual(result['tasks'][0]['status'], 'canceled')
        self.assertEqual(self.api.status(self.receipt), result)
        self.assertNotIn(req['ticket'], repr(result))
        self.assertEqual(self.api.execute(req)['status'], 'blocked')
        self.assertFalse(self.client.calls)

    def test_cancel_in_flight_and_mutex(self):
        req = self.ticket('claim', 'react')
        lookup = self.receipt
        other = self.ticket('follow')
        def interrupt():
            self.assertEqual(self.api.status(lookup)['tasks'][0]['status'], 'running')
            self.assertEqual(self.api.execute(other)['blocked'], ['busy'])
            self.api.cancel(req)
        self.client.on_write = interrupt
        result = self.api.execute(req)
        self.assertEqual(result['status'], 'partial')
        self.assertEqual([r['status'] for r in result['tasks']], ['succeeded', 'canceled'])
        self.assertEqual(self.api.status(lookup), result)
        self.assertEqual(self.client.calls, [('claim',)])

    def test_partial_rate_limit_no_retry(self):
        self.client.fail['react'] = RateLimitError('synthetic-only')
        result = self.api.execute(self.ticket('claim', 'react', 'follow'))
        self.assertEqual(result['status'], 'partial')
        self.assertEqual(result['actions'][1]['reason'], 'rate_limit')
        self.assertEqual(self.states(), ['succeeded', 'unknown'])
        self.assertEqual(len(self.client.calls), 2)
        self.assertNotIn('synthetic-only', repr(result))

    def test_disconnect_timeout_and_failed_reconciliation(self):
        for kind, exc in [('claim', ConnectionResetError()), ('react', TimeoutError()), ('follow', None)]:
            if exc:
                self.client.fail[kind] = exc
            else:
                self.client.change = False
            req = self.ticket(kind)
            self.assertEqual(self.api.execute(req)['status'], 'unknown')
            self.assertEqual(self.api.execute(req)['status'], 'blocked')
            self.api = self.make()
            self.assertEqual(self.api.confirm(self.selection(kind))['status'], 'blocked')
        self.assertEqual(len(self.client.calls), 3)

    def test_pending_survives_restart_without_replay(self):
        self.client.fail['follow'] = Crash()
        req = self.ticket('follow')
        with self.assertRaises(Crash):
            self.api.execute(req)
        self.assertEqual(self.states(), ['pending'])
        self.api = self.make()
        self.now += 86400
        self.rev = 'new'
        self.assertEqual(self.api.execute(req)['status'], 'blocked')
        self.assertEqual(self.api.confirm(self.selection('follow'))['status'], 'blocked')
        self.assertEqual(len(self.client.calls), 1)

    def test_corrupt_ledger_fails_closed(self):
        self.path.write_bytes(b'not a database')
        result = self.api.scan(self.params)
        self.assertEqual(result['status'], 'blocked')
        self.assertEqual(result['tasks'][0]['reason'], 'ledger_unavailable')
        self.assertFalse(self.client.calls)

    def test_manual_reconcile_unlocks_stale_unknown_without_replay(self):
        # Timeout leaves an unknown ledger row and blocks same-target confirmation.
        self.client.fail['react'] = TimeoutError()
        req = self.ticket('react')
        result = self.api.execute(req)
        self.assertEqual(result['status'], 'unknown')
        self.assertEqual(self.states(), ['unknown'])
        self.assertEqual(self.api.confirm(self.selection('react'))['status'], 'blocked')
        calls_before = len(self.client.calls)
        # Still unprovable: row stays unknown and no social write is attempted.
        self.client.fail.pop('react', None)
        self.client.images[0]['viewerReaction'] = None
        unproven = self.api.reconcile(dict(self.params, targets={'images': []}))
        self.assertEqual((unproven['checked'], unproven['updated'], unproven['remaining']), (1, 0, 1))
        self.assertEqual(self.states(), ['unknown'])
        # Explicit upstream proof: already Like -> succeeded; not_sent for absent claim.
        self.client.images[0]['viewerReaction'] = 'Like'
        resolved = self.api.reconcile(self.params)
        self.assertEqual(resolved['status'], 'ok')
        self.assertEqual((resolved['checked'], resolved['updated'], resolved['remaining']), (1, 1, 0))
        self.assertEqual(resolved['succeeded'], 1)
        self.assertEqual(self.states(), ['succeeded'])
        self.assertEqual(len(self.client.calls), calls_before)
        for private in ('AuthorTest', 'local-id', 'synthetic-only'):
            self.assertNotIn(private, repr(resolved))
        # Ledger remains closed for the same target; reconcile never re-sends.
        self.assertEqual(self.api.confirm(self.selection('react'))['status'], 'blocked')
        self.assertEqual(len(self.client.calls), calls_before)


if __name__ == '__main__':
    unittest.main()
