"""无头渲染：临时随机 token harness、分步取图、落盘与联系表。"""
from __future__ import annotations

import base64
import hashlib
import io
import json
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import cdp, checks
from .errors import PrevizError

STATIC_DIR = Path(__file__).resolve().parents[1] / "static"
VALID_MODES = ("standard", "depth", "lineart", "normal")


def parse_modes(mode_arg: str, modes_arg: str | None):
    mode_arg = (mode_arg or "standard").strip().lower()
    if mode_arg not in VALID_MODES:
        raise PrevizError("bad_param", f"不支持的渲染模式：{mode_arg}（可选 {', '.join(VALID_MODES)}）")
    if not modes_arg:
        return [mode_arg]
    out = []
    for raw in str(modes_arg).split(","):
        m = raw.strip().lower()
        if not m:
            continue
        if m not in VALID_MODES:
            raise PrevizError("bad_param", f"不支持的渲染模式：{m}（可选 {', '.join(VALID_MODES)}）")
        if m not in out:
            out.append(m)
    return out or [mode_arg]


class HarnessServer:
    """短生命周期 127.0.0.1 静态 harness 服务器，所有路径带随机 token。"""
    def __init__(self, catalog: dict, token: str | None = None):
        self.token = token or secrets.token_urlsafe(16)
        self.catalog = catalog
        self.httpd = None
        self.thread = None

    def _handler(self):
        token = self.token
        catalog_bytes = json.dumps(self.catalog, ensure_ascii=False).encode("utf-8")
        files = {}
        for name in ("headless.html", "projections.js", "engine.js", "headless.js"):
            p = STATIC_DIR / name
            if not p.is_file():
                raise PrevizError("storage_error", f"缺少无头页面资源：{name}")
            files[name] = p.read_bytes()

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):  # noqa: D401
                return

            def do_GET(self):
                path = self.path.split("?", 1)[0]
                prefix = "/" + token + "/"
                if not path.startswith(prefix):
                    body = b"not found"
                    self.send_response(404)
                    self.send_header("Content-Type", "text/plain")
                    self.send_header("Content-Length", str(len(body)))
                    self.send_header("Connection", "close")
                    self.end_headers()
                    self.wfile.write(body)
                    return
                name = path[len(prefix):]
                if name == "boot.json":
                    body, ctype = catalog_bytes, "application/json; charset=utf-8"
                elif name in files:
                    ctype = "text/html; charset=utf-8" if name.endswith(".html") else "text/javascript; charset=utf-8"
                    body = files[name]
                else:
                    body = b"not found"
                    self.send_response(404)
                    self.send_header("Content-Type", "text/plain")
                    self.send_header("Content-Length", str(len(body)))
                    self.send_header("Connection", "close")
                    self.end_headers()
                    self.wfile.write(body)
                    return
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Connection", "close")
                self.end_headers()
                try:
                    self.wfile.write(body)
                except (BrokenPipeError, ConnectionResetError, OSError):
                    pass

        return Handler

    def start(self):
        handler = self._handler()
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.httpd.daemon_threads = True
        self.thread = threading.Thread(target=self.httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        self.thread.start()
        return self.url("headless.html")

    def url(self, name: str):
        port = self.httpd.server_address[1]
        return f"http://127.0.0.1:{port}/{self.token}/{name}"

    def close(self):
        if self.httpd is not None:
            try:
                self.httpd.shutdown()
            except Exception:  # noqa: BLE001
                pass
            try:
                self.httpd.server_close()
            except Exception:  # noqa: BLE001
                pass
            self.httpd = None
        if self.thread is not None:
            try:
                self.thread.join(2.0)
            except Exception:  # noqa: BLE001
                pass
            self.thread = None


class _DefaultSessionFactory:
    def __init__(self, catalog: dict, browser=None):
        self.catalog = catalog
        self.browser = browser
        self.server = None

    def __enter__(self):
        self.server = HarnessServer(self.catalog)
        url = self.server.start()
        self.ctx = cdp.BrowserContext(url, browser=self.browser)
        try:
            self.session = self.ctx.__enter__()
        except BaseException:
            self.server.close()
            raise
        return self.session

    def __exit__(self, exc_type, exc, tb):
        try:
            self.ctx.__exit__(exc_type, exc, tb)
        finally:
            if self.server:
                self.server.close()


def _decode_png(data_url: str) -> bytes:
    if not isinstance(data_url, str) or "," not in data_url:
        raise PrevizError("render_failed", "浏览器返回的渲染结果无效")
    head, b64 = data_url.split(",", 1)
    if not head.startswith("data:image/png;base64"):
        raise PrevizError("render_failed", "浏览器返回的渲染结果不是 PNG")
    try:
        return base64.b64decode(b64, validate=False)
    except Exception as exc:  # noqa: BLE001
        raise PrevizError("render_failed", "PNG 解码失败") from exc


def _pass_opts(mode: str, bbox_overlay: bool, grid: bool):
    return {
        "renderMode": mode,
        "bboxOverlay": bool(bbox_overlay) if mode == "standard" else False,
        "grid": bool(grid) if mode == "standard" else False,
    }


def render_jobs(jobs: list[dict], catalog: dict, *, browser=None, session_factory=None, job_timeout: float = 180.0):
    """执行渲染任务；jobs 元素：
    {name, spec(归一化 scene), raw_spec, width, height, primary_out, out_json, modes, bbox, grid}
    """
    results = []
    if not jobs:
        return results
    factory = session_factory() if callable(session_factory) else (session_factory or _DefaultSessionFactory(catalog, browser))

    def _call(session, method, *args, timeout=None):
        fn = getattr(session, method)
        if timeout is not None and getattr(session, "supports_timeout", False):
            return fn(*args, timeout=timeout)
        return fn(*args)

    with factory as session:
        for job in jobs:
            name = job.get("name", "shot")
            deadline = time.monotonic() + float(job_timeout)
            def remain():
                left = deadline - time.monotonic()
                if left <= 0.05:
                    raise PrevizError("render_failed", f"{name} 渲染超时（预算 {job_timeout:g}s）")
                return min(left, 60.0)
            try:
                width = int(job["width"])
                height = int(job["height"])
                modes = list(job["modes"])
                bbox = job.get("bbox", True)
                grid = job.get("grid", True)
                _call(session, "load_scene", job["spec"], timeout=remain())
                remain()
                compiled = _call(session, "compile", width, height, timeout=remain())
                remain()
                images = {}
                for m in modes:
                    opts = {"width": width, "height": height, "renderMode": m,
                            "bboxOverlay": bool(bbox) if m == "standard" else False,
                            "grid": bool(grid) if m == "standard" else False}
                    if m == "standard":
                        opts["precompiled"] = compiled
                    data_url = _call(session, "render_data_url", opts, timeout=remain())
                    remain()
                    images[m] = _decode_png(data_url)
                out = save_shot(compiled, images, job)
                results.append(out)
            except PrevizError:
                raise
            except BaseException as exc:  # noqa: BLE001
                if isinstance(exc, (KeyboardInterrupt, SystemExit)):
                    raise
                raise PrevizError("render_failed", f"{name} 渲染失败：{type(exc).__name__}: {str(exc)[:180]}",
                                  "请检查浏览器是否可正常启动或增大超时") from exc
    return results


def save_shot(compiled: dict, images: dict, job: dict) -> dict:
    width, height = int(job["width"]), int(job["height"])
    modes = list(job["modes"])
    primary_out = Path(job["primary_out"])
    primary_out.parent.mkdir(parents=True, exist_ok=True)
    compiled = checks.add_extra_warnings(compiled, job.get("raw_spec") or {}, width, height)
    rendered = {}
    for idx, m in enumerate(modes):
        target = primary_out if idx == 0 else primary_out.with_name(f"{primary_out.stem}_{m}{primary_out.suffix}")
        try:
            target.write_bytes(images[m])
        except OSError as exc:
            raise PrevizError("write_failed", f"写入图片失败：{target.name}") from exc
        rendered[m] = str(target.resolve())
    primary_mode = modes[0]
    primary_bytes = images[primary_mode]
    compiled["generator"] = "bridge-studio-previz/1.0.0"
    compiled["width"] = width
    compiled["height"] = height
    compiled["rendered_png"] = rendered[primary_mode]
    compiled["rendered_png_bytes"] = len(primary_bytes)
    skel_items = (compiled.get("moss_draft_skeleton") or {}).get("items") or []
    skel_sig_payload = json.dumps(
        {"w": width, "h": height, "items": [[it.get("label"), it.get("bbox")] for it in skel_items]},
        separators=(",", ":"),
    ).encode("utf-8")
    # Same integrity fields as prompt-craft's frustum_preview.py, minus its generator signature.
    compiled["verification"] = {
        "schema_version": "frustum_v2",
        "workflow": "standard",
        "png_sha256": hashlib.sha256(primary_bytes).hexdigest()[:16],
        "skeleton_hash": hashlib.sha256(skel_sig_payload).hexdigest()[:16],
        "items_signature": [
            {
                "name": it.get("name"),
                "label": it.get("label"),
                "bbox_xyxy": it.get("bbox"),
                "aspect_ratio": round(
                    (it["bbox"][2] - it["bbox"][0]) / max(1, (it["bbox"][3] - it["bbox"][1])), 3
                ) if len(it.get("bbox") or []) == 4 else None,
            }
            for it in skel_items
        ],
    }
    if len(modes) > 1:
        compiled["rendered_passes"] = rendered
    out_json = job.get("out_json")
    if out_json:
        p = Path(out_json)
        p.parent.mkdir(parents=True, exist_ok=True)
        try:
            p.write_text(json.dumps(compiled, ensure_ascii=False, indent=2), encoding="utf-8")
        except OSError as exc:
            raise PrevizError("write_failed", f"写入 JSON 失败：{p.name}") from exc
    warnings = compiled.get("topology_warnings") or []
    return {
        "name": job.get("name", primary_out.stem),
        "png": rendered[primary_mode],
        "passes": rendered if len(modes) > 1 else None,
        "json": str(Path(out_json).resolve()) if out_json else None,
        "modes": modes,
        "warnings_count": len(warnings),
        "warnings": warnings,
        "compiled": compiled,
        "images": images,
    }


def _sheet_font(size=13):
    try:
        from PIL import ImageFont
    except Exception as exc:  # noqa: BLE001
        raise PrevizError("render_failed", "缺少 Pillow，无法生成联系表") from exc
    candidates = []
    if __import__("os").name == "nt":
        windir = __import__("os").environ.get("WINDIR")
        if windir:
            candidates += [str(Path(windir) / "Fonts" / n) for n in ("msyh.ttc", "msyhbd.ttc", "simhei.ttf", "arialbd.ttf")]
    candidates += ["/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
                   "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
                   "/Library/Fonts/Arial Bold.ttf"]
    for c in candidates:
        try:
            if Path(c).is_file():
                return ImageFont.truetype(c, size)
        except Exception:  # noqa: BLE001
            continue
    try:
        return ImageFont.load_default(size=size)
    except Exception:  # noqa: BLE001
        return ImageFont.load_default()


def build_contact_sheet(entries: list[tuple[str, bytes, dict]], out_path: Path, cols_override: int = 0):
    from PIL import Image, ImageDraw
    if not entries:
        return
    n = len(entries)
    if cols_override and cols_override > 0:
        cols = min(n, cols_override)
    else:
        cols = n if n <= 3 else (2 if n == 4 else (3 if n <= 9 else 4))
    rows = (n + cols - 1) // cols
    tile_w = 640 if cols == 1 else (540 if cols == 2 else (400 if cols == 3 else 320))
    header_h = 34
    pad = 14
    imgs = []
    max_tile_h = 0
    for name, img_bytes, compiled in entries:
        with Image.open(io.BytesIO(img_bytes)) as src:
            im = src.convert("RGB")
            scale = tile_w / max(im.width, 1)
            th = max(1, int(round(im.height * scale)))
            im = im.resize((tile_w, th), Image.Resampling.LANCZOS)
        max_tile_h = max(max_tile_h, th)
        imgs.append((name, im, compiled))
    cell_w = tile_w
    cell_h = header_h + max_tile_h
    sheet_w = pad + cols * (cell_w + pad)
    sheet_h = pad + rows * (cell_h + pad)
    sheet = Image.new("RGB", (sheet_w, sheet_h), (11, 17, 32))
    draw = ImageDraw.Draw(sheet)
    font = _sheet_font(13)
    for idx, (name, im, compiled) in enumerate(imgs):
        r, c = divmod(idx, cols)
        x0 = pad + c * (cell_w + pad)
        y0 = pad + r * (cell_h + pad)
        draw.rectangle([x0 - 1, y0 - 1, x0 + cell_w + 1, y0 + cell_h + 1], outline=(51, 65, 85), width=1)
        draw.rectangle([x0, y0, x0 + cell_w, y0 + header_h], fill=(15, 23, 42))
        cam = compiled.get("camera") or {}
        warns = compiled.get("topology_warnings") or []
        meta = f"{name}  |  {cam.get('equiv_focal_mm', '?')}mm  P:{cam.get('pitch_deg', 0)}  R:{cam.get('roll_deg', 0)}"
        draw.text((x0 + 8, y0 + 9), meta, fill=(226, 232, 240), font=font)
        if not warns:
            badge, b_col = "CLEAN", (16, 185, 129)
        else:
            first_code = str(warns[0]).split(":", 1)[0].strip()
            badge, b_col = f"{len(warns)} WARN: {first_code}", (245, 158, 11)
        bbox = draw.textbbox((0, 0), badge, font=font)
        bw = (bbox[2] - bbox[0]) + 14
        bx0 = max(x0 + cell_w - bw - 6, x0 + int(tile_w * 0.56))
        draw.rectangle([bx0, y0 + 5, bx0 + bw, y0 + header_h - 5], fill=b_col)
        draw.text((bx0 + 7, y0 + 9), badge, fill=(15, 23, 42), font=font)
        iy = y0 + header_h + (max_tile_h - im.height) // 2
        sheet.paste(im, (x0, iy))
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        sheet.save(out_path, format="PNG")
    except OSError as exc:
        raise PrevizError("write_failed", "写入联系表失败") from exc
    return {"path": str(out_path.resolve()), "cols": cols, "rows": rows, "shots": n}
