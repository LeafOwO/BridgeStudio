"""Civitai Hub: fixed-origin metadata, prompt reuse and explicit account actions."""
from __future__ import annotations

import base64
import os
import re
import secrets
import threading
import time

from agentbridge.output import CliError
from agentbridge.win_dpapi import dpapi as _shared_dpapi

from . import assets, buzz, client, daily, media
from .generate import GenerationService

PLUGIN_ID = "civitai_hub"
_HOSTS = {"civitai.com": "com", "civitai.red": "red", "com": "com", "red": "red"}
_HOST_NAMES = {"com": "civitai.com", "red": "civitai.red"}
_KEY_RE = re.compile(r"[!-~]{1,1024}")
_TICKET_TTL = 15 * 60


def _host(value):
    value = str(value or "").strip().lower()
    if value not in _HOSTS:
        raise CliError("bad_param", "来源站点必须是 civitai.com 或 civitai.red。")
    return _HOSTS[value]


def _text(value, limit=256):
    if not isinstance(value, str) or len(value) > limit or "\x00" in value or not value.isprintable():
        raise CliError("bad_param", "文本参数无效或过长。")
    return value.strip()


def _positive_id(value):
    if type(value) is not int or not 0 < value < 2**53:
        raise CliError("bad_param", "资源 ID 无效。")
    return value


def _dpapi(value: bytes, host: str, decrypt=False) -> bytes:
    """Windows current-user DPAPI; the host is bound as entropy."""
    return _shared_dpapi(value, "civitai_hub:" + host, decrypt=decrypt)


def _page(result):
    current, total = result.get("page"), result.get("total_pages")
    cursor = result.get("next_cursor")
    return dict(page=current, total_pages=total, next_cursor=cursor,
                next_page=current + 1 if not cursor and current and total and current < total else None)


def _search_options(body, models=False):
    base = {"q", "allow_mirror", "sort", "period", "page", "cursor", "limit"}
    allowed = {"query", "types"} if models else {"keyword", "username", "model_id", "version_id", "has_prompt"}
    if not isinstance(body, dict) or body.keys() - base - allowed:
        raise CliError("bad_param", "检索参数无效。")
    mirror = body.get("allow_mirror", False)
    if type(mirror) is not bool:
        raise CliError("bad_param", "镜像回退开关必须是布尔值。")
    field = "query" if models else "keyword"
    params = {k: v for k, v in body.items() if k not in ("q", field, "allow_mirror") and v not in (None, "")}
    if params.get("types") == []:
        params.pop("types")
    for k in ("model_id", "version_id", "page", "limit"):
        if k in params:
            v = params[k]
            params[k] = _positive_id(int(v) if isinstance(v, str) and re.fullmatch(r"[0-9]{1,16}", v) else v)
    query = _text(body.get(field) or body.get("q", ""), 128)
    if query:
        # Civitai rejects even page=1 with a model name. Use the returned cursor thereafter.
        if models and "page" in params:
            if params["page"] != 1 or "cursor" in params:
                raise CliError("bad_param", "按名称查模型时请用站点返回的游标翻页。")
            params.pop("page")
        params[field] = query
    return params, mirror


def _fetch(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except client.ClientError as exc:
        message = {"bad_param": "检索参数无效。", "rate_limited": "站点请求受限，请稍后再试。",
                   "unauthorized": "官方账号验证已失效，请重新配置。", "forbidden": "站点拒绝了此请求。",
                   "network": "站点连接失败，请检查网络。", "server": "站点暂时不可用。"}
        raise CliError(exc.code, message.get(exc.code, "站点未返回可用数据。")) from None


class Hub:
    def __init__(self, ctx):
        self.ctx = ctx
        self.store = ctx.store
        self.lock = threading.RLock()
        self.key = ""
        self.account = None
        self.tickets = {}
        self.generation = GenerationService(self.resolve_ticket)
        self.buzz = buzz.Buzz(self._buzz_factory, self._secret_for, ctx.state_dir("civitai_hub") / "buzz.sqlite3",
                              allow_side_effects=True, revision_provider=self._revision_for)
        self.closed = False
        self._load()

    def _load(self):
        data = self.store.all()
        port = data.get("proxy_port", 0)
        self.proxy_port = port if type(port) is int and 1024 <= port <= 65535 else 0
        client.set_proxy_port(self.proxy_port)
        account = data.get("account") if isinstance(data, dict) else None
        self.account = account if isinstance(account, dict) else None
        if self.account and self.account.get("host") == "com" and self.account.get("protected"):
            try:
                raw = base64.b64decode(self.account["protected"], validate=True)
                self.key = _dpapi(raw, self.account.get("host", "com"), True).decode("ascii")
            except Exception:
                self.key = ""

    def retire(self):
        with self.lock:
            self.closed = True
            self.key = ""
            self.tickets.clear()

    def _secret(self):
        with self.lock:
            return self.key

    def _secret_for(self, account_id, host):
        with self.lock:
            if not self.account or str(self.account.get("account_id")) != str(account_id):
                return ""
            if not self.key or host != "com" or self.account.get("host") != host:
                return ""
            return self.key

    def _revision_for(self, account_id, host):
        with self.lock:
            if not self.account or str(self.account.get("account_id")) != str(account_id):
                return None
            if not self.key or host != "com" or self.account.get("host") != host or not self.account.get("verified"):
                return None
            return self.account.get("revision")

    def _buzz_factory(self, key, host, timeout):
        return daily.BuzzClient(key, host, timeout)

    def _public_status(self):
        a = self.account or {}
        return {
            "proxy_port": self.proxy_port,
            "configured": bool(self.key),
            "verified": bool(self.key and a.get("verified")),
            "verified_at": a.get("verified_at") if self.key else None,
            "remembered": bool(self.key and a.get("protected")),
            "fallback": bool(a.get("fallback") or (a.get("protected") and not self.key)),
            "host": a.get("host", "com"),
            "account_id": str(a["account_id"]) if self.key and a.get("account_id") else None,
            "username": a.get("username", ""),
            "key_mask": "••••••••" if self.key else "",
            "revision": a.get("revision", ""),
            "scopes": a.get("scopes", []),
        }

    def status(self):
        with self.lock:
            return self._public_status()

    def settings(self, body=None):
        if body is None:
            return self.status()
        if isinstance(body, dict) and set(body) == {"proxy_port"}:
            port = body["proxy_port"]
            if type(port) is not int or (port != 0 and not 1024 <= port <= 65535):
                raise CliError("bad_param", "请输入 1024 到 65535 之间的端口，或填 0 直连。")
            with self.lock:
                self.store.set("proxy_port", port)
                client.set_proxy_port(port)
                self.proxy_port = port
                return self._public_status()
        if not isinstance(body, dict) or set(body) - {"host", "key", "remember", "clear_key"}:
            raise CliError("bad_param", "账号设置字段无效。")
        host = _host(body.get("host", "com"))
        clear = body.get("clear_key", False)
        remember = body.get("remember", False)
        if type(clear) is not bool or type(remember) is not bool:
            raise CliError("bad_param", "clear_key 和 remember 必须是布尔值。")
        key = body.get("key", "")
        if host != "com" or not isinstance(key, str) or (key and not _KEY_RE.fullmatch(key)):
            raise CliError("bad_param", "请使用官方 API Key。")
        with self.lock:
            previous = self.account
        if clear:
            if key or remember:
                raise CliError("bad_param", "清除请求不能包含新密钥。")
            account = {"host": host, "revision": secrets.token_hex(16)}
        else:
            if not key:
                raise CliError("bad_param", "请输入 API Key；清除时请使用清除按钮。")
            try:
                identity = client.me(key=key)
            except client.ClientError as exc:
                if exc.code in ("unauthorized", "forbidden"):
                    raise CliError("invalid_key", "官方 API Key 验证失败，未保存。") from None
                raise CliError("unavailable", "官方验证服务暂时不可用，未保存。") from None
            if not identity.get("id"):
                raise CliError("invalid_key", "官方未返回有效账号编号，未保存。")
            account = dict(host=host, account_id=str(identity["id"]), username=identity.get("username", ""),
                           verified=True, verified_at=int(time.time()), revision=secrets.token_hex(16))
            if remember:
                try:
                    account["protected"] = base64.b64encode(_dpapi(key.encode("ascii"), host)).decode("ascii")
                except OSError:
                    account["fallback"] = True
        with self.lock:
            if self.closed or previous is not self.account:
                raise CliError("stale", "账号已变化，请刷新后重试。")
            # A session-only key supersedes any previous remembered credential.
            self.store.set("account", account if account.get("protected") else {})
            self.key, self.account = key, account
            self.tickets.clear()
            return self._public_status()

    def _source_code(self, site):
        return "com" if site == client.OFFICIAL else "red"

    def _image_public(self, image, ticket, expires, has_media):
        source = image.get("source") or {}
        site = self._source_code(source.get("site"))
        fields = image.get("fields") or {}
        model_id, version_id = source.get("model_id"), source.get("version_id")
        return {
            "id": image.get("id"), "source": source, "source_site": site,
            "source_url": f"https://{_HOST_NAMES[site]}/images/{image.get('id')}",
            "created_at": image.get("created_at", ""),
            "title": f"作品 #{image.get('id')}", "creator": image.get("username", ""),
            "positive": fields.get("positive", ""), "negative": fields.get("negative", ""),
            "sampler": fields.get("sampler") or {}, "size": fields.get("size") or [],
            "model": {"name": fields.get("model", ""), "base_model": image.get("base_model", ""),
                      "model_id": model_id, "version_id": version_id},
            "groups": fields.get("groups") or [], "has_prompt": bool(image.get("has_prompt")),
            "image_ticket": ticket, "preview_ticket": ticket if has_media else None, "expires_at": expires,
            "warnings": [] if image.get("has_prompt") else [fields.get("warning", "该作品没有正向提示词")],
        }

    def _ticket(self, image, url):
        now = time.time()
        ticket = secrets.token_urlsafe(24)
        expires = now + _TICKET_TTL
        fields = image.get('fields', {})
        chars = len(fields.get('positive', '')) + len(fields.get('negative', ''))
        with self.lock:
            total = chars + sum(row['chars'] for row in self.tickets.values())
            while self.tickets:
                first = next(iter(self.tickets))
                if total <= 16 * 1024 * 1024 and len(self.tickets) < 512 and self.tickets[first]["expires"] > now:
                    break
                total -= self.tickets.pop(first)['chars']
            self.tickets[ticket] = {"image": image, "url": url, "expires": expires, "chars": chars}
        return ticket, expires

    def search_images(self, body):
        params, mirror = _search_options(body)
        media_urls = {}
        with self.lock:
            key, account = self.key, self.account
        result = _fetch(client.images, params, key=key, allow_mirror=mirror,
                        on_media=lambda site, iid, url: media_urls.__setitem__((site, iid), url))
        items = []
        with self.lock:
            if self.closed or account is not self.account:
                raise CliError("stale", "账号已变化，请重新搜索。")
            for image in result["items"]:
                url = media_urls.get((image["source"]["site"], image["id"]))
                ticket, expires = self._ticket(image, url)
                items.append(self._image_public(image, ticket, expires, bool(url)))
        site = self._source_code(result["site"])
        return dict(site=site, source=site, items=items, **_page(result))

    def search_models(self, body):
        params, mirror = _search_options(body, models=True)
        result = _fetch(client.models, params, key=self._secret(), allow_mirror=mirror)
        site = self._source_code(result["site"])
        items = [dict(row, source_site=site, model_id=row["id"],
                      source_url=f"https://{_HOST_NAMES[site]}/models/{row['id']}") for row in result["items"]]
        return dict(site=site, source=site, items=items, **_page(result))

    def image(self, body):
        if not isinstance(body, dict) or set(body) != {"id", "source", "image_ticket"}:
            raise CliError("bad_param", "图片详情请求无效。")
        iid, ticket = _positive_id(body["id"]), body["image_ticket"]
        with self.lock:
            row = self.tickets.get(ticket) if isinstance(ticket, str) else None
            if not row or row["expires"] <= time.time():
                raise CliError("stale", "图片检索结果已过期，请重新搜索。")
            image = row["image"]
            if iid != image["id"] or body["source"] != image["source"]:
                raise CliError("ticket_invalid", "图卡与检索来源不一致。")
            return self._image_public(image, ticket, row["expires"], bool(row["url"]))

    def preview(self, query):
        raw = query.get("ticket") if isinstance(query, dict) else None
        ticket = raw[0] if isinstance(raw, list) and raw else raw
        if not isinstance(ticket, str):
            raise CliError("bad_param", "预览票据无效。")
        now = time.time()
        with self.lock:
            row = self.tickets.get(ticket)
            if not row or row["expires"] <= now or not row.get("url"):
                raise CliError("expired", "预览票据已过期或没有可用预览。")
            url = row["url"]
            cache = getattr(self, "_preview_cache", None)
            if cache is None:
                cache = self._preview_cache = {}
            cached = cache.get(url)
            if cached and cached[0] > now:
                return 200, {"Content-Type": "image/webp", "Cache-Control": "private, no-store",
                             "X-Content-Type-Options": "nosniff"}, cached[1]
        try:
            data = media.preview(url)
        except media.ClientError as exc:
            raise CliError(exc.code, "预览获取失败，请稍后重试。") from None
        with self.lock:
            cache = getattr(self, "_preview_cache", None)
            if cache is None:
                cache = self._preview_cache = {}
            if len(cache) >= 32:
                for key in sorted(cache, key=lambda k: cache[k][0])[: len(cache) - 31]:
                    cache.pop(key, None)
            cache[url] = (now + 600, data)
        return 200, {"Content-Type": "image/webp", "Cache-Control": "private, no-store",
                     "X-Content-Type-Options": "nosniff"}, data

    def resolve_ticket(self, ticket):
        with self.lock:
            row = self.tickets.get(ticket)
            if not row or row["expires"] <= time.time():
                return None
            if warning := row["image"].get("fields", {}).get("warning"):
                raise CliError("bad_param", warning)
            return dict(row["image"])

    def contribute(self, body):
        if not isinstance(body, dict) or not isinstance(body.get("image_ticket"), str):
            raise CliError("bad_param", "请选择有效图卡。")
        image = self.resolve_ticket(body["image_ticket"])
        if image is None:
            raise CliError("expired", "图卡票据已过期，请重新选择。")
        return assets.contribute(body, image, self.ctx.state_dir("civitai_hub"))


def _first_query(query, key):
    value = (query or {}).get(key)
    if isinstance(value, (list, tuple)):
        return value[0] if value else ""
    return value or ""


def _styles(query):
    body = {"q": _first_query(query, "q")}
    for name in ("offset", "limit"):
        value = _first_query(query, name)
        if value:
            if not re.fullmatch(r"[0-9]{1,9}", value):
                raise CliError("bad_param", "分页参数无效。")
            body[name] = int(value)
    return assets.styles(body)


def _guard(ctx, fn, *, write=False):
    def invoke(query=None, body=None):
        if ctx.current_role() != "admin" or not ctx.is_loopback():
            raise CliError("forbidden", "Civitai 中心只允许本机管理员访问。")
        if write:
            if not isinstance(body, dict):
                raise CliError("bad_param", "请提交 JSON 对象。")
            return fn(query or {}, body)
        return fn(query or {})
    invoke.local_browser_only = True
    return invoke


def _model_cover(payload):
    images = payload.get('images')
    if not isinstance(images, list) or len(images) > 32:
        raise CliError('bad_param', '模型预览清单无效。')
    for row in images:
        if isinstance(row, dict) and media.suitable(row) and media.valid_url(row.get('url')):
            try:
                data = media.preview(row['url'], edge=512)
            except media.ClientError as exc:
                raise CliError(exc.code, 'Civitai 封面读取失败。') from None
            return {'image': 'data:image/webp;base64,' + base64.b64encode(data).decode('ascii')}
    return {'image': ''}


def setup(ctx):
    hub = Hub(ctx)
    ctx.register_retire(hub.retire)
    ctx.register_static("/plugin/civitai_hub", "static")
    ctx.register_panel({"id": PLUGIN_ID, "title": "Civitai 中心", "icon": "◈", "order": 25})

    routes = {
        ("GET", "/api/civitai_hub/status"): _guard(ctx, lambda q: hub.status()),
        ("GET", "/api/civitai_hub/settings"): _guard(ctx, lambda q: hub.settings()),
        ("POST", "/api/civitai_hub/settings"): _guard(ctx, lambda q, b: hub.settings(b), write=True),
        ("POST", "/api/civitai_hub/images"): _guard(ctx, lambda q, b: hub.search_images(b), write=True),
        ("POST", "/api/civitai_hub/models"): _guard(ctx, lambda q, b: hub.search_models(b), write=True),
        ("POST", "/api/civitai_hub/image"): _guard(ctx, lambda q, b: hub.image(b), write=True),
        ("GET", "/api/civitai_hub/preview"): _guard(ctx, lambda q: hub.preview(q)),
        ("POST", "/api/civitai_hub/generate/preview"): _guard(ctx, lambda q, b: hub.generation.preview(b, remote=ctx.current_remote()), write=True),
        ("POST", "/api/civitai_hub/generate/submit"): _guard(ctx, lambda q, b: hub.generation.submit(b, remote=ctx.current_remote()), write=True),
        ("POST", "/api/civitai_hub/buzz/scan"): _guard(ctx, lambda q, b: hub.buzz.scan(b), write=True),
        ("POST", "/api/civitai_hub/buzz/confirm"): _guard(ctx, lambda q, b: hub.buzz.confirm(b), write=True),
        ("POST", "/api/civitai_hub/buzz/execute"): _guard(ctx, lambda q, b: hub.buzz.execute(b), write=True),
        ("GET", "/api/civitai_hub/buzz/status"): _guard(ctx, lambda q: hub.buzz.status({"run_id": _first_query(q, "run_id")})),
        ("POST", "/api/civitai_hub/buzz/cancel"): _guard(ctx, lambda q, b: hub.buzz.cancel(b), write=True),
        ("POST", "/api/civitai_hub/buzz/reconcile"): _guard(ctx, lambda q, b: hub.buzz.reconcile(b), write=True),
        ("GET", "/api/civitai_hub/libraries"): _guard(ctx, lambda q: assets.libraries()),
        ("POST", "/api/civitai_hub/libraries"): _guard(ctx, lambda q, b: assets.libraries(), write=True),
        ("GET", "/api/civitai_hub/styles"): _guard(ctx, _styles),
        ("POST", "/api/civitai_hub/styles"): _guard(ctx, lambda q, b: assets.styles(b), write=True),
        ("POST", "/api/civitai_hub/style_candidates"): _guard(ctx, lambda q, b: assets.style_candidates(b), write=True),
        ("POST", "/api/civitai_hub/contribute"): _guard(ctx, lambda q, b: hub.contribute(b), write=True),
    }
    for (method, path), handler in routes.items():
        ctx.register_route(method, path, handler)

    def search_cap(payload=None):
        return hub.search_models(payload or {})

    ctx.register_capability("civitai.cover", _model_cover, title="Civitai 模型封面", kind="source", scope="local", admin_only=True)
    ctx.register_capability("civitai.models", search_cap, title="Civitai 模型候选", kind="source", scope="local", admin_only=True)
    ctx.register_capability("civitai.images", lambda p=None: hub.search_images(p or {}), title="Civitai 图片与提示词", kind="source", scope="local", admin_only=True)
