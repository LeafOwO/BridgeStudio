"""Blue Buzz: explicit, local confirmation only. No networking or scheduling at import.

A transport must positively attest viewer state (see _proof). An ordinary public
image list or a list of reward transactions is NOT such an attestation.
"""
import hashlib
import math
import secrets
import sqlite3
import threading
import time
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from agentbridge import sqlite_util


_LEDGER_SCHEMA = ('CREATE TABLE IF NOT EXISTS actions (digest TEXT PRIMARY KEY, owner TEXT NOT NULL, '
                  'state TEXT NOT NULL, changed REAL NOT NULL)')


def _ensure_ledger_schema(db, path):
    sqlite_util.ensure_schema(db, path, 'buzz.actions', lambda conn: conn.execute(_LEDGER_SCHEMA))


_KINDS = ('claim', 'react', 'follow')
_REWARDS = {
    'For claiming daily boost rewards': 'claim',
    'For encouraging others to post content': 'react',
    'For first 3 people that you follow each day': 'follow',
}
_DISPLAY = ('generation-feedback', 'firstDailyPost', 'remixAccept', 'reportAccepted',
            'userReferred', 'stickerPlacementAccepted', 'collectedContent', 'goodContent',
            'imagePostedToModel')
_IMPACT = {'claim': '领取本账号当日奖励', 'react': '在所选图片留下 Like 反应',
           'follow': '本账号将关注所选作者'}


def _blocked(reason):
    return {'status': 'blocked', 'blocked': [reason]}


def _error(exc):
    # Never forward exception text, URLs, headers, raw transport objects or secrets.
    if isinstance(exc, TimeoutError):
        return 'timeout'
    if isinstance(exc, ConnectionError):
        return 'disconnected'
    if getattr(exc, 'status', None) == 429 or getattr(exc, 'status_code', None) == 429:
        return 'rate_limit'
    return {'AuthError': 'auth', 'RateLimitError': 'rate_limit',
            'UnknownResult': 'unknown_result'}.get(type(exc).__name__, 'upstream_error')


def _text(value, limit=128):
    return type(value) is str and 0 < len(value) <= limit and value.isprintable() and value.strip() == value


def _id(value):
    return type(value) is int and 0 < value < 2**53


def _targets(body):
    if type(body) is not dict or body.keys() - {'account_id', 'host', 'targets'}:
        return None
    if not _text(body.get('account_id')) or body.get('host', 'com') != 'com':
        return None
    targets = body.get('targets', {})
    if type(targets) is not dict or targets.keys() - {'images', 'authors'}:
        return None
    images, authors = targets.get('images', []), targets.get('authors', [])
    if type(images) is not list or type(authors) is not list or len(images) + len(authors) > 64:
        return None
    if not all(map(_id, images)) or len(set(images)) != len(images):
        return None
    result = [('claim', 0, '')] + [('react', n, '') for n in images]
    ids, names = set(), set()
    for a in authors:
        if type(a) is not dict or set(a) != {'id', 'username'} or not _id(a['id']) or not _text(a['username'], 64):
            return None
        uid, name = a['id'], a['username']
        if uid in ids or name.casefold() in names:
            return None
        ids.add(uid)
        names.add(name.casefold())
        result.append(('follow', uid, name))
    return result


def _day(now):
    return datetime.fromtimestamp(now, timezone.utc).date().isoformat()


def _hash(text):
    return hashlib.sha256(text.encode('ascii')).hexdigest()


def _rewards(rows):
    complete = True
    if type(rows) is dict:
        complete = rows.get('complete') is True and not rows.get('nextCursor')
        rows = rows.get('transactions')
    if type(rows) is not list:
        return {'complete': False, 'by_action': {}, 'count': None}
    amounts = dict.fromkeys(_KINDS, 0)
    for row in rows:
        if type(row) is not dict or type(row.get('amount')) not in (int, float) or not math.isfinite(row['amount']):
            complete = False
            continue
        if row['amount'] <= 0 or row.get('toAccountType') != 'blue' or row.get('fromAccountType') == 'blue':
            continue
        desc = row.get('description')
        kind = _REWARDS.get(desc.removeprefix('Buzz Reward:').strip()) if type(desc) is str else None
        if kind:
            amounts[kind] += row['amount']
    return {'complete': complete and len(rows) < 200, 'by_action': amounts, 'count': len(rows)}


def _proof(client, uid, day, target, cache):
    """True = already set, False = explicitly absent, None = no safe proof."""
    kind, number, name = target
    if kind not in cache:
        if kind == 'claim':
            # get_claim_status 需要客户端已绑定目标 UTC 日；对账时是新客户端，
            # 先用当日交易列表完成绑定（不完整时 get_claim_status 会保守返回 unknown）。
            if getattr(client, '_day', None) != day and cache.get('__day__') != day:
                try:
                    client.transactions_of_day(day)
                except Exception:  # noqa: BLE001 - 对账拿不到证据时保持 unknown
                    pass
                cache['__day__'] = day
            cache[kind] = client.get_claim_status('dailyBoost')
        elif kind == 'react':
            cache[kind] = client.list_images(200, 'Newest', 'Month')
        else:
            cache[kind] = client.get_following_users()
    data = cache[kind]
    if type(data) is not dict or data.get('blocked') or data.get('state') == 'unknown':
        return None
    if kind == 'claim':
        if (_id(data.get('userId')) and data['userId'] == uid and data.get('utcDay') == day
                and type(data.get('claimed')) is bool):
            return data['claimed']
        return None
    rows = data.get('items')
    if type(rows) is not list or not all(type(row) is dict and _id(row.get('id')) for row in rows):
        return None
    matches = [row for row in rows if row['id'] == number]
    if kind == 'react':
        if len(matches) != 1:
            return None
        row = matches[0]
        if (not _id(row.get('viewerId')) or row['viewerId'] != uid or not _id(row.get('userId'))
                or row['userId'] == uid or 'viewerReaction' not in row):
            return None
        return {None: False, 'Like': True}.get(row['viewerReaction']) if (
            row['viewerReaction'] is None or type(row['viewerReaction']) is str) else None
    if (number == uid or not _id(data.get('userId')) or data['userId'] != uid
            or data.get('complete') is not True or data.get('nextCursor') is not None
            or data.get('hasMore', False) is not False or data.get('totalCount', len(rows)) != len(rows)
            or not all(_text(row.get('username'), 64) for row in rows)):
        return None
    same_name = [row for row in rows if row['username'].casefold() == name.casefold()]
    if not matches and not same_name:
        return False
    return True if len(matches) == 1 and matches == same_name else None


class Buzz:
    SCAN_TTL = 120
    TICKET_TTL = 60

    def __init__(self, client_factory, secret_provider, ledger_path, clock=None, *,
                 allow_side_effects=False, revision_provider=None):
        self._factory, self._secret = client_factory, secret_provider
        self._revision = revision_provider
        self._path = Path(ledger_path).absolute()
        self._clock = clock or time.time
        self._enabled = allow_side_effects is True
        self._lock = threading.RLock()
        self._busy = threading.Lock()
        # Execution ticket and non-execution receipt ID are separate capabilities.
        self._scans, self._runs, self._receipts = {}, {}, {}

    def _now(self):
        value = self._clock()
        return value.timestamp() if isinstance(value, datetime) else float(value)

    def _rev(self, account, host):
        value = self._revision(account, host) if self._revision else None
        return value if _text(value) or (type(value) is int and value >= 0) else None

    def _client(self, account, host):
        key = self._secret(account, host)
        if not key:
            raise ValueError('unavailable')
        return self._factory(key, host, 15)

    def _guard(self, plan):
        if not self._enabled:
            return 'side_effects_disabled'
        now = self._now()
        if not plan['created'] <= now < plan['expires'] or _day(now) != plan['day']:
            return 'expired'
        if plan['rev'] is None or self._rev(*plan['account']) != plan['rev']:
            return 'revision_changed'
        return None

    def _prune(self, now):
        for key, plan in list(self._scans.items()):
            if now >= plan['expires']:
                del self._scans[key]
        for key, run in list(self._runs.items()):
            if run['status'] != 'running' and now > run['expires'] + 600:
                self._receipts.pop(run.get('run_id'), None)
                del self._runs[key]

    def scan(self, body):
        targets = _targets(body)
        if targets is None:
            return _blocked('bad_request')
        account = body['account_id'], body.get('host', 'com')
        now = self._now()
        day = _day(now)
        try:
            rev = self._rev(*account)
            if rev is None:
                return _blocked('revision_unavailable')
            client = self._client(*account)
            uid = client.me().get('id')
            if not _id(uid):
                return _blocked('identity_unknown')
            balances = client.get_buzz_account()
            if type(balances) is dict:
                balances = balances.get('accounts')
            blue = [b.get('balance') for b in balances if type(b) is dict and b.get('accountType') == 'blue'] if type(balances) is list else []
            balance = blue[0] if len(blue) == 1 and type(blue[0]) in (int, float) and math.isfinite(blue[0]) else None
            rewards = _rewards(client.transactions_of_day(day))
            conflicts = self._conflicts(uid, day, targets)
            tasks, eligible, cache = [], {}, {}
            labels = {'claim': '每日领取', 'react': '图片反应', 'follow': '关注作者'}
            for target in targets:
                kind, number, name = target
                state = _proof(client, uid, day, target, cache)
                reason = self._reason(kind, state, rewards) or conflicts.get(target)
                action_id = secrets.token_hex(12)
                summary = {'claim': f'账号 #{uid} · UTC {day}',
                           'react': f'图片 #{number} · Like',
                           'follow': f'作者 #{number} · {name}'}[kind]
                task = dict(action_id=action_id, type=kind, kind=kind, label=labels[kind],
                            planned_count=1 if reason is None else 0, target_summary=summary,
                            side_effect=_IMPACT[kind], impact=_IMPACT[kind], checked=False,
                            doable=reason is None,
                            state='unknown' if state is None else ('already_set' if state else 'absent'),
                            blocked=reason, reason=reason)
                if kind == 'react':
                    task.update(image_id=number, reaction='Like')
                elif kind == 'follow':
                    task.update(author_id=number, username=name)
                tasks.append(task)
                if reason is None:
                    eligible[action_id] = (target, task.copy())
            if self._rev(*account) != rev or _day(self._now()) != day:
                return _blocked('scan_changed')
        except Exception as exc:
            return _blocked(_error(exc))
        scan_id = secrets.token_urlsafe(24)
        expires = now + self.SCAN_TTL
        with self._lock:
            self._prune(now)
            if len(self._scans) >= 128:
                return _blocked('capacity')
            if eligible:
                self._scans[scan_id] = dict(account=account, uid=uid, rev=rev, day=day, created=now,
                                             expires=expires, eligible=eligible)
        return dict(status='ready' if eligible else 'blocked', scan_id=scan_id, account_revision=rev,
                    user_id=uid, utc_day=day, expires_at=expires, balance_blue=balance, rewards=rewards,
                    capabilities={k: any(target[0] == k for target, _ in eligible.values()) for k in _KINDS},
                    tasks=tasks, display_only=list(_DISPLAY),
                    blocked=[{'action_id': t['action_id'], 'reason': t['blocked']} for t in tasks if t['blocked']])

    def _reason(self, kind, state, rewards):
        if state is None:
            return 'state_unknown'
        if state or (kind == 'claim' and rewards['by_action'].get(kind, 0) > 0):
            return 'already_set'
        if not rewards['complete']:
            return 'transactions_incomplete'
        return None if self._enabled else 'side_effects_disabled'

    def confirm(self, body):
        if (type(body) is not dict or set(body) != {'scan_id', 'actions', 'confirm'}
                or body['confirm'] is not True or not _text(body['scan_id'])
                or type(body['actions']) is not list or not 1 <= len(body['actions']) <= 65):
            return _blocked('bad_confirmation')
        selected = []
        for action in body['actions']:
            if (type(action) is not dict or set(action) != {'action_id', 'checked'}
                    or action['checked'] is not True or not _text(action['action_id'])
                    or action['action_id'] in selected):
                return _blocked('bad_selection')
            selected.append(action['action_id'])
        with self._lock:
            plan = self._scans.get(body['scan_id'])
            if not plan or not all(i in plan['eligible'] for i in selected):
                return _blocked('invalid_scan_or_target')
            try:
                reason = self._guard(plan)
            except Exception:
                reason = 'revision_unavailable'
            if reason:
                del self._scans[body['scan_id']]
                return _blocked(reason)
            self._prune(self._now())
            if len(self._runs) >= 256:
                return _blocked('capacity')
            del self._scans[body['scan_id']]
            targets = {i: plan['eligible'][i][0] for i in selected}
            tasks = [plan['eligible'][i][1].copy() for i in selected]
            conflicts = self._conflicts(plan['uid'], plan['day'], targets.values())
            if conflicts:
                return _blocked(next(iter(conflicts.values())))
            ticket = secrets.token_urlsafe(32)
            run_id = 'buzz-' + secrets.token_hex(16)
            now = self._now()
            expires = min(plan['expires'], now + self.TICKET_TTL)
            run = dict(plan, eligible=targets, created=now, expires=expires, run_id=run_id,
                       status='confirmed', canceled=False,
                       items=[dict(task, status='planned') for task in tasks])
            self._runs[ticket] = run
            self._receipts[run_id] = run
            return dict(status='confirmed', ticket=ticket, run_id=run_id, expires_at=expires,
                        account_revision=plan['rev'], utc_day=plan['day'], actions=selected, tasks=tasks)

    @staticmethod
    def _ticket(body):
        if type(body) is dict and set(body) == {'ticket'} and _text(body['ticket']):
            return body['ticket']
        return None

    @staticmethod
    def _view(run):
        tasks = [dict(item) for item in run['items']]
        for task in tasks:
            if task['status'] == 'pending':
                task['status'] = 'running'
            if task['status'] == 'blocked':
                task.update(blocked=task['reason'], doable=False)
        blocked = [{'action_id': item['action_id'], 'reason': item.get('reason')}
                   for item in tasks if item['status'] == 'blocked']
        actions = [{k: item[k] for k in ('action_id', 'status', 'reason', 'observed_delta') if k in item}
                   for item in run['items']]
        return dict(status=run['status'], run_id=run['run_id'], canceled=run['canceled'],
                    unknown=any(item.get('status') == 'unknown' for item in tasks),
                    blocked=blocked, tasks=tasks, actions=actions)

    def status(self, body):
        if type(body) is not dict or set(body) != {'run_id'} or not _text(body['run_id'], 160):
            return _blocked('invalid_ticket')
        with self._lock:
            self._prune(self._now())
            run = self._receipts.get(body['run_id'])
            if not run:
                return _blocked('invalid_ticket')
            if run['status'] == 'confirmed' and self._now() >= run['expires']:
                run['status'] = 'expired'
                for item in run['items']:
                    item['status'] = 'expired'
            return self._view(run)

    def cancel(self, body):
        with self._lock:
            run = self._runs.get(self._ticket(body))
            if not run:
                return _blocked('invalid_ticket')
            if run['status'] in ('confirmed', 'running'):
                run['canceled'] = True
                if run['status'] == 'confirmed':
                    run['status'] = 'canceled'
                for item in run['items']:
                    if item['status'] == 'planned':
                        item['status'] = 'canceled'
            return self._view(run)

    @staticmethod
    def _digest(owner, day, target):
        # No social action is made safe to replay by changing UTC day or credentials.
        kind, number, _ = target
        return _hash(f"{owner}:{kind}:{day if kind == 'claim' else number}")

    def _conflicts(self, uid, day, targets):
        # Read only. The same constraints are enforced under BEGIN IMMEDIATE before a write.
        owner = _hash(str(uid))
        tokens = {self._digest(owner, day, t): t for t in targets}
        try:
            if not self._path.exists():
                return {}
            with closing(sqlite_util.connect(self._path, readonly=True, timeout=5.0)) as db:
                if db.execute("SELECT 1 FROM actions WHERE owner=? AND state='pending'", (owner,)).fetchone():
                    return {t: 'ledger_conflict' for t in tokens.values()}
                marks = ','.join('?' for _ in tokens)
                rows = db.execute(f"SELECT digest FROM actions WHERE state!='not_sent' AND digest IN ({marks})", tuple(tokens))
                return {tokens[token]: 'ledger_conflict' for token, in rows}
        except (OSError, sqlite3.Error):
            return {t: 'ledger_unavailable' for t in tokens.values()}

    def reconcile(self, body):
        """显式人工对账：用 `_proof()` 核对账号真实状态，解锁陈旧 pending/unknown。

        绝不自动重发；只更新账本状态：已设置 -> succeeded，明确未设置 -> not_sent，
        无法证明 -> 保持 unknown 等待下次对账。返回仅含数量，不回传目标/账号信息。
        """
        targets = _targets(body)
        if targets is None:
            return _blocked('bad_request')
        account = body['account_id'], body.get('host', 'com')
        now = self._now()
        today = _day(now)
        try:
            client = self._client(*account)
            uid = client.me().get('id')
            if not _id(uid):
                return _blocked('identity_unknown')
            owner = _hash(str(uid))
            if not self._path.exists():
                rows = []
            else:
                with closing(sqlite_util.connect(self._path, readonly=True, timeout=5.0)) as db:
                    rows = db.execute(
                        "SELECT digest,state,changed FROM actions "
                        "WHERE owner=? AND state IN ('pending','unknown')", (owner,)
                    ).fetchall()
            if not rows:
                return {'status': 'ok', 'checked': 0, 'updated': 0, 'remaining': 0,
                        'succeeded': 0, 'not_sent': 0, 'unknown': 0}
            cache, updates = {}, []
            unresolved = 0
            for digest, state, changed in rows:
                stamp = float(changed or now)
                days = list(dict.fromkeys(
                    (today, _day(stamp), _day(stamp - 86400), _day(stamp + 86400))))
                matched = None
                for target in targets:
                    kind = target[0]
                    if kind == 'claim':
                        for day in days:
                            if self._digest(owner, day, target) == digest:
                                matched = (day, target)
                                break
                    elif self._digest(owner, today, target) == digest:
                        matched = (today, target)
                    if matched:
                        break
                if matched is None:
                    unresolved += 1
                    continue
                day, target = matched
                state_now = _proof(client, uid, day, target, cache)
                if state_now is True:
                    updates.append((digest, 'succeeded'))
                elif state_now is False:
                    updates.append((digest, 'not_sent'))
                else:
                    unresolved += 1
            if updates:
                with closing(sqlite_util.connect(self._path, timeout=5.0)) as db:
                    db.execute('PRAGMA synchronous=FULL')
                    _ensure_ledger_schema(db, self._path)
                    with sqlite_util.immediate_tx(db):
                        for digest, new_state in updates:
                            db.execute(
                                "UPDATE actions SET state=?,changed=? WHERE digest=? AND owner=? "
                                "AND state IN ('pending','unknown')",
                                (new_state, self._now(), digest, owner),
                            )
            succeeded = sum(1 for _, st in updates if st == 'succeeded')
            not_sent = sum(1 for _, st in updates if st == 'not_sent')
            remaining = len(rows) - len(updates)
            return {'status': 'ok' if remaining == 0 else 'partial', 'checked': len(rows),
                    'updated': len(updates), 'remaining': remaining,
                    'succeeded': succeeded, 'not_sent': not_sent, 'unknown': remaining}
        except (OSError, sqlite3.Error):
            return _blocked('ledger_unavailable')
        except Exception as exc:
            return _blocked(_error(exc))

    def _ledger(self, run, target, finish=None):
        owner = _hash(str(run['uid']))
        token = self._digest(owner, run['day'], target)
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite_util.connect(self._path, timeout=5.0)) as db:
            db.execute('PRAGMA synchronous=FULL')
            _ensure_ledger_schema(db, self._path)
            with sqlite_util.immediate_tx(db):
                if finish is None:
                    db.execute("DELETE FROM actions WHERE digest=? AND state='not_sent'", (token,))
                    if db.execute("SELECT 1 FROM actions WHERE digest=? OR (owner=? AND state='pending')",
                                  (token, owner)).fetchone():
                        return False
                    db.execute("INSERT INTO actions VALUES (?,?,'pending',?)", (token, owner, self._now()))
                else:
                    row = db.execute("UPDATE actions SET state=?,changed=? WHERE digest=? AND state='pending'",
                                     (finish, self._now(), token))
                    if row.rowcount != 1:
                        raise RuntimeError('ledger_changed')
        return True

    def _step(self, run, item):
        target = run['eligible'][item['action_id']]
        kind, number, name = target
        try:
            reason = self._guard(run)
            if reason:
                return 'blocked', reason
            client = self._client(*run['account'])
            uid = client.me().get('id')
            if not _id(uid) or uid != run['uid']:
                return 'blocked', 'identity_changed'
            before = _rewards(client.transactions_of_day(run['day']))
            state = _proof(client, uid, run['day'], target, {})
            reason = self._reason(kind, state, before) or self._guard(run)
            if reason:
                return 'blocked', reason
        except Exception as exc:
            return 'blocked', _error(exc)
        with self._lock:
            if run['canceled']:
                return 'canceled', 'canceled'
            try:
                if not self._ledger(run, target):
                    return 'blocked', 'ledger_conflict'
            except Exception:
                return 'blocked', 'ledger_unavailable'
            # Account changes may race with the disk commit. Invalidate the ticket
            # before sending; never turn a failure during dispatch into an automatic retry.
            try:
                reason = self._guard(run)
            except Exception:
                reason = 'revision_unavailable'
            if reason:
                try:
                    self._ledger(run, target, 'not_sent')
                except Exception:
                    return 'blocked', 'ledger_unavailable'
                return 'blocked', reason
            item['status'] = 'pending'
        result, reason = 'unknown', 'unverified'
        try:
            if kind == 'claim':
                response = client.claim_daily_boost_reward()
            elif kind == 'react':
                response = client.toggle_reaction(number, 'image', 'Like')
            else:
                response = client.toggle_follow(number, name)
            if response is False or (isinstance(response, dict) and ('error' in response or response.get('ok') is False)):
                reason = 'upstream_rejected'
            else:
                after_state = _proof(client, uid, run['day'], target, {})
                after = _rewards(client.transactions_of_day(run['day']))
                if self._rev(*run['account']) != run['rev']:
                    reason = 'revision_changed'
                elif after_state is True and after['complete']:
                    result, reason = 'succeeded', None
                    # Observed day/category delta, not a claim of attributable payout.
                    with self._lock:
                        item['observed_delta'] = after['by_action'][kind] - before['by_action'][kind]
        except Exception as exc:
            reason = _error(exc)
        try:
            self._ledger(run, target, result)
        except Exception:
            return 'unknown', 'ledger_unavailable'
        return result, reason

    def execute(self, body):
        if not self._busy.acquire(blocking=False):
            return _blocked('busy')
        try:
            with self._lock:
                run = self._runs.get(self._ticket(body))
                if not run or run['status'] != 'confirmed':
                    return _blocked('invalid_or_used_ticket')
                run['status'] = 'running'
            for item in run['items']:
                with self._lock:
                    if run['canceled']:
                        break
                status, reason = self._step(run, item)
                with self._lock:
                    if item['status'] != 'canceled':
                        item.update(status=status, reason=reason)
                if status != 'succeeded':
                    break
            with self._lock:
                for item in run['items']:
                    if item['status'] == 'planned':
                        item['status'] = 'skipped'
                states = {item['status'] for item in run['items']}
                if 'succeeded' in states:
                    run['status'] = 'succeeded' if len(states) == 1 else 'partial'
                else:
                    run['status'] = 'unknown' if 'unknown' in states else ('canceled' if run['canceled'] else 'blocked')
                return self._view(run)
        finally:
            self._busy.release()
