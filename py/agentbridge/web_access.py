"""来源网段、Host 与浏览器同源判断。"""
from __future__ import annotations

import ipaddress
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


def _split_host(host_header: str) -> str:
    """`[::1]:8196` / `127.0.0.1:8196` / `host` → 主机名（小写，无端口）。"""
    host = str(host_header or "").strip().lower()
    if host.startswith("["):
        end = host.find("]")
        return host[1:end] if end > 0 else host
    if host.count(":") == 1:
        return host.rsplit(":", 1)[0]
    return host.rstrip(".")


def host_allowed(host_header: str, bind_host: str | None = None) -> bool:
    """Host 只允许 localhost / 回环 / 绑定 IP / 白名单网段内的 IP。"""
    host = _split_host(host_header)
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


def origin_allowed(headers, bind_host: str | None = None) -> bool:
    """POST 的 Origin / Referer 校验：CLI 可缺省；带浏览器 Cookie 时必须有同源来源。"""
    origin = (headers.get("Origin") or "").strip()
    referer = (headers.get("Referer") or "").strip()
    if not origin and not referer:
        # 同主机跨端口页面也能带 Cookie 发起简单 POST：浏览器会话必须有 Origin/Referer。
        return not bool(headers.get("Cookie"))
    value = origin or referer
    if value.lower() == "null":
        return False
    parsed = urllib.parse.urlparse(value)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return False
    if not host_allowed(parsed.hostname or "", bind_host):
        return False
    # 同源：Origin/Referer 的 host:port 必须与本次请求的 Host 完全一致
    req_host = (headers.get("Host") or "").strip().lower()
    return bool(req_host) and parsed.netloc.lower() == req_host
