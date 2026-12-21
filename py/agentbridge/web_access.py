"""来源网段、Host 与浏览器同源判断。"""
from __future__ import annotations

import ipaddress
import re
import urllib.parse
from . import config


DEFAULT_ALLOWED_CIDRS = (
    "127.0.0.0/8",
    "::1/128",
    "10.0.0.0/8",
    "172.16.0.0/12",
    "192.168.0.0/16",
    "fc00::/7",
    "fe80::/10",
)
_PORT_RE = re.compile(r"^[0-9]{1,5}$")
_PROXY_HEADERS = {"forwarded", "via", "x-real-ip"}


def _truthy(value) -> bool:
    if isinstance(value, bool):
        return value
    return str(value or "").strip().lower() in ("1", "true", "yes", "on")


def _allowed_networks() -> list[ipaddress._BaseNetwork]:
    raw = config.load().get("web_allowed_cidrs")
    if isinstance(raw, str):
        raw = [x for x in raw.split(",") if x.strip()]
    if not isinstance(raw, (list, tuple)) or not raw:
        raw = DEFAULT_ALLOWED_CIDRS
    nets: list[ipaddress._BaseNetwork] = []
    for item in raw:
        try:
            nets.append(ipaddress.ip_network(str(item).strip(), strict=False))
        except ValueError:
            continue
    return nets


def ip_allowed(addr: str | None) -> bool:
    """来源地址是否命中 web_allowed_cidrs；回环永远放行。"""
    if not addr:
        return False
    text = str(addr).split("%", 1)[0]
    try:
        ip = ipaddress.ip_address(text)
    except ValueError:
        return False
    if ip.is_loopback:
        return True
    if getattr(ip, "ipv4_mapped", None):
        ip = ip.ipv4_mapped
    try:
        return any(ip in net for net in _allowed_networks() if net.version == ip.version)
    except (TypeError, ValueError):
        return False


def _header_values(headers, name: str) -> list[str]:
    """兼容 http.client.HTTPMessage 与普通 dict 的头取值。"""
    get_all = getattr(headers, "get_all", None)
    if callable(get_all):
        values = get_all(name)
        return [] if values is None else [str(v) for v in values]
    try:
        value = headers.get(name)
    except Exception:  # noqa: BLE001
        value = None
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        return [str(v) for v in value]
    return [str(value)]


def parse_host_header(raw: object) -> tuple[str, int | None] | None:
    """严格解析 Host 头：域名/IP + 可选合法端口；非法返回 None。"""
    text = str(raw or "").strip().lower()
    if not text or any(ord(ch) <= 32 or ord(ch) == 127 for ch in text):
        return None
    if any(ch in text for ch in ",/@\\?#"):
        return None
    port_raw: str | None = None
    if text.startswith("["):
        end = text.find("]")
        if end <= 1:
            return None
        host = text[1:end]
        rest = text[end + 1:]
        try:
            ipaddress.IPv6Address(host.split("%", 1)[0])
        except ValueError:
            return None
        if rest:
            if not rest.startswith(":"):
                return None
            port_raw = rest[1:]
    else:
        colons = text.count(":")
        if colons == 0:
            host = text
        elif colons == 1:
            host, port_raw = text.split(":", 1)
        else:
            # 未加方括号的 IPv6 仅用于内部 bind_host 场景；Host 头要求方括号。
            try:
                ipaddress.IPv6Address(text)
            except ValueError:
                return None
            return text, None
    if not host:
        return None
    if port_raw is not None:
        if not _PORT_RE.fullmatch(port_raw):
            return None
        port = int(port_raw)
        if port < 1 or port > 65535:
            return None
    else:
        port = None
    return host.rstrip("."), port


def _split_host(host_header: str) -> str:
    """`[::1]:8196` / `127.0.0.1:8196` / `host` → 主机名（小写，无端口）。

    端口非法（如 `127.0.0.1:evil`）或格式异常时返回空串，避免上游误判为合法 Host。
    """
    parsed = parse_host_header(host_header)
    return parsed[0] if parsed else ""


def host_allowed(host_header: str, bind_host: str | None = None) -> bool:
    """Host 只允许 localhost / 回环 / 绑定 IP / 白名单网段内的 IP。"""
    parsed = parse_host_header(host_header)
    if not parsed:
        return False
    host = parsed[0]
    if not host:
        return False
    if host in ("localhost", "127.0.0.1", "::1"):
        return True
    if bind_host:
        bound = _split_host(bind_host)
        if bound and bound not in ("0.0.0.0", "::") and host == bound:
            return True
    try:
        return ip_allowed(host)
    except ValueError:
        return False


def is_proxied_headers(headers) -> bool:
    """检测任何常见代理转发头（包含空值；大小写不敏感）。"""
    try:
        keys = list(headers.keys())
    except Exception:  # noqa: BLE001
        return True
    for key in keys:
        k = str(key).lower()
        if k in _PROXY_HEADERS or k.startswith("x-forwarded-"):
            return True
    return False


def single_host_header(headers) -> tuple[str, int | None] | None:
    """仅当存在且只有一个合法 Host 头时返回 (host, port)。"""
    values = _header_values(headers, "Host")
    if len(values) != 1:
        return None
    return parse_host_header(values[0])


def loopback_host_header(headers, port: int) -> str | None:
    """返回可复用的 Host 字符串：必须唯一且指向本机回环 + 当前监听端口。"""
    values = _header_values(headers, "Host")
    if len(values) != 1:
        return None
    parsed = parse_host_header(values[0])
    if not parsed:
        return None
    host, host_port = parsed
    if host not in ("127.0.0.1", "localhost", "::1"):
        return None
    if host_port is None:
        if port != 80:
            return None
    elif host_port != port:
        return None
    return values[0].strip().lower()


def loopback_origin_ok(headers, host: str, method: str) -> bool:
    """校验 Origin/Referer 及其重复头：POST 必须有唯一同源 Origin，GET 允许缺省。"""
    origins = [v.strip().lower() for v in _header_values(headers, "Origin")]
    refs = [v.strip().lower() for v in _header_values(headers, "Referer")]
    expected = "http://" + host
    if len(origins) > 1 or len(refs) > 1:
        return False
    if method == "POST":
        if origins != [expected]:
            return False
    elif origins and origins != [expected]:
        return False
    if refs and refs != [expected + "/"] and not refs[0].startswith(expected + "/"):
        return False
    return True


def origin_allowed(headers, bind_host: str | None = None) -> bool:
    """POST 的 Origin / Referer 校验：CLI 可缺省；带浏览器 Cookie 时必须有同源来源。"""
    origins = [v.strip() for v in _header_values(headers, "Origin")]
    refs = [v.strip() for v in _header_values(headers, "Referer")]
    if len(origins) > 1 or len(refs) > 1:
        return False
    origin = origins[0] if origins else ""
    referer = refs[0] if refs else ""
    host_values = _header_values(headers, "Host")
    if len(host_values) > 1:
        return False
    if not origin and not referer:
        # 同主机跨端口页面也能带 Cookie 发起简单 POST：浏览器会话必须有 Origin/Referer。
        return not bool(_header_values(headers, "Cookie"))
    value = origin or referer
    if value.lower() == "null":
        return False
    parsed = urllib.parse.urlparse(value)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return False
    if parsed.username is not None or parsed.password is not None:
        return False
    if not host_allowed(parsed.hostname or "", bind_host):
        return False
    # 同源：Origin/Referer 的 host:port 必须与本次请求的 Host 完全一致
    req_host = (host_values[0] if host_values else "").strip().lower()
    if not parse_host_header(req_host):
        return False
    return bool(req_host) and parsed.netloc.lower() == req_host
