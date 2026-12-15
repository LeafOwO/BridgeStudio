"""Exercise the real wire codec with only a fake HTTPSConnection, never a site."""
import importlib
import json
import socket
import sys
import tempfile
import types
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit


# Do not import the Studio entry point or instantiate a real account store.
_ROOT = Path(__file__).resolve().parents[3]
if str(_ROOT / 'py') not in sys.path:
    sys.path.insert(0, str(_ROOT / 'py'))
_pkg = types.ModuleType('_daily_offline_hub')
_pkg.__path__ = [str(Path(__file__).resolve().parents[1])]
sys.modules[_pkg.__name__] = _pkg
daily = importlib.import_module(_pkg.__name__ + '.daily')
Error = daily.client.ClientError
DAY = '2026-06-12'


def rpc(value):
    return {'result': {'data': {'json': value}}}


class Response:
    def __init__(self, value, status=200, headers=None):
        self.status = status
        self.data = value if isinstance(value, bytes) else json.dumps(value).encode()
        self.headers = {'Content-Type': 'application/json; charset=utf-8', 'Content-Length': str(len(self.data))}
        self.headers.update(headers or {})

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        pass

    def read1(self, size):
        part, self.data = self.data[:size], self.data[size:]
        return part


class Connection:
    debuglevel = 0

    def __init__(self, test, host, timeout, context):
        test.assertEqual(host, 'civitai.com')
        test.assertTrue(0 < timeout <= 4)
        self.test = test
        self.sock = self

    def set_debuglevel(self, n):
        self.test.assertEqual(n, 0)

    def settimeout(self, n):
        self.test.assertGreater(n, 0)

    def request(self, method, path, headers, body=None):
        self.test.assertEqual(headers['Authorization'], 'Bearer synthetic-test')
        self.test.assertNotIn('synthetic-test', path)
        self.test.assertNotIn('Cookie', headers)
        self.test.assertNotIn('Proxy-Authorization', headers)
        u = urlsplit(path)
        self.test.assertFalse(u.netloc or u.scheme)
        query = parse_qs(u.query)
        if method == 'POST':
            self.test.assertFalse(query)
            self.test.assertEqual(headers['Content-Type'], 'application/json')
            data = json.loads(body)
        else:
            self.test.assertEqual(method, 'GET')
            self.test.assertIsNone(body)
            data = json.loads(query['input'][0]) if 'input' in query else query
        self.test.calls.append((method, u.path, data))

    def getresponse(self):
        response = self.test.responses.pop(0)
        if isinstance(response, BaseException):
            raise response
        return response if isinstance(response, Response) else Response(response)

    def close(self):
        self.test.closed += 1


class DailyTests(unittest.TestCase):
    def setUp(self):
        self.calls, self.responses, self.closed = [], [], 0
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.object(socket, 'create_connection', side_effect=AssertionError('network forbidden')))
        stack.enter_context(patch.object(daily.ssl, 'create_default_context', return_value=object()))
        stack.enter_context(patch.object(daily, '_today', return_value=DAY))
        class FakeHTTPS(Connection):
            def __init__(conn, *args, **kw):
                super().__init__(self, *args, **kw)
        stack.enter_context(patch.object(daily.http.client, 'HTTPSConnection', FakeHTTPS))
        self.api = daily.BuzzClient('synthetic-test', 'com', 15)

    def tearDown(self):
        self.assertEqual(self.closed, len(self.calls))
        self.assertFalse(self.responses)

    def identify(self):
        self.responses.extend([{'id': 7, 'username': 'Hidden', 'subject': 'private'}, rpc({'transactions': []})])
        self.assertEqual(self.api.me(), {'id': 7})
        self.assertTrue(self.api.transactions_of_day(DAY)['complete'])

    def engine(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        return daily.buzz.Buzz(daily.BuzzClient, lambda *_: 'synthetic-test', Path(temp.name) / 'wire.db',
                               clock=lambda: 1781222400, allow_side_effects=True, revision_provider=lambda *_: 1)

    def test_origin_inputs_and_direct_writes_closed(self):
        for host in ('red', 'civitai.com', 'COM', None, 'com/path'):
            with self.assertRaises(Error):
                daily.BuzzClient('synthetic-test', host, 10)
        for key in ('', 'line\nfeed', 'x y'):
            with self.assertRaises(Error):
                daily.BuzzClient(key, 'com', 10)
        for method, args in ((self.api.transactions_of_day, ('2026-02-31',)),
                             (self.api.get_claim_status, ('other',)), (self.api.claim_daily_boost_reward, ()),
                             (self.api.toggle_reaction, (8, 'image', 'Like')), (self.api.toggle_follow, (10, 'Joe'))):
            with self.assertRaises(Error):
                method(*args)
        self.assertEqual(self.calls, [])

    def test_balances_day_and_superjson(self):
        self.responses.extend([rpc([{'accountType': 'yellow', 'balance': 91}, {'accountType': 'blue', 'balance': 0,
                                                                                 'owner': 'private'}]),
                               rpc({'transactions': [{'amount': 25, 'toAccountType': 'blue', 'date': DAY+'T23:59:59Z',
                                     'description': 'Buzz Reward: For claiming daily boost rewards', 'details': 'private'}]})])
        account = self.api.get_buzz_account()
        self.assertEqual(account[1], {'accountType': 'blue', 'balance': 0})
        tx = self.api.transactions_of_day(DAY)
        self.assertNotIn('private', repr(tx))
        self.assertEqual(daily.buzz._rewards(tx)['by_action']['claim'], 25)
        self.assertEqual(self.calls, [('GET', '/api/trpc/buzz.getUserAccount', {'json': {}}),
            ('GET', '/api/trpc/buzz.getUserTransactions', {'json': {'start': DAY+'T00:00:00.000Z',
            'end': DAY+'T23:59:59.999Z', 'limit': 200}, 'meta': {'values': {'start': ['Date'], 'end': ['Date']}}})])

    def test_incomplete_wrong_day_and_malformed_ledger(self):
        for value in ({}, {'transactions': [{'amount': 1}]*200}, {'transactions': [], 'nextCursor': 'next'},
                      {'transactions': [], 'metadata': {'hasMore': True}}, {'transactions': [{'amount': True}]},
                      {'transactions': [{'amount': 1, 'date': '2026-06-13T00:00:00Z'}]}):
            self.responses.append(rpc(value))
            self.assertFalse(self.api.transactions_of_day(DAY)['complete'])

    def test_no_invented_state_and_no_post(self):
        engine = self.engine()
        self.responses.extend([{'id': 7}, rpc([]), rpc({'transactions': []}), rpc({'claimed': False}),
                               {'items': [{'id': 42, 'userId': 2, 'stats': {'likeCount': 0}}]}, rpc([])])
        result = engine.scan({'account_id': 'fake', 'targets': {'images': [42], 'authors': [{'id': 2, 'username': 'X'}]}})
        self.assertEqual(result['status'], 'blocked')
        self.assertEqual([row['state'] for row in result['tasks']], ['unknown']*3)
        self.assertIsNone(result['balance_blue'])
        self.assertEqual([c[0] for c in self.calls], ['GET']*6)
        self.assertEqual(self.calls[0][1], '/api/v1/me')
        self.assertEqual(self.calls[3][2], {'json': {'id': 'dailyBoost'}})
        self.assertEqual(self.calls[4][2], {'limit': ['200'], 'sort': ['Newest'], 'period': ['Month'], 'nsfw': ['false']})
        self.assertEqual(self.calls[5][1], '/api/trpc/user.getFollowingUsers')

    def test_mismatched_viewer_pagination_and_optional_query(self):
        self.identify()
        self.responses.extend([rpc({'claimed': False, 'userId': 99, 'utcDay': DAY}),
                               {'items': [{'id': 42, 'userId': 3, 'viewerId': 99, 'viewerReaction': None}]},
                               rpc({'items': [], 'userId': 7, 'complete': True, 'nextCursor': 'x'}), Response({}, 404)])
        for value in (self.api.get_claim_status('dailyBoost'), self.api.list_images(200, 'Newest', 'Month'),
                      self.api.get_following_users(), self.api.get_claim_status('dailyBoost')):
            self.assertEqual(value['state'], 'unknown')
            self.assertTrue(value['manual']['url'].startswith('https://civitai.com/'))
        with self.assertRaises(Error):
            self.api.toggle_follow(4, 'Foo')
        self.assertTrue(all(c[0] == 'GET' for c in self.calls))

    def test_explicit_claim_confirmation_and_readback(self):
        engine = self.engine()
        claim = {'userId': 7, 'utcDay': DAY, 'claimed': False}
        tx = rpc({'transactions': []})
        self.responses.extend([{'id': 7}, rpc([]), tx, rpc(claim)])
        scan = engine.scan({'account_id': 'local'})
        self.assertEqual(scan['utc_day'], DAY)
        ticket = engine.confirm({'scan_id': scan['scan_id'], 'confirm': True,
                                 'actions': [{'action_id': scan['tasks'][0]['action_id'], 'checked': True}]})
        self.assertFalse(any(m == 'POST' for m, *_ in self.calls))
        self.responses.extend([{'id': 7}, tx, rpc(claim), rpc(None), rpc(dict(claim, claimed=True)),
                               rpc({'transactions': [{'amount': 25, 'description': 'For claiming daily boost rewards',
                                                     'toAccountType': 'blue'}]})])
        result = engine.execute({'ticket': ticket['ticket']})
        self.assertEqual(result['status'], 'succeeded')
        self.assertEqual(result['actions'][0]['observed_delta'], 25)
        self.assertEqual([c for c in self.calls if c[0] == 'POST'],
                         [('POST', '/api/trpc/buzz.claimDailyBoostReward', {'json': None})])

    def test_reaction_proof_exact_image_and_single_send(self):
        self.identify()
        self.responses.extend([{'items': [{'id': 42, 'userId': 3, 'viewerId': 7, 'viewerReaction': None}]}, rpc(True)])
        self.api.list_images(200, 'Newest', 'Month')
        self.api.toggle_reaction(42, 'image', 'Like')
        with self.assertRaises(Error):
            self.api.toggle_reaction(42, 'image', 'Like')
        self.assertEqual(self.calls[-1], ('POST', '/api/trpc/reaction.toggle',
                         {'json': {'entityId': 42, 'entityType': 'image', 'reaction': 'Like'}}))

    def test_author_identity_required(self):
        self.identify()
        self.responses.extend([rpc({'complete': True, 'userId': 7, 'items': []}), rpc({'id': 8})])
        self.api.get_following_users()
        with self.assertRaises(Error):
            self.api.toggle_follow(9, 'Other')
        self.assertEqual(self.calls[-1], ('GET', '/api/trpc/user.getCreator', {'json': {'username': 'Other'}}))
        self.assertTrue(all(c[0] == 'GET' for c in self.calls))

    def test_author_exact_payload(self):
        self.identify()
        self.responses.extend([rpc({'complete': True, 'userId': 7, 'items': []}), rpc({'id': 9}), rpc(True)])
        self.api.get_following_users()
        self.api.toggle_follow(9, 'Other')
        self.assertEqual(self.calls[-1], ('POST', '/api/trpc/user.toggleFollow',
                         {'json': {'targetUserId': 9, 'username': 'Other'}}))

    def test_no_redirect_retry_or_error_body(self):
        for bad in (Response({}, 302, {'Location': 'https://invalid.invalid/'}), Response({}, 429),
                    Response({}, 503), TimeoutError('synthetic-test'), ConnectionResetError('synthetic-test'),
                    {'error': {'json': {'data': {'httpStatus': 429}, 'message': 'synthetic-test'}}},
                    Response({}, headers={'Content-Type': 'text/html'}), Response({}, headers={'Content-Length': '9'}),
                    Response(b'{"result":null,"result":{}}'), Response(b'{"a":NaN}')):
            before = len(self.calls)
            self.responses.append(bad)
            with self.assertRaises((Error, TimeoutError, ConnectionError)) as err:
                self.api.get_buzz_account()
            self.assertNotIn('synthetic-test', str(err.exception))
            self.assertEqual(len(self.calls), before + 1)

    def test_single_post_on_timeout_or_limit(self):
        for error in (Response({}, 307), Response({}, 429), TimeoutError(), ConnectionResetError()):
            self.api = daily.BuzzClient('synthetic-test', 'com', 15)
            self.identify()
            self.responses.extend([rpc({'claimed': False, 'userId': 7, 'utcDay': DAY}), error])
            self.api.get_claim_status('dailyBoost')
            n = len(self.calls)
            with self.assertRaises((Error, TimeoutError, ConnectionError)):
                self.api.claim_daily_boost_reward()
            with self.assertRaises(Error):
                self.api.claim_daily_boost_reward()
            self.assertEqual(len(self.calls), n + 1)


if __name__ == '__main__':
    unittest.main()
