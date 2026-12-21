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
import zlib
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
                b"v4_prompt", b"v4_negative_prompt", b"stealth_pngcomp", b"stealth_pnginfo")
_PNG_SIG = b"\x89PNG\r\n\x1a\n"
_MD5 = re.compile(r"^[0-9a-f]{32}$")
_SENDER_QQ = re.compile(r"^[1-9][0-9]{0,19}$")


def _sender_qq(msg, element=None) -> str:
    """从 QCE/NapCat 消息对象提取数字发送者 QQ；未知返回空串。"""
    for obj in (msg, element):
        if not isinstance(obj, dict):
            continue
        for key in ("senderUin", "senderUinStr", "sender_qq", "senderQq", "senderId", "senderUid", "uin"):
            value = obj.get(key)
            if isinstance(value, int) and not isinstance(value, bool):
                value = str(value)
            if isinstance(value, str):
                text = value.strip()
                if _SENDER_QQ.fullmatch(text):
                    return text
        sender = obj.get("sender")
        if isinstance(sender, dict):
            nested = _sender_qq(sender)
            if nested:
                return nested
    return ""


class CollectError(Exception):
    """可读的采集错误；消息中不包含 token、rkey 或完整 URL。"""

    def __init__(self, message: str = "", *, fatal: bool = False):
        super().__init__(message)
        self.fatal = fatal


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


def _parse_error_payload(raw: bytes) -> tuple[str, str]:
    """从 HTTP 错误响应提取 (result, message)；只返回脱敏后的短文本。"""
    text = raw[:8192].decode("utf-8", "replace").strip()
    if not text:
        return "", ""
    result, message = "", ""
    try:
        parsed = json.loads(text)
    except (ValueError, UnicodeError):
        parsed = None
    if isinstance(parsed, dict):
        for key in ("result", "retcode", "code"):
            value = parsed.get(key)
            if isinstance(value, (int, str)) and not isinstance(value, bool) and str(value).strip():
                result = str(value).strip()[:64]
                break
        for key in ("message", "msg", "errMsg", "error", "wording"):
            value = parsed.get(key)
            if isinstance(value, str) and value.strip():
                message = value.strip()[:160]
                break
            if isinstance(value, dict):
                inner = value.get("message") or value.get("msg") or value.get("detail")
                if isinstance(inner, str) and inner.strip():
                    message = inner.strip()[:160]
                    break
    elif len(text) <= 200 and "\n" not in text and "<" not in text:
        message = text[:160]
    if not result and message:
        match = re.search(r"result\s*[=:]\s*(-?\d+)", message)
        if match:
            result = match.group(1)
    return result, " ".join(message.split())


_HTTP_HINTS = {
    "-2": "原生消息查询失败，请确认 NapCat/QCE 登录账号已加入目标群且可读取消息历史",
    "2004007": "QCE 重试超限，多因时间窗口过宽或时间戳单位错误（startTime/endTime 必须是毫秒）；请缩小范围",
}


def _http_error_message(status: int, raw: bytes) -> tuple[str, bool]:
    result, _ = _parse_error_payload(raw)
    detail = f"result={result}" if re.fullmatch(r"-?[0-9]{1,9}", result) else ""
    text = f"接口返回 HTTP {status}" + (f"（{detail}）" if detail else "")
    hint = _HTTP_HINTS.get(result)
    if hint:
        text += "；" + hint
    return text, result == "-2"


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
            raw_error = exc.read(8192)
        except Exception:  # noqa: BLE001
            raw_error = b""
        try:
            exc.close()
        except Exception:  # noqa: BLE001
            pass
        message, fatal = _http_error_message(exc.code, raw_error)
        raise CollectError(message, fatal=fatal) from None
    except (urllib.error.URLError, OSError, TimeoutError):
        raise CollectError("接口连接失败或超时") from None
    try:
        parsed = json.loads(data.decode("utf-8", "replace"))
    except (ValueError, UnicodeError):
        raise CollectError("接口响应不是合法 JSON") from None
    if not isinstance(parsed, dict):
        raise CollectError("接口响应格式异常")
    return parsed


MAX_TOKEN_FILE_BYTES = 256 * 1024


def _read_token_bytes(path: Path) -> bytes:
    try:
        info = os.lstat(path)
    except OSError:
        raise CollectError("无法读取 QCE token 文件，请检查 QQChatExporter 是否已启动/登录，或检查 token 路径配置。") from None
    if (_link_like(info) or not stat.S_ISREG(info.st_mode)
            or info.st_size <= 0 or info.st_size > MAX_TOKEN_FILE_BYTES):
        raise CollectError("QCE token 文件不可用（需为普通小文件，且不能是链接）。")
    try:
        fd = os.open(str(path), os.O_RDONLY | getattr(os, "O_BINARY", 0))
    except OSError:
        raise CollectError("无法读取 QCE token 文件，请检查 QQChatExporter 是否已启动/登录，或检查 token 路径配置。") from None
    try:
        st = os.fstat(fd)
        if ((st.st_dev, st.st_ino) != (info.st_dev, info.st_ino)
                or not stat.S_ISREG(st.st_mode) or st.st_size > MAX_TOKEN_FILE_BYTES):
            raise CollectError("QCE token 文件在读取前已变化。")
        chunks = []
        total = 0
        while True:
            chunk = os.read(fd, min(65536, MAX_TOKEN_FILE_BYTES - total + 1))
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
            if total > MAX_TOKEN_FILE_BYTES:
                raise CollectError("QCE token 文件超过大小上限。")
        return b"".join(chunks)
    finally:
        os.close(fd)


def read_token(cfg: dict) -> str:
    path = cfg_mod.token_path(cfg)
    raw_bytes = _read_token_bytes(path)
    try:
        raw = json.loads(raw_bytes.decode("utf-8-sig"))
        token = raw.get("accessToken") if isinstance(raw, dict) else None
    except (OSError, ValueError, UnicodeDecodeError):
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
                if getattr(exc, "fatal", False):
                    raise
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
                    if getattr(exc, "fatal", False):
                        raise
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
    data = direct_json(str(cfg["onebot_url"]) + "/" + action.lstrip("/"), params, timeout=timeout,
                       opener=opener, cancel_event=cancel_event)
    if isinstance(data, dict):
        status = data.get("status")
        retcode = data.get("retcode")
        if status == "failed" or (retcode is not None and retcode not in (0, 1)):
            code = str(retcode) if re.fullmatch(r"-?[0-9]{1,9}", str(retcode)) else "unknown"
            raise CollectError(f"OneBot {action} 失败（retcode={code}）")
    return data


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
        except (CollectError, ValueError, TypeError) as exc:
            if callable(log):
                log(f"OneBot 取 rkey 失败（群 {g.get('code', '')}）：{exc}")
            continue
    return None


def valid_md5(value) -> str:
    md5 = str(value or "").lower()
    return md5 if _MD5.fullmatch(md5) else ""


def _link_like(info) -> bool:
    if stat.S_ISLNK(getattr(info, "st_mode", 0)):
        return True
    return bool(getattr(info, "st_file_attributes", 0) & 0x400)  # FILE_ATTRIBUTE_REPARSE_POINT


def _local_cache_dirs(cfg: dict | None) -> list[Path]:
    raw = cfg.get("local_cache_dirs") if isinstance(cfg, dict) else None
    if not isinstance(raw, (list, tuple)):
        return []
    out: list[Path] = []
    for item in raw:
        if not isinstance(item, str):
            continue
        text = item.strip()
        if (not text or len(text) > 500 or any(ord(ch) < 32 or ord(ch) == 127 for ch in text)):
            continue
        path = Path(text)
        if not path.is_absolute() or not path.drive or text.startswith(("\\\\", "//")):
            continue
        try:
            real = Path(os.path.realpath(path))
        except OSError:
            continue
        if real.is_dir() and real not in out:
            out.append(real)
        if len(out) >= 16:
            break
    return out


def valid_local_path(raw, max_bytes: int = MAX_IMAGE_BYTES,
                     cache_dirs: list[Path] | tuple = ()) -> Path | None:
    """仅允许配置白名单目录内的普通文件；逐级 lstat 拒绝符号链接/重解析点与穿越。"""
    if not isinstance(raw, str) or not raw or "\x00" in raw or len(raw) > 1000:
        return None
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in raw):
        return None
    if not cache_dirs:
        return None
    if raw.startswith(("\\\\", "//")):
        return None
    try:
        path = Path(raw)
        if not path.is_absolute() or not path.drive:
            return None
        tail = raw[2:] if len(raw) >= 2 and raw[1] == ":" else raw
        if ":" in tail:
            return None
        segs = [s for s in tail.replace("\\", "/").split("/") if s]
        if not segs or any(s in (".", "..") for s in segs):
            return None
        cand = Path(os.path.abspath(str(path)))
    except (OSError, ValueError):
        return None
    for root in cache_dirs:
        try:
            root_abs = Path(os.path.abspath(str(root)))
            rel = os.path.relpath(str(cand), str(root_abs))
            if rel == "." or rel.startswith("..") or os.path.isabs(rel):
                continue
            rel_parts = Path(rel).parts
            if not rel_parts:
                continue
            cur = root_abs
            root_st = os.lstat(cur)
            if _link_like(root_st) or not stat.S_ISDIR(root_st.st_mode):
                continue
            ok = True
            for idx, part in enumerate(rel_parts):
                cur = cur / part
                st = os.lstat(cur)
                if _link_like(st):
                    ok = False
                    break
                if idx < len(rel_parts) - 1:
                    if not stat.S_ISDIR(st.st_mode):
                        ok = False
                        break
                elif (not stat.S_ISREG(st.st_mode) or st.st_size <= 0
                      or st.st_size > max_bytes):
                    ok = False
                    break
            if ok:
                return Path(raw)
        except (OSError, ValueError):
            continue
    return None


def _open_local_image(cfg: dict, raw, max_bytes: int):
    """校验并在打开后复核 fstat/lstat 身份，避免 lstat→open 替换竞态。"""
    path = valid_local_path(raw, max_bytes=max_bytes, cache_dirs=_local_cache_dirs(cfg))
    if path is None:
        return None
    try:
        fd = os.open(str(path), os.O_RDONLY | getattr(os, "O_BINARY", 0))
    except OSError:
        return None
    try:
        st = os.fstat(fd)
        lst = os.lstat(path)
        if (_link_like(lst) or not stat.S_ISREG(st.st_mode)
                or (st.st_dev, st.st_ino) != (lst.st_dev, lst.st_ino)
                or st.st_size <= 0 or st.st_size > max_bytes):
            os.close(fd)
            return None
        return path, os.fdopen(fd, "rb"), st
    except (OSError, ValueError):
        try:
            os.close(fd)
        except OSError:
            pass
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
            sender_qq = _sender_qq(m, e)
            if not md5:
                continue
            if md5 in out:
                rec = out[md5]
                if sender_qq and sender_qq not in rec["sender_qqs"]:
                    rec["sender_qqs"].append(sender_qq)
                continue
            out[md5] = {
                "md5": md5,
                "fileName": p.get("fileName") or "",
                "size": _as_int(p.get("fileSize")),
                "w": pw,
                "h": ph,
                "time": t,
                "sender": str(sender or "")[:128],
                "sender_qq": sender_qq,
                "sender_qqs": [sender_qq] if sender_qq else [],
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
            "sender_qq": _sender_qq(m),
            "time": _as_int(m.get("msgTime")),
            "text": body,
        })
    return out


def _unfilter_row(ftype: int, row: bytearray, prev: bytearray | None, bpp: int) -> bytearray:
    n = len(row)
    if ftype == 0:
        return row
    if ftype == 1:
        for i in range(bpp, n):
            row[i] = (row[i] + row[i - bpp]) & 255
    elif ftype == 2:
        if prev:
            for i in range(n):
                row[i] = (row[i] + prev[i]) & 255
    elif ftype == 3:
        for i in range(n):
            left = row[i - bpp] if i >= bpp else 0
            up = prev[i] if prev else 0
            row[i] = (row[i] + ((left + up) >> 1)) & 255
    elif ftype == 4:
        for i in range(n):
            a = row[i - bpp] if i >= bpp else 0
            b = prev[i] if prev else 0
            c = prev[i - bpp] if (prev and i >= bpp) else 0
            p = a + b - c
            pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
            pred = a if pa <= pb and pa <= pc else (b if pb <= pc else c)
            row[i] = (row[i] + pred) & 255
    else:
        raise ValueError("bad filter")
    return row


def _png_prefix_stealth(data: bytes) -> bool:
    """从 PNG 前缀（IHDR + 部分 IDAT）判断是否有 stealth_pnginfo/comp 标记位。"""
    if len(data) < 33:
        return False
    off = 8
    width = height = color = None
    idat = bytearray()
    try:
        while off + 8 <= len(data):
            ln, typ = struct.unpack_from(">I4s", data, off)
            end = off + 8 + ln
            body = data[off + 8:min(end, len(data))]
            if typ == b"IHDR" and len(body) >= 13:
                width, height = struct.unpack_from(">II", body, 0)
                color = body[9]
            elif typ == b"IDAT":
                idat.extend(body)
                if len(idat) >= 131072 or end > len(data):
                    break
            elif typ == b"IEND" or end > len(data):
                break
            off = end + 4
    except (struct.error, IndexError):
        return False
    if not width or not height or color not in (2, 6) or not idat:
        return False
    channels = 4 if color == 6 else 3
    need = 120 if channels == 4 else 40
    try:
        decoder = zlib.decompressobj()
        if width >= need:
            row_size = 1 + need * channels
            raw = decoder.decompress(bytes(idat), row_size)
            if len(raw) < row_size:
                return False
            row = _unfilter_row(raw[0], bytearray(raw[1:]), None, channels)
            values = row[3::4] if channels == 4 else row
        else:
            rows = (need + width - 1) // width
            row_size = 1 + width * channels
            raw = decoder.decompress(bytes(idat), row_size * rows)
            if len(raw) < row_size * rows:
                return False
            prev = None
            values = bytearray()
            pos = 0
            for _ in range(rows):
                row = _unfilter_row(raw[pos], bytearray(raw[pos + 1:pos + row_size]), prev, channels)
                prev = row
                values.extend(row[3::4] if channels == 4 else row)
                pos += row_size
    except (zlib.error, ValueError):
        return False
    if len(values) < need:
        return False
    signature = bytearray()
    for byte in range(15):
        value = 0
        for bit in range(8):
            value = (value << 1) | (values[byte * 8 + bit] & 1)
        signature.append(value)
    try:
        text = signature.decode("ascii")
    except UnicodeDecodeError:
        return False
    return text in ("stealth_pnginfo", "stealth_pngcomp", "stealth_rgbinfo", "stealth_rgbcomp")


_PNG_TEXT_CHUNKS = (b"tEXt", b"iTXt", b"zTXt")
_PNG_TEXT_KEYS = (b"Comment\x00", b"Description\x00", b"parameters\x00", b"prompt\x00",
                  b"workflow\x00", b"Software\x00", b"Source\x00")


def prefix_needs_tail(data: bytes) -> bool:
    """PNG 前缀是否在 IEND/文本块之前被截断（IDAT 之后可能还有文本块）。"""
    if not data or data[:8] != _PNG_SIG:
        return False
    off = 8
    try:
        while off + 8 <= len(data):
            ln, typ = struct.unpack_from(">I4s", data, off)
            if typ in (b"tEXt", b"iTXt", b"zTXt", b"eXIf"):
                return False
            if typ == b"IEND":
                return False
            if off + 12 + ln > len(data):
                return True
            off += 12 + ln
        return True
    except struct.error:
        return False


def tail_has_meta(tail: bytes | None) -> bool:
    """在文件尾部（可能非块对齐）保守搜索 PNG 文本块签名与已知元数据键。"""
    if not tail:
        return False
    for kind in _PNG_TEXT_CHUNKS:
        pos = 0
        while True:
            idx = tail.find(kind, pos)
            if idx < 0:
                break
            pos = idx + 1
            body = idx + 4
            if any(tail[body:body + len(key)] == key for key in _PNG_TEXT_KEYS):
                return True
            if idx >= 4:
                ln = struct.unpack_from(">I", tail, idx - 4)[0]
                if 0 < ln < 4 * 1024 * 1024 and body < len(tail):
                    if any(tail[body:body + len(key)] == key for key in _PNG_TEXT_KEYS):
                        return True
    return False


def prefix_has_meta(data: bytes) -> bool:
    """前缀里有没有元数据迹象；数据不完整/不可靠时返回 True 走完整下载。"""
    if not data:
        return True
    if data[:8] == _PNG_SIG:
        off = 8
        try:
            while off + 8 <= len(data):
                ln, typ = struct.unpack(">I4s", data[off:off + 8])
                if typ in (b"tEXt", b"iTXt", b"zTXt", b"eXIf"):
                    return True
                if typ == b"IEND":
                    break
                if off + 12 + ln > len(data):
                    if typ != b"IDAT":
                        return True
                    break
                off += 12 + ln
            return _png_prefix_stealth(data)
        except struct.error:
            return True
    return any(marker in data for marker in _GEN_MARKERS)


def fetch_prefix(cfg: dict, rec: dict, rkey_box: dict, *, log=None, timeout: float = 30,
                 max_prefix: int = PREFIX_BYTES, opener=None, rkey_getter=None,
                 cancel_event=None) -> bytes | None:
    """取图片前 128 KiB（本地缓存优先，否则 Range 请求）。获取失败/不可靠返回 None。"""
    _check_cancel(cancel_event)
    opened = _open_local_image(cfg, rec.get("local"), MAX_IMAGE_BYTES)
    if opened is not None:
        _path, fh, _st = opened
        try:
            with fh:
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


def fetch_tail(cfg: dict, rec: dict, rkey_box: dict, *, log=None, timeout: float = 30,
               tail_bytes: int = PREFIX_BYTES, opener=None, rkey_getter=None,
               cancel_event=None) -> bytes | None:
    """取图片最后 tail_bytes 字节（用于检查 IDAT 之后的文本元数据）；失败返回 None。"""
    _check_cancel(cancel_event)
    opened = _open_local_image(cfg, rec.get("local"), MAX_IMAGE_BYTES)
    if opened is not None:
        _path, fh, st = opened
        try:
            with fh:
                size = st.st_size
                fh.seek(max(0, size - tail_bytes))
                return fh.read(tail_bytes)
        except OSError:
            pass
    origin = rec.get("origin")
    if not origin:
        return b""
    try:
        validate_origin(origin)
    except CollectError:
        return None
    size = _as_int(rec.get("size"))
    if size <= tail_bytes:
        return None
    start = size - tail_bytes
    getter = rkey_getter or rkey_box.get("refresh")
    for attempt in range(2):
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
                "User-Agent": "Mozilla/5.0", "Range": f"bytes={start}-"})
            with open_direct(req, timeout, opener=opener) as resp:
                status = getattr(resp, "status", None) or resp.getcode()
                if status != 206:
                    return None
                return _read_limited(resp, tail_bytes, "图片尾部")
        except urllib.error.HTTPError as exc:
            try:
                exc.close()
            except Exception:  # noqa: BLE001
                pass
            if callable(log):
                log(f"尾部探测重试 {attempt + 1}：HTTP {exc.code}")
        except Cancelled:
            raise
        except (CollectError, urllib.error.URLError, OSError, TimeoutError) as exc:
            if callable(log):
                log(f"尾部探测重试 {attempt + 1}：{type(exc).__name__}")
    return None


def download_image(cfg: dict, rec: dict, rkey_box: dict, *, log=None, timeout: float = 30,
                   max_bytes: int = MAX_IMAGE_BYTES, opener=None, rkey_getter=None,
                   cancel_event=None) -> bytes:
    """下载图片全部字节（本地 sourcePath 优先，否则 QQ 源）；超过 max_bytes 抛 CollectError。"""
    _check_cancel(cancel_event)
    opened = _open_local_image(cfg, rec.get("local"), max_bytes)
    if opened is not None:
        _path, fh, _st = opened
        try:
            with fh:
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
