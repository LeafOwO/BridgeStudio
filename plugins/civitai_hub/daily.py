"""Synchronous transport for Buzz. Only Buzz owns user confirmation and the ledger.

One instance belongs to one scan or one execution step. The legacy protocol
establishes the routes, not the existence of viewer-specific response fields.
Never synthesize a negative state from public images, reward history or names.
"""
import http.client
import json
import math
import re
import ssl
import time
from datetime import date, datetime, timezone
from urllib.parse import urlencode

from . import buzz, client, normalize


_QUERIES = frozenset(('buzz.getUserAccount', 'buzz.getUserTransactions', 'buzz.getClaimStatus',
                      'user.getFollowingUsers', 'user.getCreator'))
_WRITES = {'claim': 'buzz.claimDailyBoostReward', 'react': 'reaction.toggle', 'follow': 'user.toggleFollow'}
_MANUAL = {'claim': '在官网生成器核对今日领取状态', 'react': '在官网打开所选图片并核对本人反应',
           'follow': '在官网打开所选作者主页并核对关注状态'}


def manual_entry(kind):
    return {'url': 'https://civitai.com/', 'label': _MANUAL[kind]}


def _unknown(kind):
    return {'state': 'unknown', 'blocked': True, 'manual': manual_entry(kind)}


def _today():
    return datetime.now(timezone.utc).date().isoformat()


def _number(n):
    return type(n) in (int, float) and abs(n) < 2**53 and math.isfinite(n)


def _no_more(data):
    for page in (data, data.get('metadata', {})):
        if (type(page) is not dict or page.get('hasMore', False) is not False
                or page.get('nextCursor') is not None or page.get('nextPage') is not None
                or page.get('complete', True) is not True or page.get('truncated', False) is not False):
            return False
    return True


def _fail(status):
    code = {401: 'unauthorized', 403: 'forbidden', 429: 'rate_limited'}.get(status, 'http')
    raise client.ClientError('redirect' if 300 <= status < 400 else code, status)


def _post(procedure, headers, deadline, payload):
    if procedure not in _WRITES.values() or type(payload) is not bytes:
        raise client.ClientError('bad_param')
    return client._https(client.OFFICIAL, '/api/trpc/' + procedure, headers, deadline, post_body=payload)


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError
    return result


def _read(stream, deadline):
    with stream as (status, headers, chunks):
        if status != 200:
            _fail(status)
        if (headers.get('Content-Type', '').split(';')[0].strip().lower() != 'application/json'
                or headers.get('Content-Encoding', 'identity').lower() != 'identity'):
            raise client.ClientError('format')
        size = headers.get('Content-Length')
        if size is not None and (not re.fullmatch('[0-9]{1,12}', size) or int(size) > client._MAX_BYTES):
            raise client.ClientError('too_large')
        buf = bytearray()
        for chunk in chunks:
            client._remaining(deadline)
            if len(buf) + len(chunk) > client._MAX_BYTES:
                raise client.ClientError('too_large')
            buf.extend(chunk)
        if size is not None and len(buf) != int(size):
            raise client.ClientError('format')
        client._remaining(deadline)
        return json.loads(buf.decode('utf-8'), object_pairs_hook=_unique, parse_constant=client._reject_constant)


def _unwrap(envelope):
    if type(envelope) is list and len(envelope) == 1:
        envelope = envelope[0]
    if type(envelope) is not dict:
        raise client.ClientError('format')
    if 'error' in envelope:
        try:
            status = envelope['error']['json']['data']['httpStatus']
        except (KeyError, TypeError):
            status = None
        if type(status) is int and 400 <= status < 600:
            _fail(status)
        raise client.ClientError('upstream')
    try:
        return envelope['result']['data']['json']
    except (KeyError, TypeError):
        raise client.ClientError('format') from None


class BuzzClient:
    """Authenticated fixed-origin client; no credentials in return values or errors."""
    __slots__ = ('_key', '_timeout', '_uid', '_day', '_proof', '_spent')

    def __init__(self, key, host, timeout):
        if (type(host) is not str or host != 'com' or type(key) is not str
                or not re.fullmatch(r'[!-~]{1,1024}', key) or not _number(timeout) or not 0 < timeout <= 60):
            raise client.ClientError('bad_param')
        self._key, self._timeout = key, timeout
        self._uid = self._day = self._proof = None
        self._spent = False

    def _get(self, host, path, headers, deadline):
        if host != client.OFFICIAL or http.client.HTTPSConnection.debuglevel:
            raise client.ClientError('bad_transport')
        return client._https(host, path, headers, min(deadline, time.monotonic() + self._timeout))

    def me(self):
        self._uid = self._day = self._proof = None
        profile = client.me(key=self._key, transport=self._get)
        if not buzz._id(profile['id']):
            raise client.ClientError('identity_unknown')
        self._uid = profile['id']
        return {'id': self._uid}

    def _request(self, method, params=None, *, dates=False):
        deadline = time.monotonic() + self._timeout
        headers = {'Accept': 'application/json', 'Accept-Encoding': 'identity', 'User-Agent': 'BridgeStudio/1',
                   'Authorization': 'Bearer ' + self._key}
        try:
            if method == 'images':
                path = '/api/v1/images?' + urlencode(params)
                return _read(self._get(client.OFFICIAL, path, headers, deadline), deadline)
            if method in _QUERIES:
                doc = {'json': params if params is not None else {}}
                if dates:
                    doc['meta'] = {'values': {'start': ['Date'], 'end': ['Date']}}
                path = '/api/trpc/' + method + '?' + urlencode({'input': json.dumps(doc, separators=(',', ':'))})
                stream = self._get(client.OFFICIAL, path, headers, deadline)
            elif method in _WRITES.values():
                headers['Content-Type'] = 'application/json'
                payload = json.dumps({'json': params}, separators=(',', ':')).encode('utf-8')
                stream = _post(method, headers, deadline, payload)
            else:
                raise client.ClientError('bad_param')
            return _unwrap(_read(stream, deadline))
        except TimeoutError:
            raise TimeoutError('timeout') from None
        except ssl.SSLError:
            raise client.ClientError('tls') from None
        except (OSError, http.client.HTTPException):
            raise ConnectionError('network') from None
        except (ValueError, RecursionError, TypeError):
            raise client.ClientError('format') from None

    def get_buzz_account(self):
        data = self._request('buzz.getUserAccount')
        if type(data) is dict:
            data = data.get('accounts', data.get('items', [data]))
        if type(data) is not list:
            return []
        return [{'accountType': a['accountType'], 'balance': a['balance']} for a in data
                if type(a) is dict and a.get('accountType') in ('blue', 'yellow') and _number(a.get('balance'))]

    def transactions_of_day(self, utc_day):
        self._day = self._proof = None
        try:
            if date.fromisoformat(utc_day).isoformat() != utc_day:
                raise ValueError
        except (ValueError, TypeError):
            raise client.ClientError('bad_param') from None
        data = self._request('buzz.getUserTransactions', {
            'start': utc_day + 'T00:00:00.000Z', 'end': utc_day + 'T23:59:59.999Z', 'limit': 200,
        }, dates=True)
        rows = data.get('transactions') if type(data) is dict else None
        if type(rows) is not list:
            return {'transactions': [], 'complete': False}
        complete = len(rows) < 200 and _no_more(data) and data.get('totalCount', len(rows)) == len(rows)
        safe = []
        for row in rows[:200]:
            if type(row) is not dict or not _number(row.get('amount')):
                complete = False
                continue
            if 'date' in row:
                try:
                    when = datetime.fromisoformat(row['date'].replace('Z', '+00:00'))
                    if when.tzinfo is None or when.astimezone(timezone.utc).date().isoformat() != utc_day:
                        raise ValueError
                except (ValueError, AttributeError, TypeError, OverflowError):
                    complete = False
                    continue
            entry = {'amount': row['amount']}
            for field in ('fromAccountType', 'toAccountType'):
                if row.get(field) in ('blue', 'yellow'):
                    entry[field] = row[field]
            desc = row.get('description')
            if type(desc) is str and desc.removeprefix('Buzz Reward:').strip() in buzz._REWARDS:
                entry['description'] = desc
            safe.append(entry)
        if complete and self._uid is not None:
            self._day = utc_day
        return {'transactions': safe, 'complete': complete}

    def _optional(self, method, params=None):
        self._proof = None
        try:
            data = self._request(method, params)
        except client.ClientError as exc:
            # Unsupported status query is not evidence of an unclaimed reward.
            if exc.status not in (400, 404, 422):
                raise
            return {}
        return data if type(data) is dict else {}

    def _mine(self, uid):
        return buzz._id(uid) and uid == self._uid

    def _remember(self, kind, evidence):
        if self._day == _today() and not self._spent:
            self._proof = (kind, evidence, time.monotonic() + self._timeout)

    def get_claim_status(self, id):
        if id != 'dailyBoost':
            raise client.ClientError('bad_param')
        row = self._optional('buzz.getClaimStatus', {'id': id})
        if (not self._mine(row.get('userId')) or self._day is None or row.get('utcDay') != self._day
                or row.get('id', id) != id or type(row.get('claimed')) is not bool):
            return _unknown('claim')
        if not row['claimed']:
            self._remember('claim', None)
        return {k: row[k] for k in ('userId', 'utcDay', 'claimed')}

    def list_images(self, limit, sort, period):
        if type(limit) is not int or not 1 <= limit <= 200 or sort != 'Newest' or period != 'Month':
            raise client.ClientError('bad_param')
        data = self._optional('images', {'limit': limit, 'sort': sort, 'period': period, 'nsfw': 'false'})
        rows = data.get('items')
        if type(rows) is not list or len(rows) > limit:
            return _unknown('react')
        items, seen, absent = [], set(), set()
        for row in rows:
            if type(row) is not dict or not buzz._id(row.get('id')) or row['id'] in seen:
                return _unknown('react')
            seen.add(row['id'])
            # Explicit JSON null only. Missing field, aggregate counts and a different
            # viewer's reaction are never an assertion that this viewer has none.
            if (not self._mine(row.get('viewerId')) or not buzz._id(row.get('userId'))
                    or row['userId'] == self._uid or 'viewerReaction' not in row
                    or row['viewerReaction'] not in (None, 'Like')):
                continue
            items.append({k: row[k] for k in ('id', 'userId', 'viewerId', 'viewerReaction')})
            if row['viewerReaction'] is None:
                absent.add(row['id'])
        if absent:
            self._remember('react', absent)
        return {'items': items, 'manual': manual_entry('react')} if items else _unknown('react')

    def get_following_users(self):
        data = self._optional('user.getFollowingUsers')
        rows = data.get('items')
        if (not self._mine(data.get('userId')) or data.get('complete') is not True or not _no_more(data)
                or type(rows) is not list or data.get('totalCount', len(rows)) != len(rows)):
            return _unknown('follow')
        items, ids, names = [], set(), set()
        for row in rows:
            if type(row) is not dict or not buzz._id(row.get('id')):
                return _unknown('follow')
            name = normalize.text(row.get('username'), 64)
            if (not name or name != row['username'] or not name.isprintable()
                    or row['id'] in ids or name.casefold() in names):
                return _unknown('follow')
            ids.add(row['id'])
            names.add(name.casefold())
            items.append({'id': row['id'], 'username': name})
        self._remember('follow', (ids, names))
        return {'userId': data['userId'], 'complete': True, 'items': items}

    def _consume(self, kind):
        proof, self._proof = self._proof, None
        if (self._spent or not proof or proof[0] != kind or self._day != _today()
                or time.monotonic() >= proof[2]):
            raise client.ClientError('state_unknown')
        self._spent = True
        return proof[1]

    def _send(self, kind, payload):
        result = self._request(_WRITES[kind], payload)
        if result is False or (type(result) is dict and ('error' in result or result.get('ok') is False)):
            raise client.ClientError('upstream')
        # No theoretical payout or success flag. Buzz re-reads state and transactions.

    def claim_daily_boost_reward(self):
        self._consume('claim')
        self._send('claim', None)

    def toggle_reaction(self, entity_id, entity_type, reaction):
        absent = self._consume('react')
        if not buzz._id(entity_id) or entity_id not in absent or entity_type != 'image' or reaction != 'Like':
            raise client.ClientError('state_unknown')
        self._send('react', {'entityId': entity_id, 'entityType': 'image', 'reaction': 'Like'})

    def toggle_follow(self, target_user_id, username):
        ids, names = self._consume('follow')
        if (not buzz._id(target_user_id) or target_user_id == self._uid or target_user_id in ids
                or not buzz._text(username, 64) or normalize.text(username, 64) != username
                or username.casefold() in names):
            raise client.ClientError('state_unknown')
        creator = self._request('user.getCreator', {'username': username})
        if (type(creator) is not dict or not buzz._id(creator.get('id')) or creator['id'] != target_user_id
                or self._day != _today()):
            raise client.ClientError('identity_unknown')
        self._send('follow', {'targetUserId': target_user_id, 'username': username})
