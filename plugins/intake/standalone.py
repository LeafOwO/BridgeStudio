"""intake 独立服务：不装 agent-bridge 也能开同一套页面。

业务逻辑全部走 `intake_core/api.py`（与 `plugin.py` 共用同一层函数），本文件只做：

- 静态页：`/plugin/intake/` → `static/index.html`（注入 `window.INTAKE_STANDALONE`）；
- `/api/intake/*`：14 条路由 → `api.HANDLERS` 同名薄包装（`thumb/export/file` 直出字节）；
- 生图相关的框架路由 → 统一离线信封（HTTP 200，`error.code="offline"`）；
- 进程启动时把 `--vault/--state/--registry/--settings` 按 **参数 > env > 默认**
  落到 `api.configure` / `INTAKE_*`，再 `api.ensure_state()`（
  HTTP 请求永远不能改这四个路径）。

Windows 端口独占照抄框架 `web/server.py` 的 `BoundedThreadingHTTPServer`：
`allow_reuse_address=False` + `SO_EXCLUSIVEADDRUSE`。端口被占时直接报错退出，
绝不静默复用到别人的监听上。

    python plugins/intake/standalone.py
    python plugins/intake/standalone.py --host 127.0.0.1 --port 8778 \\
        --vault <vault> --state <state> --registry <reg.json> --settings <settings.json>
"""

from __future__ import annotations

import argparse
import ipaddress
import json
import os
import secrets
import socket
import sys
import threading
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

_PLUGIN_DIR = Path(__file__).resolve().parent
if str(_PLUGIN_DIR) not in sys.path:
    sys.path.insert(0, str(_PLUGIN_DIR))

# standalone 只 import intake_core：errors.py 在没有 agentbridge 时用本地等价类。
from intake_core import api  # noqa: E402
from intake_core.errors import CliError, resolve_within  # noqa: E402

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8778  # 框架 8196 / 查看器 8777，这里用 8778
MAX_BODY = 16 * 1024 * 1024  # 与框架 web/server.py 一致；11 MiB 图 base64 后约 14.7 MiB
MAX_CONCURRENCY = 16  # 并发请求上限：超出的连接直接 503，避免线程无限膨胀
TOKEN_ENV = "INTAKE_TOKEN"
AUTH_COOKIE = "intake_token"
PAGE_CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data: blob:; media-src 'self' blob:; connect-src 'self'; "
    "frame-src 'self'; font-src 'self' data:; base-uri 'none'; form-action 'self'; object-src 'none'"
)

STATIC_DIR = _PLUGIN_DIR / "static"
STATIC_PREFIX = "/plugin/intake"
# 静态扩展名白名单：目录里只有页面资源，永不暴露 intake_core/tests/templates
STATIC_EXTS = frozenset({"html", "js", "css", "webp", "png", "jpg", "svg", "ico"})
STATIC_TYPES = {
    "html": "text/html; charset=utf-8",
    "js": "text/javascript; charset=utf-8",
    "css": "text/css; charset=utf-8",
    "webp": "image/webp",
    "png": "image/png",
    "jpg": "image/jpeg",
    "svg": "image/svg+xml",
    "ico": "image/x-icon",
}

# 生图链路在 standalone 不成立：全部回同一个离线信封（HTTP 200，业务错误）
OFFLINE_PATHS = frozenset({
    "/api/run",
    "/api/job",
    "/api/progress",
    "/api/progress/preview",
    "/api/job/file",
    "/api/images",
    "/api/image",
    "/api/workflows",
    "/api/workflow/fields",
    "/api/upload",
})
OFFLINE_ERROR = {"code": "offline", "message": "独立模式不支持生图"}

# 与 py/agentbridge/services/run_api.py 的 HTTP_BY_CODE 同表；插件沿用 default=400
_HTTP_BY_CODE = {
    "bad_param": 400,
    "not_found": 404,
    "workflow_not_found": 404,
    "workflow_invalid": 422,
    "workflow_validation_failed": 422,
    "comfy_down": 503,
    "comfy_timeout": 504,
    "comfy_http_error": 502,
    "internal_error": 500,
    "unauthorized": 401,
    "forbidden": 403,
    "read_only": 403,
    "too_many_requests": 429,
    "plugin_error": 500,
}

INJECT_SNIPPET = b"<script>window.INTAKE_STANDALONE=true;</script>\n"
INJECT_ANCHOR = b'<script src="/plugin/intake/logic.js"></script>'


# --------------------------------------------------------------------------- #
# 14 条业务路由：与 plugin.py 的薄包装同口径（解析 query/body → api.*）
# --------------------------------------------------------------------------- #

def _q(query, key: str, default: str = "") -> str:
    values = (query or {}).get(key) or []
    return str(values[0]) if values else default


def _r_libraries(query, body):
    return api.libraries(query, body)


def _r_scan(query, body):
    return api.scan(body, token=_q(query, "t"))


def _r_import(query, body):
    return api.import_images(body)


def _r_styles(query, body):
    return api.styles(
        q=_q(query, "q"),
        limit=_q(query, "limit", "100"),
        token=_q(query, "t"),
    )


def _r_style_check(query, body):
    # 独立版没有框架清单，只能按 md 的「本地对照」标记判断；无标记时 checked=false
    return api.style_check(_q(query, "file"), _q(query, "path"))


def _r_dedupe(query, body):
    return api.dedupe()


def _r_prompts(query, body):
    return api.prompts(
        lib=_q(query, "lib"),
        q=_q(query, "q"),
        limit=_q(query, "limit", "50"),
        offset=_q(query, "offset", "0"),
    )


def _r_thumb(query, body):
    return api.thumb(_q(query, "h"))


def _r_pin(query, body):
    return api.pin(body)


def _r_viewer(query, body):
    return api.viewer(body)


def _r_edit(query, body):
    return api.edit(body)


def _r_export(query, body):
    return api.export(_q(query, "kind"), _q(query, "path"))


def _r_gallery(query, body):
    return api.gallery(
        limit=_q(query, "limit", "100"),
        offset=_q(query, "offset", "0"),
        token=_q(query, "t"),
    )


def _r_file(query, body):
    return api.file(_q(query, "path"))


# 方法集合与 plugin.py `_register_routes` 一一对应；多方法集合只是给 405 用
ROUTES = {
    'settings': (frozenset({'GET','POST'}), lambda q,b: api.settings_data() if b is None else api.update_settings(b.get('settings', b))),
    'assets': (frozenset({'GET','POST'}), lambda q,b: api.resources.get(q) if b is None else api.resources.change(b)),
    'assets/preview': (frozenset({'GET'}), lambda q,b: api.resources.preview(q)),
    'assets/original': (frozenset({'GET'}), lambda q,b: api.resources.original(q)),
    'assets/facets': (frozenset({'GET'}), lambda q,b: api.resources.open_index().facets()),
    'assets/lookup': (frozenset({'GET'}), lambda q,b: api.resources.lookup(q)),
    "libraries": (frozenset({"GET", "POST"}), _r_libraries),
    "scan": (frozenset({"POST"}), _r_scan),
    "import": (frozenset({"POST"}), _r_import),
    "styles": (frozenset({"GET"}), _r_styles),
    "style-check": (frozenset({"GET"}), _r_style_check),
    "dedupe": (frozenset({"POST"}), _r_dedupe),
    "prompts": (frozenset({"GET"}), _r_prompts),
    "thumb": (frozenset({"GET"}), _r_thumb),
    "pin": (frozenset({"POST"}), _r_pin),
    "viewer": (frozenset({"POST"}), _r_viewer),
    "edit": (frozenset({"POST"}), _r_edit),
    "export": (frozenset({"GET"}), _r_export),
    "gallery": (frozenset({"GET"}), _r_gallery),
    "file": (frozenset({"GET"}), _r_file),
}


def _check_routes() -> None:
    """路由表与 api.HANDLERS 必须同名同数量（14 条）；漂移就启动失败，不静默漏路由。"""
    missing = sorted(set(api.HANDLERS) - set(ROUTES))
    extra = sorted(set(ROUTES) - set(api.HANDLERS))
    if missing or extra:
        raise RuntimeError(
            "standalone 路由表与 intake_core.api.HANDLERS 不一致："
            f"缺 {missing} / 多 {extra}"
        )


# --------------------------------------------------------------------------- #
# 静态页
# --------------------------------------------------------------------------- #

def _inject_standalone(html: bytes) -> bytes:
    """把 `window.INTAKE_STANDALONE=true;` 插在 logic.js 之前。"""
    if b"INTAKE_STANDALONE" in html:
        return html
    if INJECT_ANCHOR in html:
        return html.replace(INJECT_ANCHOR, INJECT_SNIPPET + INJECT_ANCHOR, 1)
    if b"</body>" in html:
        # 页面结构变了也保持「先声明模式、再加载脚本」的语义
        return html.replace(b"</body>", INJECT_SNIPPET + b"</body>", 1)
    return html + INJECT_SNIPPET


def _error_envelope(code: str, message: str, hint: str = "") -> dict:
    return {"ok": False, "data": None, "error": {"code": code, "message": message, "hint": hint}}


def _status_for(code) -> int:
    return int(_HTTP_BY_CODE.get(str(code), 400))


# --------------------------------------------------------------------------- #
# HTTP handler
# --------------------------------------------------------------------------- #

class StandaloneHandler(BaseHTTPRequestHandler):
    server_version = "intake-standalone/1.0"
    sys_version = ""
    timeout = 15

    def log_message(self, format, *args):  # noqa: A002 - 覆盖基类签名，脱敏查询令牌
        import re as _re

        text = format % args if args else str(format)
        text = _re.sub(r"(?i)([?&]t=)[^&\s]+", r"\1[redacted]", text)
        text = _re.sub(r"(?i)(intake_token=)[^;\s]+", r"\1[redacted]", text)
        sys.stderr.write("%s - - [%s] %s\n" % (
            self.address_string(), self.log_date_time_string(), text))

    # ---- 方法入口 ---------------------------------------------------------- #

    def do_GET(self):  # noqa: N802 - BaseHTTPRequestHandler 约定
        self._handle("GET")

    def do_POST(self):  # noqa: N802
        self._handle("POST")

    # ---- 分发 -------------------------------------------------------------- #

    def _host_ok(self) -> bool:
        raw = (self.headers.get("Host") or "").strip().lower()
        if not raw:
            return False
        if raw.startswith("["):
            end = raw.find("]")
            if end < 0:
                return False
            hostname = raw[1:end]
            rest = raw[end + 1:]
            if rest and not rest.startswith(":"):
                return False
            port_text = rest[1:] if rest else ""
        else:
            if raw.count(":") > 1:
                return False
            hostname, sep, port_text = raw.partition(":")
            if not sep:
                port_text = ""
        bound = str(self.server.server_address[0]).strip("[]").lower()
        port = int(self.server.server_address[1])
        if port_text:
            if not port_text.isdecimal() or int(port_text) != port:
                return False
        elif port != 80:
            return False
        loopback_names = ("127.0.0.1", "localhost", "::1", "::ffff:127.0.0.1")
        if bound in ("127.0.0.1", "localhost", "::1", "::ffff:127.0.0.1"):
            return hostname in loopback_names
        if hostname in loopback_names or hostname == bound:
            return True
        try:
            ipaddress.ip_address(hostname)
            return True
        except ValueError:
            return False

    def _post_ok(self) -> bool:
        host = (self.headers.get("Host") or "").strip().lower()
        origin = (self.headers.get("Origin") or "").strip().lower()
        referer = (self.headers.get("Referer") or "").strip().lower()
        if origin and origin != "http://" + host and origin != "https://" + host:
            return False
        if not origin and referer:
            try:
                parsed = urlparse(referer)
            except ValueError:
                return False
            if parsed.netloc.lower() != host:
                return False
        site = (self.headers.get("Sec-Fetch-Site") or "").strip().lower()
        if site and site not in ("same-origin", "none"):
            return False
        ctype = (self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
        return ctype == "application/json"

    def _auth(self, query) -> tuple[bool, bool]:
        """校验访问令牌：支持 ?t=、X-Intake-Token 头、HttpOnly Cookie。"""
        expected = str(getattr(self.server, "auth_token", "") or "")
        if not expected:
            return False, False
        query_token = _q(query, "t")
        header_token = str(self.headers.get("X-Intake-Token") or "")
        cookie_token = ""
        raw_cookie = str(self.headers.get("Cookie") or "")
        for part in raw_cookie.split(";"):
            key, sep, value = part.strip().partition("=")
            if sep and key == AUTH_COOKIE:
                cookie_token = value
                break
        given = query_token or header_token or cookie_token

        def _same(a, b) -> bool:
            try:
                return bool(a) and bool(b) and secrets.compare_digest(
                    str(a).encode("utf-8"), str(b).encode("utf-8"))
            except (TypeError, ValueError):
                return False

        if not given or not _same(given, expected):
            return False, False
        via_query = _same(query_token, expected)
        return True, via_query

    def _handle(self, method: str) -> None:
        parsed = urlparse(self.path)
        path = parsed.path or "/"
        query = parse_qs(parsed.query)
        if not self._host_ok():
            self._send_json(403, _error_envelope("forbidden", "Host 不被允许"))
            return
        if method == "POST" and not self._post_ok():
            self._send_json(403, _error_envelope("forbidden", "请使用同源 JSON 请求"))
            return
        auth_ok, via_query = self._auth(query)
        if via_query:
            # 页面用 ?t= 打开时写入 HttpOnly 会话 Cookie，后续 fetch/img 自动携带；
            # 不在静态 HTML 里注入令牌，未带令牌的客户端拿不到它。
            self._auth_cookie = (
                f"{AUTH_COOKIE}={getattr(self.server, 'auth_token', '')}; "
                "HttpOnly; SameSite=Strict; Path=/"
            )
        else:
            self._auth_cookie = ""

        if path in ("/", STATIC_PREFIX):
            self._redirect(STATIC_PREFIX + "/")
            return
        if path.startswith(STATIC_PREFIX + "/"):
            self._serve_static(path[len(STATIC_PREFIX) + 1:])
            return
        if path.startswith("/api/"):
            if not auth_ok:
                self._send_json(401, _error_envelope(
                    "unauthorized",
                    "缺少或错误的访问令牌：请打开启动时打印的带 ?t= 参数的地址。",
                ))
                return
        if path == "/api/intake/mode":
            self._send_json(200, {"ok": True, "data": {"standalone": True, "comfy": False}, "error": None})
            return
        if path.startswith("/api/intake/"):
            self._serve_api(method, path[len("/api/intake/"):].strip("/"), query)
            return
        if path in OFFLINE_PATHS:
            self._send_json(200, {"ok": False, "data": None, "error": dict(OFFLINE_ERROR)})
            return
        self._send_json(404, _error_envelope("not_found", f"没有这个路由：{method} {path}"))

    # ---- 业务路由 ---------------------------------------------------------- #

    def _serve_api(self, method: str, name: str, query) -> None:
        route = ROUTES.get(name)
        if route is None:
            self._send_json(404, _error_envelope("not_found", f"没有这个接口：{method} /api/intake/{name}"))
            return
        allowed, handler = route
        if method not in allowed:
            self._send_json(
                405,
                _error_envelope("method_not_allowed", f"/api/intake/{name} 只接受 {'/'.join(sorted(allowed))}"),
            )
            return
        try:
            body = self._read_body() if method == "POST" else None
            result = handler(query, body)
        except CliError as error:
            code = str(getattr(error, "code", "") or "bad_param")
            message = str(getattr(error, "message", "") or error)
            hint = str(getattr(error, "hint", "") or "")
            self._send_json(_status_for(code), _error_envelope(code, message, hint))
            return
        except Exception as error:  # noqa: BLE001 - 单请求失败不能带崩服务
            traceback.print_exc()
            self._send_json(
                500,
                _error_envelope("internal_error", "独立服务内部错误，详情见控制台"),
            )
            return

        if isinstance(result, tuple) and len(result) == 3:
            status, headers, payload = result
            self._send_bytes(int(status), dict(headers or {}), bytes(payload))
            return
        self._send_json(200, {"ok": True, "data": result, "error": None})

    def _read_body(self) -> dict:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except (TypeError, ValueError):
            length = 0
        if length <= 0:
            return {}
        if length > MAX_BODY:
            raise CliError(
                "bad_param",
                f"请求体超过 {MAX_BODY // (1024 * 1024)} MiB。",
                hint="图片走 /api/intake/scan 的 data_b64，单文件 ≤ 11 MiB。",
            )
        raw = self.rfile.read(length)
        if not raw.strip():
            return {}
        try:
            body = json.loads(
                raw.decode("utf-8"),
                parse_constant=lambda _value: (_ for _ in ()).throw(ValueError("non-finite number")),
            )
        except (UnicodeDecodeError, ValueError) as error:
            raise CliError(
                "bad_param",
                f"请求体不是合法 JSON：{error}",
                hint="Content-Type: application/json，body 必须是对象。",
            ) from error
        if not isinstance(body, dict):
            raise CliError("bad_param", "请求体必须是 JSON 对象。")
        return body

    # ---- 静态文件 ---------------------------------------------------------- #

    def _serve_static(self, rel: str) -> None:
        rel = unquote(rel or "")
        if not rel:
            rel = "index.html"
        candidate = resolve_within(STATIC_DIR, rel)
        if candidate is None:
            self._send_json(404, _error_envelope("not_found", f"静态文件越界：{rel}"))
            return
        if candidate.is_dir():
            candidate = candidate / "index.html"
        ext = candidate.suffix.lower().lstrip(".")
        if ext not in STATIC_EXTS or not candidate.is_file():
            self._send_json(404, _error_envelope("not_found", f"没有这个静态文件：{rel}"))
            return
        try:
            data = candidate.read_bytes()
        except OSError as error:
            self._send_json(500, _error_envelope("internal_error", f"静态文件读取失败：{rel}", str(error)))
            return
        if candidate.name == "index.html":
            data = _inject_standalone(data)
        self._send_bytes(
            200,
            {"Content-Type": STATIC_TYPES.get(ext, "application/octet-stream"), "Cache-Control": "no-store"},
            data,
        )

    # ---- 输出 -------------------------------------------------------------- #

    def _redirect(self, location: str) -> None:
        self.send_response(302)
        self.send_header("Location", location)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _send_json(self, status: int, envelope: dict) -> None:
        self._send_bytes(
            status,
            {"Content-Type": "application/json; charset=utf-8", "Cache-Control": "no-store"},
            json.dumps(envelope, ensure_ascii=False).encode("utf-8"),
        )

    def _send_bytes(self, status: int, headers: dict, payload: bytes) -> None:
        headers = dict(headers or {})
        if "Content-Type" not in headers:
            headers["Content-Type"] = "application/octet-stream"
        if str(headers.get("Content-Type") or "").lower().startswith("text/html"):
            headers.setdefault("Content-Security-Policy", PAGE_CSP)
        headers.setdefault("X-Content-Type-Options", "nosniff")
        headers.setdefault("Referrer-Policy", "no-referrer")
        headers.setdefault("X-Frame-Options", "SAMEORIGIN")
        cookie = getattr(self, "_auth_cookie", "")
        if cookie:
            headers.setdefault("Set-Cookie", cookie)
        self.send_response(int(status))
        for key, value in headers.items():
            self.send_header(str(key), str(value))
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        try:
            self.wfile.write(payload)
        except (BrokenPipeError, ConnectionResetError):
            pass


# --------------------------------------------------------------------------- #
# 服务
# --------------------------------------------------------------------------- #

class StandaloneServer(ThreadingHTTPServer):
    """Windows 上端口独占：`allow_reuse_address=False` + `SO_EXCLUSIVEADDRUSE`。"""

    daemon_threads = True
    request_queue_size = 32
    allow_reuse_address = False

    def __init__(self, *args, **kwargs):
        self._slots = threading.BoundedSemaphore(MAX_CONCURRENCY)
        self.auth_token = ""
        super().__init__(*args, **kwargs)

    def server_bind(self):
        if os.name == "nt":
            try:
                self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            except (AttributeError, OSError):
                pass
        super().server_bind()

    def process_request(self, request, client_address):
        if not self._slots.acquire(blocking=False):
            try:
                request.sendall(
                    b"HTTP/1.1 503 Service Unavailable\r\n"
                    b"Content-Length: 0\r\nConnection: close\r\n\r\n"
                )
            except OSError:
                pass
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self._slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._slots.release()


def _loopback_host(host: str) -> bool:
    text = str(host or "").strip().lower().strip("[]")
    if text in ("localhost", "::1"):
        return True
    try:
        return ipaddress.ip_address(text).is_loopback
    except ValueError:
        return False


def _resolve_bind(args) -> tuple[str, int]:
    host = str(getattr(args, "host", "") or "").strip()
    if not host:
        host = os.environ.get("INTAKE_HOST", "").strip() or DEFAULT_HOST
    raw_port = getattr(args, "port", None)
    if raw_port is None or str(raw_port).strip() == "":
        raw_port = os.environ.get("INTAKE_PORT", "").strip() or str(DEFAULT_PORT)
    try:
        port = int(raw_port)
    except (TypeError, ValueError) as error:
        raise SystemExit(f"端口不是整数：{raw_port!r}") from error
    if not 0 <= port < 65536:
        raise SystemExit(f"端口越界（0=系统分配，1..65535）：{port}")
    if not _loopback_host(host) and not getattr(args, "allow_remote", False):
        raise SystemExit(
            "intake standalone 默认只允许监听回环地址；如需局域网访问请显式加 --allow-remote，"
            "并自行配置防火墙与访问控制。"
        )
    return host, port


def _resolve_paths(args) -> dict:
    """参数 > INTAKE_* env > 默认（默认值仍由 api/libraries 的惰性链算）。"""
    values = {}
    for name, env_key in (
        ("vault", "INTAKE_VAULT"),
        ("state", "INTAKE_STATE"),
        ("registry", "INTAKE_REGISTRY"),
        ("settings", "INTAKE_SETTINGS"),
    ):
        value = str(getattr(args, name, "") or "").strip() or os.environ.get(env_key, "").strip()
        if value:
            os.environ[env_key] = value
        values[name] = value

    api.configure(
        state_dir=values["state"] or None,
        vault_root=values["vault"] or None,
        standalone=True,
    )
    return values


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="standalone.py",
        description="intake 独立服务：不装 agent-bridge 也能用同一套页面（生图显示离线）。",
    )
    parser.add_argument("--host", default="", help=f"监听地址（默认 {DEFAULT_HOST}；env INTAKE_HOST）")
    parser.add_argument("--port", type=int, default=None, help=f"监听端口（默认 {DEFAULT_PORT}；env INTAKE_PORT）")
    parser.add_argument("--allow-remote", action="store_true", help="允许绑定非回环地址（无内置账号认证，慎用）")
    parser.add_argument("--vault", default="", help="vault 根目录（默认 INTAKE_VAULT / settings.vault_root）")
    parser.add_argument("--state", default="", help="插件 state 目录（默认 INTAKE_STATE / 本地兜底）")
    parser.add_argument("--registry", default="", help="库注册表文件（默认 INTAKE_REGISTRY / <state>/library-registry.json）")
    parser.add_argument("--settings", default="", help="设置文件（默认 INTAKE_SETTINGS / <state>/settings.json）")
    args = parser.parse_args(argv)

    _check_routes()
    host, port = _resolve_bind(args)
    paths = _resolve_paths(args)

    try:
        state = api.ensure_state()
    except Exception as error:  # noqa: BLE001 - 初始化失败照常起服务，调用时再报具体错误
        print(f"intake standalone: 首启初始化失败：{type(error).__name__}: {error}", file=sys.stderr, flush=True)
        state = None

    token = os.environ.get(TOKEN_ENV, "").strip() or secrets.token_urlsafe(24)
    try:
        server = StandaloneServer((host, port), StandaloneHandler)
    except OSError as error:
        print(f"intake standalone: 绑定 {host}:{port} 失败：{error}", file=sys.stderr, flush=True)
        print(
            "  端口被占用？换 --port，或先找到占用进程"
            f"（Windows: netstat -ano | findstr :{port}；POSIX: ss -ltnp | grep :{port}）。",
            file=sys.stderr,
            flush=True,
        )
        return 2
    server.auth_token = token

    bound_host, bound_port = server.server_address[0], int(server.server_address[1])
    display_host = "127.0.0.1" if str(bound_host) in ("0.0.0.0", "::") else str(bound_host)
    print(
        f"intake standalone: http://{display_host}:{bound_port}{STATIC_PREFIX}/?t={token}",
        flush=True,
    )
    print(
        f"  vault={paths['vault'] or '<env/default>'}  state={state or '<unresolved>'}"
        f"  registry={paths['registry'] or '<default>'}  settings={paths['settings'] or '<default>'}",
        flush=True,
    )
    print("  入库 / 浏览 / 编辑 / 导出照常；生图接口（/api/run 等）返回 offline。", flush=True)
    print("  API 需要访问令牌：打开上面的带 ?t= 地址（会写入 HttpOnly Cookie），或带 X-Intake-Token 头。", flush=True)

    try:
        server.serve_forever(poll_interval=0.2)
    except KeyboardInterrupt:
        print("intake standalone: 收到 Ctrl+C，退出。", flush=True)
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
