"""QCE / OneBot 只读客户端与 QQ 图片下载（标准库，直连、禁代理、禁重定向）。"""
from __future__ import annotations

import json
import os
import re
import stat
import struct
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from . import config as cfg_mod

QCE_LIMIT = 1000
QCE_CAP = 11000
STICKER_SUBTYPES = {1, 7, 11}
SMALL_MAX = 768
PREFIX_BYTES = 131072
MAX_IMAGE_BYTES = 8 * 1024 * 1024
QQ_BASE = "https://multimedia.nt.qq.com.cn"
_GEN_MARKERS = (b"sui_image_params", b"parameters", b"prompt", b"workflow", b"NovelAI", b"Steps:",
                b"Negative prompt")
_PNG_SIG = b"\x89PNG\r\n\x1a\n"
_MD5 = re.compile(r"^[0-9a-f]{32}$")


class CollectError(Exception):
    """可读的采集错误；消息中不包含 token、rkey 或完整 URL。"""


class Cancelled(CollectError):
    pass


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, "redirect blocked", headers, fp)


def _opener():
    return urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())


def open_direct(req: urllib.request.Request, timeout: float, opener=None):
    """直连打开（不读系统代理、不跟随重定向）；异常由调用方转成脱敏文案。"""
    return (opener or _opener()).open(req, timeout=timeout)


def _read_limited(response, limit: int, what: str) -> bytes:
    chunks = []
    total = 0
    while True:
        chunk = response.read(min(65536, limit - total + 1))
        if not chunk:
            break
        chunks.append(chunk)
        total += len(chunk)
        if total > limit:
            raise CollectError(f"{what}超过大小上限。")
    return b"".join(chunks)


def _check_cancel(cancel_event) -> None:
    if cancel_event is not None and cancel_event.is_set():
        raise Cancelled("已取消")


def direct_json(url: str, body: dict | None = None, headers: dict | None = None, timeout: float = 30,
                limit: int = 64 * 1024 * 1024, opener=None, cancel_event=None) -> dict:
    _check_cancel(cancel_event)
    raw = None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=raw, method="POST" if body is not None else "GET",
                                 headers={"Accept": "application/json", "User-Agent": "BridgeStudio-qqcollect/1.0",
                                          **(headers or {})})
    if body is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with open_direct(req, timeout, opener=opener) as resp:
            data = _read_limited(resp, limit, "接口响应")
    except urllib.error.HTTPError as exc:
        try:
            exc.close()
        except Exception:  # noqa: BLE001
            pass
        raise CollectError(f"接口返回 HTTP {exc.code}") from None
    except (urllib.error.URLError, OSError, TimeoutError):
        raise CollectError("接口连接失败或超时") from None
    try:
        parsed = json.loads(data.decode("utf-8", "replace"))
    except (ValueError, UnicodeError):
        raise CollectError("接口响应不是合法 JSON") from None
    if not isinstance(parsed, dict):
        raise CollectError("接口响应格式异常")
    return parsed


def read_token(cfg: dict) -> str:
    path = cfg_mod.token_path(cfg)
    try:
        raw = json.loads(path.read_text(encoding="utf-8-sig"))
        token = raw.get("accessToken") if isinstance(raw, dict) else None
    except (OSError, ValueError):
        raise CollectError("无法读取 QCE token 文件，请检查 QQChatExporter 是否已启动/登录，或检查 token 路径配置。") from None
    if not isinstance(token, str) or not token.strip():
        raise CollectError("QCE token 文件中没有有效的 accessToken。")
    return token.strip()


def token_exists(cfg: dict) -> bool:
    try:
        path = cfg_mod.token_path(cfg)
        return path.is_file() and bool(read_token(cfg))
    except CollectError:
        return False


def qce_fetch_page(cfg: dict, token: str, code: str, a: int, b: int, page: int, *, timeout: float = 30,
                   opener=None, cancel_event=None) -> dict:
    return direct_json(
        str(cfg["qce_url"]) + "/api/messages/fetch",
        {"peer": {"chatType": 2, "peerUid": str(code)}, "page": int(page), "limit": QCE_LIMIT,
         "filter": {"startTime": int(a), "endTime": int(b)}},
        headers={"Authorization": "Bearer " + token}, timeout=timeout, opener=opener,
        cancel_event=cancel_event,
    )


def fetch_window(cfg: dict, token: str, code: str, a: int, b: int, *, force: bool = False,
                 timeout: float = 30, opener=None, cancel_event=None) -> dict | None:
    """拉 [a,b) 全部消息；超上限返回 None。分页不完整时抛错（不返回部分结果）。"""
    _check_cancel(cancel_event)
    data = qce_fetch_page(cfg, token, code, a, b, 1, timeout=timeout, opener=opener,
                          cancel_event=cancel_event)
    inner = data.get("data")
    if not isinstance(inner, dict):
        raise CollectError("QCE 响应缺少 data")
    total = _as_int(inner.get("totalCount"))
    pages = _as_int(inner.get("totalPages"))
    messages = inner.get("messages")
    if not isinstance(messages, list):
        messages = []
    if not force and (total >= QCE_CAP or pages >= 20):
        return None
    got = {}
    for m in messages:
        if isinstance(m, dict) and m.get("msgId") is not None:
            got[str(m.get("msgId"))] = m
    page = 2
    while page <= pages:
        _check_cancel(cancel_event)
        d2 = qce_fetch_page(cfg, token, code, a, b, page, timeout=timeout, opener=opener,
                            cancel_event=cancel_event)
        dd2 = d2.get("data") if isinstance(d2.get("data"), dict) else {}
        for m in dd2.get("messages") or []:
            if isinstance(m, dict) and m.get("msgId") is not None:
                got[str(m.get("msgId"))] = m
        if not dd2.get("hasNext"):
            break
        page += 1
    if total and len(got) < total:
        for p in range(1, pages + 1):
            _check_cancel(cancel_event)
            d3 = qce_fetch_page(cfg, token, code, a, b, p, timeout=timeout, opener=opener,
                                cancel_event=cancel_event)
            for m in ((d3.get("data") or {}).get("messages") or []):
                if isinstance(m, dict) and m.get("msgId") is not None:
                    got[str(m.get("msgId"))] = m
        if len(got) < total:
            raise CollectError("QCE 分页不完整（消息数量与 totalCount 不一致）")
    return got


def _as_int(value) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def fetch_range(cfg: dict, token: str, code: str, a: int, b: int, *, cancel_event=None, log=None,
                timeout: float = 30, opener=None) -> tuple[dict, int]:
    """把 [a,b) 切成不超上限的窗口拉全。返回 (msgId->msg, 失败窗口数)。"""
    out: dict = {}
    stack = [(int(a), int(b))]
    failed = 0

    def warn(text):
        if callable(log):
            log(text)

    while stack:
        if cancel_event is not None and cancel_event.is_set():
            raise Cancelled("已取消")
        x, y = stack.pop()
        if y <= x:
            continue
        res, err = None, None
        for attempt in range(2):
            _check_cancel(cancel_event)
            try:
                res = fetch_window(cfg, token, code, x, y, timeout=timeout, opener=opener,
                                   cancel_event=cancel_event)
                err = None
                break
            except Cancelled:
                raise
            except CollectError as exc:
                if "HTTP 401" in str(exc) or "HTTP 403" in str(exc):
                    raise CollectError("QCE 认证失败，请检查 token 文件或重新启动 QQChatExporter。") from None
                err = exc
        if err is not None:
            if y - x > 3600_000:
                mid = (x + y) // 2
                stack.append((x, mid))
                stack.append((mid, y))
                continue
            failed += 1
            warn(f"窗口拉取失败（{_fmt_ms(x)} ~ {_fmt_ms(y)}）：{err}")
            if failed >= 50:
                raise CollectError("时间窗口拉取失败过多，已中止本群采集。")
            continue
        if res is None:
            if y - x <= 60_000:
                try:
                    res = fetch_window(cfg, token, code, x, y, force=True, timeout=timeout, opener=opener,
                                       cancel_event=cancel_event) or {}
                except Cancelled:
                    raise
                except CollectError as exc:
                    if "HTTP 401" in str(exc) or "HTTP 403" in str(exc):
                        raise CollectError("QCE 认证失败，请检查 token 文件或重新启动 QQChatExporter。") from None
                    failed += 1
                    warn(f"窗口强制拉取失败（{_fmt_ms(x)} ~ {_fmt_ms(y)}）：{exc}")
                    if failed >= 50:
                        raise CollectError("时间窗口拉取失败过多，已中止本群采集。")
                    continue
            else:
                mid = (x + y) // 2
                stack.append((x, mid))
                stack.append((mid, y))
                continue
        out.update(res)
    return out, failed


def _fmt_ms(ms: int) -> str:
    import time as _time

    return _time.strftime("%m-%d %H:%M", _time.localtime(int(ms) / 1000))


def onebot_call(cfg: dict, action: str, params: dict, *, timeout: float = 30, opener=None,
                cancel_event=None) -> dict:
    return direct_json(str(cfg["onebot_url"]) + "/" + action.lstrip("/"), params, timeout=timeout,
                       opener=opener, cancel_event=cancel_event)


def get_rkey(cfg: dict, groups: list[dict], *, log=None, timeout: float = 30, opener=None,
             cancel_event=None) -> str | None:
    for g in groups:
        _check_cancel(cancel_event)
        try:
            data = onebot_call(cfg, "get_group_msg_history", {"group_id": int(g["code"]), "count": 20},
                               timeout=timeout, opener=opener, cancel_event=cancel_event)
            messages = (data.get("data") or {}).get("messages") if isinstance(data.get("data"), dict) else None
            for m in messages or []:
                for seg in m.get("message") or []:
                    if isinstance(seg, dict) and seg.get("type") == "image":
                        url = (seg.get("data") or {}).get("url") or ""
                        match = re.search(r"[?&]rkey=([^&]+)", str(url))
                        if match:
                            return match.group(1)
        except Cancelled:
            raise
        except (CollectError, ValueError, TypeError):
            continue
    return None


def valid_md5(value) -> str:
    md5 = str(value or "").lower()
    return md5 if _MD5.fullmatch(md5) else ""


def valid_local_path(raw, max_bytes: int = MAX_IMAGE_BYTES) -> Path | None:
    if not isinstance(raw, str) or not raw:
        return None
    try:
        path = Path(raw)
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or path.is_symlink() or info.st_size <= 0 or info.st_size > max_bytes:
            return None
        return path
    except OSError:
        return None


def validate_origin(raw) -> str:
    if not isinstance(raw, str) or not raw or len(raw) > 4096:
        raise CollectError("图片 originImageUrl 无效。")
    if not raw.startswith("/") or raw.startswith("//"):
        raise CollectError("图片 originImageUrl 必须是相对路径。")
    if "\\" in raw or "#" in raw or any(ord(ch) < 33 or ord(ch) == 127 for ch in raw):
        raise CollectError("图片 originImageUrl 含非法字符。")
    path_part = raw.split("?", 1)[0]
    if ".." in path_part.split("/"):
        raise CollectError("图片 originImageUrl 含路径穿越。")
    return raw


def qq_url(origin: str, rkey: str) -> str:
    origin = validate_origin(origin)
    if not isinstance(rkey, str) or not rkey or len(rkey) > 512 or any(ord(ch) < 33 or ord(ch) == 127 for ch in rkey):
        raise CollectError("OneBot rkey 无效。")
    return QQ_BASE + origin + ("&" if "?" in origin else "?") + "rkey=" + urllib.parse.quote(rkey, safe="")


def extract_images(msgs: dict) -> dict:
    """从 QCE 消息里提取普通图片候选 -> dict(md5 -> record)。"""
    out = {}
    for m in msgs.values():
        if not isinstance(m, dict):
            continue
        t = _as_int(m.get("msgTime"))
        sender = m.get("sendNickName") or m.get("sendMemberName") or ""
        for e in m.get("elements") or []:
            if not isinstance(e, dict) or e.get("elementType") != 2:
                continue
            p = e.get("picElement")
            if not isinstance(p, dict):
                continue
            if _as_int(p.get("picSubType")) in STICKER_SUBTYPES or "\\Emoji\\" in (p.get("sourcePath") or ""):
                continue
            pw, ph = _as_int(p.get("picWidth")), _as_int(p.get("picHeight"))
            if pw and ph and max(pw, ph) <= SMALL_MAX:
                continue
            md5 = valid_md5(p.get("md5HexStr"))
            if not md5 or md5 in out:
                continue
            out[md5] = {
                "md5": md5,
                "fileName": p.get("fileName") or "",
                "size": _as_int(p.get("fileSize")),
                "w": pw,
                "h": ph,
                "time": t,
                "sender": str(sender or "")[:128],
                "sub": p.get("picSubType"),
                "local": p.get("sourcePath") or "",
                "origin": p.get("originImageUrl") or "",
            }
    return out


def _element_text(el) -> str:
    if not isinstance(el, dict):
        return ""
    for obj in (el.get("textElement"), el):
        if not isinstance(obj, dict):
            continue
        for key in ("content", "text", "str", "message"):
            value = obj.get(key)
            if isinstance(value, str) and value.strip():
                return value
    return ""


def extract_texts(msgs: dict) -> list[dict]:
    """从 QCE 消息里提取文本元素（兼容常见 textElement/content 形状）。"""
    out = []
    for mid, m in msgs.items():
        if not isinstance(m, dict):
            continue
        parts = []
        for e in m.get("elements") or []:
            if not isinstance(e, dict) or e.get("elementType") == 2:
                continue
            text = _element_text(e)
            if text:
                parts.append(text)
        if not parts:
            continue
        body = "\n".join(parts).strip()
        if not body:
            continue
        out.append({
            "msg_id": str(mid),
            "sender": str(m.get("sendNickName") or m.get("sendMemberName") or "")[:128],
            "time": _as_int(m.get("msgTime")),
            "text": body,
        })
    return out


def prefix_has_meta(data: bytes) -> bool:
    """前缀里有没有元数据迹象；数据不完整/不可靠时返回 True 走完整下载。"""
    if not data:
        return True
    if data[:8] == _PNG_SIG:
        off = 8
        try:
            while off + 8 <= len(data):
                ln, typ = struct.unpack(">I4s", data[off:off + 8])
                if typ == b"IDAT":
                    return False
                if typ in (b"tEXt", b"iTXt", b"zTXt", b"eXIf"):
                    return True
                if off + 12 + ln > len(data):
                    return True
                off += 12 + ln
            return True
        except struct.error:
            return True
    return any(marker in data for marker in _GEN_MARKERS)


def fetch_prefix(cfg: dict, rec: dict, rkey_box: dict, *, log=None, timeout: float = 30,
                 max_prefix: int = PREFIX_BYTES, opener=None, rkey_getter=None,
                 cancel_event=None) -> bytes | None:
    """取图片前 128 KiB（本地缓存优先，否则 Range 请求）。获取失败/不可靠返回 None。"""
    _check_cancel(cancel_event)
    local = valid_local_path(rec.get("local"))
    if local is not None:
        try:
            with local.open("rb") as fh:
                return fh.read(max_prefix)
        except OSError:
            pass
    origin = rec.get("origin")
    if not origin:
        return b""
    try:
        validate_origin(origin)
    except CollectError:
        return None
    getter = rkey_getter or rkey_box.get("refresh")
    for attempt in range(3):
        _check_cancel(cancel_event)
        if not rkey_box.get("v") or attempt > 0:
            try:
                fresh = getter() if callable(getter) else None
                if fresh:
                    rkey_box["v"] = fresh
            except Cancelled:
                raise
            except Exception:
                pass
        rk = rkey_box.get("v")
        if not rk:
            break
        try:
            req = urllib.request.Request(qq_url(origin, rk), headers={
                "User-Agent": "Mozilla/5.0", "Range": "bytes=0-%d" % (max_prefix - 1)})
            with open_direct(req, timeout, opener=opener) as resp:
                return _read_limited(resp, max_prefix, "图片前缀")
        except urllib.error.HTTPError as exc:
            try:
                exc.close()
            except Exception:  # noqa: BLE001
                pass
            if callable(log):
                log(f"前缀获取重试 {attempt + 1}：HTTP {exc.code}")
        except Cancelled:
            raise
        except (CollectError, urllib.error.URLError, OSError, TimeoutError) as exc:
            if callable(log):
                log(f"前缀获取重试 {attempt + 1}：{type(exc).__name__}")
    return None


def download_image(cfg: dict, rec: dict, rkey_box: dict, *, log=None, timeout: float = 30,
                   max_bytes: int = MAX_IMAGE_BYTES, opener=None, rkey_getter=None,
                   cancel_event=None) -> bytes:
    """下载图片全部字节（本地 sourcePath 优先，否则 QQ 源）；超过 max_bytes 抛 CollectError。"""
    _check_cancel(cancel_event)
    local = valid_local_path(rec.get("local"), max_bytes=max_bytes)
    if local is not None:
        try:
            with local.open("rb") as fh:
                data = fh.read(max_bytes + 1)
            if 0 < len(data) <= max_bytes:
                return data
        except OSError:
            pass
    origin = rec.get("origin") or ""
    validate_origin(origin)
    getter = rkey_getter or rkey_box.get("refresh")
    for attempt in range(3):
        _check_cancel(cancel_event)
        if not rkey_box.get("v") or attempt > 0:
            try:
                fresh = getter() if callable(getter) else None
                if fresh:
                    rkey_box["v"] = fresh
            except Cancelled:
                raise
            except Exception:
                pass
        rk = rkey_box.get("v")
        if not rk:
            break
        try:
            req = urllib.request.Request(qq_url(origin, rk), headers={"User-Agent": "Mozilla/5.0"})
            with open_direct(req, timeout, opener=opener) as resp:
                return _read_limited(resp, max_bytes, "图片")
        except urllib.error.HTTPError as exc:
            try:
                exc.close()
            except Exception:  # noqa: BLE001
                pass
            if callable(log):
                log(f"下载重试 {attempt + 1}：HTTP {exc.code}")
        except Cancelled:
            raise
        except (CollectError, urllib.error.URLError, OSError, TimeoutError) as exc:
            if isinstance(exc, CollectError) and "上限" in str(exc):
                raise
            if callable(log):
                log(f"下载重试 {attempt + 1}：{type(exc).__name__}")
    raise CollectError("图片下载失败（本地缓存不可用且 QQ 源取图失败）")
