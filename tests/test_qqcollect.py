"""群聊采集器（独立版）离线测试：隔离 Studio 副本、模拟 QCE/OneBot、模拟能力提供者。"""
from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import shutil
import struct
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse
import urllib.request
import zlib
from contextlib import ExitStack, contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
GROUP = "12345678"
TOKEN = "secret-token"
MD5_RE = __import__("re").compile(r"^[0-9a-f]{32}$")

IMAGE_META = {
    "has_metadata": True, "matched": True,
    "positive": "a cat, masterpiece", "negative": "lowres, blurry",
    "model": "test.safetensors",
    "groups": [{"loras": [
        {"name": "styleA.safetensors", "model_weight": 0.8, "clip_weight": 1.0, "active": True},
        {"name": "off.safetensors", "model_weight": 1.0, "clip_weight": 1.0, "active": False},
    ]}],
    "sampler": {"steps": 20, "cfg": 7.0, "sampler": "euler", "scheduler": "normal", "seed": 42, "seed_text": "42"},
    "size": [1024, 1024], "source": "comfyui", "reason": "ComfyUI 绘图元数据", "preview_b64": "dGVzdA==",
}
NO_META = {"has_metadata": False, "matched": False, "positive": "", "negative": "", "groups": [],
           "model": "", "sampler": {}, "size": [0, 0], "source": "none", "reason": "未发现绘图提示词或 LoRA"}


def setUpModule():
    global app, home, plugins, CliError, _scope
    scope = ExitStack()
    unittest.addModuleCleanup(scope.close)
    _scope = scope
    app = Path(scope.enter_context(tempfile.TemporaryDirectory(dir=ROOT / "tests", prefix="qa-qqcollect-")))
    (app / "py/agentbridge").mkdir(parents=True)
    for name in ("__init__.py", "config.py", "plugins.py", "output.py", "pathsafe.py", "filelock.py",
                 "plugin_catalog.py", "sqlite_util.py", "media_meta.py", "registry.py", "workflow_store.py",
                 "permissions.py", "plugin_logs.py", "plugin_settings.py"):
        src = ROOT / "py" / "agentbridge" / name
        (app / "py" / "agentbridge" / name).write_bytes(src.read_bytes())
    shutil.copytree(ROOT / "plugins" / "qqcollect", app / "plugins" / "qqcollect",
                    ignore=shutil.ignore_patterns("__pycache__"))
    workflows = app / "workflows"
    workflows.mkdir()
    (workflows / "demo.json").write_text(json.dumps({
        "id": "demo", "name": "演示工作流", "prompt_slot": "positive", "api_file": "demo.api.json",
        "fields": [
            {"key": "positive", "node": "1", "input": "text", "type": "textarea"},
            {"key": "negative", "node": "2", "input": "text", "type": "textarea"},
            {"key": "seed", "node": "3", "input": "seed", "type": "seed"},
        ],
        "defaults": {"positive": "", "negative": "", "seed": 1},
    }, ensure_ascii=False), encoding="utf-8")
    (workflows / "demo.api.json").write_text("{}", encoding="utf-8")
    (workflows / "multi.json").write_text(json.dumps({
        "id": "multi", "name": "多模式工作流", "prompt_slot": "positive", "api_file": "multi.a.api.json",
        "api_variants": {"a": "multi.a.api.json", "b": "multi.b.api.json"}, "variant_field": "mode",
        "default_variant": "a",
        "fields": [
            {"key": "positive", "node": "1", "input": "text", "type": "textarea"},
            {"key": "mode", "type": "text", "virtual": True},
            {"key": "negative", "node": "2", "input": "text", "type": "textarea", "variants": ["b"]},
            {"key": "seed_a", "node": "3", "input": "seed", "type": "seed", "variants": ["a"]},
            {"key": "seed_b", "node": "4", "input": "seed", "type": "seed", "variants": ["b"]},
        ],
        "defaults": {"mode": "a"},
    }, ensure_ascii=False), encoding="utf-8")
    (workflows / "multi.a.api.json").write_text("{}", encoding="utf-8")
    (workflows / "multi.b.api.json").write_text("{}", encoding="utf-8")
    (workflows / "noslot.json").write_text(json.dumps({
        "id": "noslot", "name": "无正向字段", "api_file": "noslot.api.json",
        "fields": [{"key": "seed", "node": "3", "input": "seed", "type": "seed"}],
        "defaults": {"seed": 1},
    }, ensure_ascii=False), encoding="utf-8")
    (workflows / "noslot.api.json").write_text("{}", encoding="utf-8")

    home = app / "isolated-home"
    home.mkdir()
    (home / "config.json").write_text("{}", encoding="utf-8")
    scope.enter_context(patch.dict(os.environ))
    for key in list(os.environ):
        if key.upper().startswith(("AGENT_BRIDGE_", "INTAKE_", "EXTRACTOR_", "TAG_LIBRARY_", "PREVIZ_", "COMFY")):
            del os.environ[key]
    os.environ.update(AGENT_BRIDGE_ROOT=str(app), AGENT_BRIDGE_HOME=str(home))
    scope.enter_context(patch.object(sys, "path", [str(app / "py"), *sys.path]))
    scope.enter_context(patch.dict(sys.modules))
    for name in list(sys.modules):
        if name == "agentbridge" or name.startswith(("agentbridge.", "agentbridge_plugin_")):
            del sys.modules[name]
    from agentbridge import plugins
    from agentbridge.output import CliError
    if str(plugins.config.ROOT) != str(app):
        raise AssertionError("host root not isolated")


def png_bytes(text=None, workflow=None, size=(1024, 1024), color=(10, 20, 30)):
    from PIL import Image, PngImagePlugin

    info = PngImagePlugin.PngInfo()
    if text is not None:
        info.add_text("prompt", text)
    if workflow is not None:
        info.add_text("workflow", workflow)
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, "PNG", pnginfo=info)
    return buf.getvalue()


def api_graph(prompt="a cat"):
    return json.dumps({
        "1": {"class_type": "KSampler", "inputs": {"seed": 42, "steps": 20, "cfg": 7, "positive": ["2", 0],
                                                     "negative": ["3", 0]}},
        "2": {"class_type": "CLIPTextEncode", "inputs": {"text": prompt}},
        "3": {"class_type": "CLIPTextEncode", "inputs": {"text": "lowres"}},
        "4": {"class_type": "SaveImage", "inputs": {"images": ["1", 0]}},
    })


def ui_workflow():
    return json.dumps({"nodes": [{"id": 1, "type": "KSampler", "mode": 0, "inputs": []}],
                       "links": [[1, 2, 0, 3, 0, "MODEL"]], "last_node_id": 3, "last_link_id": 1,
                       "version": 0.4})


def pic_element(md5, size=len(b""), w=1024, h=1024, origin="/img/cat.png", subtype=0, source_path="",
                file_name="cat.png"):
    return {"elementType": 2, "picElement": {
        "md5HexStr": md5, "fileName": file_name, "fileSize": size, "picWidth": w, "picHeight": h,
        "picSubType": subtype, "sourcePath": source_path, "originImageUrl": origin,
    }}


def message(mid, when, elements, sender="Alice", sender_qq=""):
    data = {"msgId": mid, "msgTime": int(when), "sendNickName": sender, "elements": elements}
    if sender_qq:
        data["senderUin"] = sender_qq
    return data


class MockCaps:
    def __init__(self):
        self.image_results = {}
        self.default_image = IMAGE_META
        self.text_fn = lambda text: {"has_metadata": False, "matched": ("PROMPT" in text or "Steps:" in text or "a cat" in text),
                                     "positive": text if ("PROMPT" in text or "a cat" in text) else "",
                                     "negative": "", "groups": [], "model": "", "sampler": {}, "size": [],
                                     "source": "comfyui" if "PROMPT" in text else "text", "reason": "测试文本"}
        self.enabled = {"asset.inspect", "asset.libraries", "asset.contribute", "annotations.update",
                        "run.submit", "prompt.save", "prompt.libraries"}
        self.calls = []
        self.text_calls = []
        self.annotations_fail = False
        self.next_id = 7
        self.plugins = {
            "asset.inspect": "intake", "asset.libraries": "intake", "asset.contribute": "intake",
            "annotations.update": "annotations", "run.submit": "run",
            "prompt.save": "extractor", "prompt.libraries": "extractor",
        }

    def providers(self, name):
        if name in self.enabled and name in self.plugins:
            return [{"plugin": self.plugins[name]}]
        return []

    def call(self, name, payload, plugin=None):
        self.calls.append({"name": name, "payload": payload, "plugin": plugin})
        if name not in self.enabled:
            raise CliError("capability_not_found", "no")
        if name == "asset.inspect":
            if "image_b64" in payload:
                raw = base64.b64decode(payload["image_b64"])
                return {"result": dict(self.image_results.get(hashlib.md5(raw).hexdigest(), self.default_image))}
            text = payload.get("text", "")
            self.text_calls.append(text)
            return {"result": dict(self.text_fn(text))}
        if name == "asset.libraries":
            return {"result": {"libraries": [
                {"id": "promptlib", "name": "提示词库", "type": "prompt-json", "enabled": True, "default": True},
                {"id": "stylelib", "name": "画风库", "type": "style-md", "enabled": True},
            ]}}
        if name == "asset.list":
            return {"result": {"scope": "current", "items": [{"id": 123, "has_style": True,
                                                            "preview_sha256": "different"}]}}
        if name == "asset.source":
            return {"result": {"collections": ["stylelib"], "style": self.stored_style}}
        if name == "asset.contribute":
            value = self.next_id
            self.next_id += 1
            return {"result": {"id": value, "duplicate": False, "has_original": bool(payload.get("keep_original")),
                               "preview_ready": True, "legacy_status": "disabled"}}
        if name == "annotations.update":
            if self.annotations_fail:
                raise CliError("unavailable", "标注服务不可用")
            return {"result": {"type": payload.get("type"), "id": payload.get("id"),
                               "favorite": bool(payload.get("favorite"))}}
        if name == "run.submit":
            return {"result": {"prompt_id": "pid-1", "workflow": payload.get("workflow"), "status": "queued"}}
        if name == "prompt.libraries":
            return {"result": {"libraries": [{"id": "lib1", "name": "抽取器提示词库", "enabled": True}]}}
        if name == "prompt.save":
            return {"result": {"ok": True, "id": "entry-1", "library_id": payload.get("library_id") or "lib1"}}
        raise AssertionError(name)


class MockHttp:
    def __init__(self, caps):
        self.caps = caps
        self.messages = {}
        self.images = {}
        self.qce_fail = False
        self.qce_error = None
        self.error_calls = 0
        self.onebot_error = None
        self.cap_rule = None
        self.delay = 0.0
        self.image_delay = 0.0
        self.auth_fail = False
        self.incomplete = False
        self.qce_calls = []
        self.onebot_calls = []
        self.image_requests = []
        self.file_folders = {}
        self.file_urls = {}
        self.file_url_error = False
        self._server = None
        self._thread = None

    def start(self):
        state = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _json(self, code, obj):
                raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                try:
                    self.wfile.write(raw)
                except OSError:
                    pass

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length) if length else b""
                if self.path == "/api/messages/fetch":
                    if self.headers.get("Authorization") != "Bearer " + TOKEN:
                        return self._json(401, {"error": "unauthorized"})
                    if state.auth_fail:
                        return self._json(401, {"error": "token expired"})
                    if state.delay:
                        time.sleep(state.delay)
                    if state.qce_fail:
                        state.error_calls += 1
                        if state.qce_error is not None:
                            code, payload = state.qce_error
                            return self._json(code, payload)
                        return self._json(500, {"error": "boom"})
                    body = json.loads(raw.decode("utf-8") or "{}")
                    peer = body.get("peer") or {}
                    code = str(peer.get("peerUid") or "")
                    flt = body.get("filter") or {}
                    a, b = int(flt.get("startTime") or 0), int(flt.get("endTime") or 0)
                    page, limit = int(body.get("page") or 1), int(body.get("limit") or 1000)
                    state.qce_calls.append({"code": code, "a": a, "b": b, "page": page})
                    msgs = [m for m in state.messages.get(code, []) if a <= int(m.get("msgTime") or 0) < b]
                    msgs.sort(key=lambda m: int(m.get("msgTime") or 0))
                    if state.cap_rule and state.cap_rule(a, b, len(msgs)):
                        return self._json(200, {"data": {"totalCount": len(msgs), "totalPages": 20,
                                                         "messages": msgs[:limit], "hasNext": False}})
                    if state.incomplete:
                        chunk = msgs[:1] if page == 1 else []
                        return self._json(200, {"data": {"totalCount": 2, "totalPages": 2,
                                                         "messages": chunk, "hasNext": page < 2}})
                    total = len(msgs)
                    pages = (total + limit - 1) // limit if total else 0
                    start = (page - 1) * limit
                    chunk = msgs[start:start + limit]
                    return self._json(200, {"data": {"totalCount": total, "totalPages": pages,
                                                     "messages": chunk, "hasNext": page < pages}})
                if self.path in ("/get_group_root_files", "/get_group_files_by_folder"):
                    state.onebot_calls.append(raw)
                    body = json.loads(raw.decode("utf-8") or "{}")
                    gid = str(body.get("group_id") or "")
                    folder = str(body.get("folder_id") or "")
                    node = state.file_folders.get((gid, folder), {"files": [], "folders": []})
                    return self._json(200, {"status": "ok", "data": node})
                if self.path == "/get_group_file_url":
                    state.onebot_calls.append(raw)
                    if state.file_url_error:
                        return self._json(200, {"status": "failed", "retcode": -103,
                                                "message": "real fileUUID not found!"})
                    body = json.loads(raw.decode("utf-8") or "{}")
                    fid = str(body.get("file_id") or "")
                    url = state.file_urls.get(fid)
                    if not url:
                        return self._json(200, {"status": "failed", "retcode": -103,
                                                "message": "real fileUUID not found!"})
                    return self._json(200, {"status": "ok", "data": {"url": url}})
                if self.path == "/get_group_msg_history":
                    state.onebot_calls.append(raw)
                    if state.onebot_error is not None:
                        return self._json(200, state.onebot_error)
                    return self._json(200, {"status": "ok", "data": {"messages": [
                        {"message": [{"type": "image", "data": {"url": "http://x/?rkey=RKEY123"}}]}]}})
                return self._json(404, {"error": "not found"})

            def do_GET(self):
                path = self.path.split("?", 1)[0]
                if path == "/redirect":
                    self.send_response(302)
                    self.send_header("Location", "/img/cat.png")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                data = state.images.get(path)
                if data is None:
                    self.send_response(404)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                rng = self.headers.get("Range")
                state.image_requests.append({"path": path, "range": rng})
                if not rng and state.image_delay:
                    time.sleep(state.image_delay)
                if rng and rng.startswith("bytes="):
                    spec = rng[6:]
                    s1, _, s2 = spec.partition("-")
                    start = int(s1 or 0)
                    end = int(s2) if s2 else len(data) - 1
                    end = min(end, len(data) - 1)
                    chunk = data[start:end + 1]
                    self.send_response(206)
                    self.send_header("Content-Range", f"bytes {start}-{end}/{len(data)}")
                    self.send_header("Content-Length", str(len(chunk)))
                    self.end_headers()
                else:
                    chunk = data
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(chunk)))
                    self.end_headers()
                try:
                    self.wfile.write(chunk)
                except OSError:
                    pass

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = True
        self.base = "http://127.0.0.1:%d" % self._server.server_port
        self._thread = threading.Thread(target=self._server.serve_forever, args=(0.02,), daemon=True)
        self._thread.start()
        return self

    def stop(self):
        if self._server:
            self._server.shutdown()
            self._server.server_close()
        if self._thread:
            self._thread.join(3)


class Isolated(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        state_dir = home / ".state"
        if state_dir.exists():
            shutil.rmtree(state_dir)
        self.caps = MockCaps()
        self.http = MockHttp(self.caps).start()
        self.addCleanup(self.http.stop)
        self.stack.enter_context(patch.object(plugins, "capability_providers", side_effect=self.caps.providers))
        self.stack.enter_context(patch.object(plugins, "call_capability", side_effect=self.caps.call))
        qce_mod = None
        with patch.object(__import__("socket"), "create_server", side_effect=AssertionError("listened on discovery")):
            loaded = plugins.discover(refresh=True)
        self.assertEqual(plugins.errors(), [])
        self.assertEqual({c.plugin_id for c in loaded}, {"qqcollect"})
        self.ctx = next(c for c in loaded if c.plugin_id == "qqcollect")
        self.qq = sys.modules["agentbridge_plugin_qqcollect"]
        self.qce = sys.modules["agentbridge_plugin_qqcollect.qqcollect_core.qce"]
        self.gf = sys.modules["agentbridge_plugin_qqcollect.qqcollect_core.groupfiles"]
        _ = qce_mod

        @contextmanager
        def _open_group(req, timeout):
            part = urllib.parse.urlsplit(req.full_url)
            local_url = self.http.base + part.path + (("?" + part.query) if part.query else "")
            local_req = urllib.request.Request(local_url, headers=dict(req.header_items()))
            with self.qce.open_direct(local_req, timeout) as resp:
                yield resp

        self.stack.enter_context(patch.object(self.gf, "_open_download", side_effect=_open_group))
        self.stack.enter_context(patch.object(self.qce, "QQ_BASE", self.http.base))
        self.api = {}
        for method, path, fn in plugins.all_routes():
            if path.startswith("/api/qqcollect/"):
                self.api[path[len("/api/qqcollect/"):]] = fn
                fn_map = getattr(self, "route_methods", None)
                if fn_map is None:
                    self.route_methods = {}
                self.route_methods[path[len("/api/qqcollect/"):]] = method
        self.root = home / ".state" / "qqcollect"
        self.token_file = home / "qq-token.json"
        self.token_file.write_text(json.dumps({"accessToken": TOKEN}), encoding="utf-8")
        self.no_threads = [t.name for t in threading.enumerate() if t.name.startswith("qqcollect-")]

    def invoke(self, name, body=None, query=None, *, role="admin", addr="127.0.0.1"):
        fn = self.api[name]
        with plugins.request_context(role, addr):
            return plugins.call_route(fn, query or {}, body if body is not None else {})

    def config(self, **overrides):
        cfg = {
            "qce_url": self.http.base, "onebot_url": self.http.base,
            "qce_token_file": str(self.token_file),
            "groups": [{"code": GROUP, "name": "测试群", "nsfw": False}],
            "auto_enabled": False, "auto_interval_minutes": 30,
            "collect_workflows": True, "collect_prompts": False,
            "prompt_keywords": ["提示词", "prompt"], "run_workflow": "",
        }
        cfg.update(overrides)
        return self.invoke("config", cfg)

    def wait_job(self, timeout=8.0):
        deadline = time.monotonic() + timeout
        last = {}
        while time.monotonic() < deadline:
            last = self.invoke("status")["job"]
            if last.get("state") in ("done", "error", "cancelled"):
                return last
            time.sleep(0.02)
        self.fail("job did not finish: " + repr(last))

    def wait_status_job(self, key, timeout=8.0):
        deadline = time.monotonic() + timeout
        last = {}
        while time.monotonic() < deadline:
            last = self.invoke("status")[key]
            if last.get("state") in ("done", "error", "cancelled"):
                return last
            time.sleep(0.02)
        self.fail(f"{key} did not finish: " + repr(last))

    def seed_image(self, png, md5=None, origin="/img/cat.png", **kw):
        md5 = md5 or hashlib.md5(png).hexdigest()
        self.http.images[origin] = png
        return md5

    def run_simple_collect(self, days=0.1, *, job_timeout=8.0, **cfg_overrides):
        self.config(**cfg_overrides)
        self.invoke("start", {"mode": "days", "days": days})
        return self.wait_job(timeout=job_timeout)


class HostContractTests(Isolated):
    def test_routes_panel_guards_and_no_threads_on_discovery(self):
        get_names = {"status", "items", "item", "media", "facets", "recipes", "stats", "libraries", "trash",
                     "prompts", "prompt", "extractor_libraries", "run/targets", "files", "files/groups"}
        post_names = {"config", "start", "cancel", "favorite", "bookmark", "delete", "restore", "ingest/preview",
                      "ingest", "ingest/batch", "prompts/import", "prompts/delete", "prompts/ingest",
                      "prompts/save_extractor", "run", "files/scan", "files/download", "files/cancel"}
        self.assertEqual({k for k, m in self.route_methods.items() if m == "GET"}, get_names)
        self.assertEqual({k for k, m in self.route_methods.items() if m == "POST"}, post_names)
        self.assertIn(("/plugin/qqcollect", Path(self.ctx.root) / "static"), plugins.all_statics())
        panels = [p for p in plugins.panels() if p["plugin_id"] == "qqcollect"]
        self.assertEqual(len(panels), 1)
        self.assertEqual(panels[0]["url"], "/plugin/qqcollect/")
        self.assertEqual(self.no_threads, [])
        self.assertEqual(self.http.qce_calls, [])
        for name, fn in self.api.items():
            self.assertTrue(getattr(fn, "local_browser_only", False), name)
            for role, addr in [("viewer", "127.0.0.1"), ("admin", "192.0.2.1"), (None, "127.0.0.1"), ("admin", None)]:
                with self.subTest(name=name, role=role, addr=addr):
                    with self.assertRaises(CliError) as caught:
                        self.invoke(name, {}, role=role, addr=addr)
                    self.assertEqual(caught.exception.code, "forbidden")
        self.assertEqual(self.invoke("status")["config"]["groups"], [])
        with self.assertRaises(CliError) as caught:
            self.invoke("status", query={"unknown": "1"})
        self.assertEqual(caught.exception.code, "bad_param")
        with self.assertRaises(CliError) as caught:
            self.invoke("cancel", {"unknown": 1})
        self.assertEqual(caught.exception.code, "bad_param")

    def test_config_validation_atomic_save_and_token_hidden(self):
        result = self.config()
        self.assertEqual(result["config"]["qce_url"], self.http.base)
        cfg_path = self.root / "config.json"
        self.assertTrue(cfg_path.is_file())
        saved = json.loads(cfg_path.read_text(encoding="utf-8"))
        self.assertEqual(saved["groups"][0]["code"], GROUP)
        self.assertNotIn(TOKEN, cfg_path.read_text(encoding="utf-8"))
        self.assertNotIn(TOKEN, json.dumps(result, ensure_ascii=False))
        other = self.root / "qq-token-2.json"
        other.write_text(json.dumps({"accessToken": "OTHER-SECRET"}), encoding="utf-8")
        result = self.config(qce_token_file=str(other), qce_url="http://localhost:40653/",
                             onebot_url="http://[::1]:3000", auto_interval_minutes=5,
                             collect_prompts=True, prompt_keywords=["提示词", "提示词", "prompt"],
                             run_workflow="demo")
        self.assertEqual(result["config"]["qce_url"], "http://localhost:40653")
        self.assertEqual(result["config"]["onebot_url"], "http://[::1]:3000")
        self.assertEqual(result["config"]["prompt_keywords"], ["提示词", "prompt"])
        self.assertEqual(result["config"]["run_workflow"], "demo")
        bad = [
            {"qce_url": "http://192.0.2.2:40653"}, {"qce_url": "http://" + "u:p@127.0.0.1:1"},
            {"qce_url": "http://127.0.0.1:40653/path"}, {"onebot_url": "file:///etc/passwd"},
            {"qce_token_file": ""}, {"auto_interval_minutes": 4}, {"auto_interval_minutes": True},
            {"groups": [{"code": "0123", "name": "x"}]}, {"groups": [{"code": GROUP}, {"code": GROUP}]},
            {"groups": [{"code": GROUP, "name": "x", "extra": 1}]}, {"auto_enabled": "yes"},
            {"collect_workflows": 1}, {"prompt_keywords": ["x" * 21]}, {"run_workflow": "../bad"},
        ]
        for patch_cfg in bad:
            with self.subTest(patch=patch_cfg):
                with self.assertRaises(CliError):
                    self.config(**patch_cfg)
        self.assertEqual(json.loads(cfg_path.read_text(encoding="utf-8"))["onebot_url"], "http://[::1]:3000")

    def test_start_requires_intake_and_group_and_token(self):
        self.config(groups=[])
        with self.assertRaises(CliError) as caught:
            self.invoke("start", {"mode": "incremental"})
        self.assertEqual(caught.exception.code, "bad_param")
        self.config()
        self.caps.enabled.discard("asset.inspect")
        with self.assertRaises(CliError) as caught:
            self.invoke("start", {"mode": "incremental"})
        self.assertEqual(caught.exception.code, "unavailable")
        self.caps.enabled.add("asset.inspect")
        self.token_file.write_text("{}", encoding="utf-8")
        with self.assertRaises(CliError) as caught:
            self.invoke("start", {"mode": "incremental"})
        self.assertEqual(caught.exception.code, "bad_param")
        self.token_file.write_text(json.dumps({"accessToken": TOKEN}), encoding="utf-8")
        with self.assertRaises(CliError) as caught:
            self.invoke("start", {"mode": "nope"})
        self.assertEqual(caught.exception.code, "bad_param")


class CollectTests(Isolated):
    def test_collect_download_metadata_workflow_media_dedupe(self):
        cat = png_bytes(api_graph("a cat"), ui_workflow())
        plain_text = png_bytes("{}", None)
        plain = png_bytes(None, None)
        md5_cat = self.seed_image(cat, origin="/img/cat.png")
        md5_text = self.seed_image(plain_text, origin="/img/plain-text.png")
        md5_plain = self.seed_image(plain, origin="/img/plain.png")
        self.caps.image_results[md5_text] = NO_META
        self.caps.image_results[md5_plain] = IMAGE_META
        now = int(time.time() * 1000)
        self.http.messages[GROUP] = [
            message("m1", now - 5000, [pic_element(md5_cat, len(cat), origin="/img/cat.png")]),
            message("m2", now - 4000, [pic_element(md5_cat, len(cat), origin="/img/cat.png")]),
            message("m3", now - 3000, [pic_element(hashlib.md5(b"x").hexdigest(), 100, subtype=1,
                                                     origin="/img/cat.png")]),
            message("m4", now - 2000, [pic_element(hashlib.md5(b"y").hexdigest(), 100, w=512, h=512,
                                                     origin="/img/cat.png")]),
            message("m5", now - 1500, [pic_element("not-an-md5", 100, origin="/img/cat.png")]),
            message("m6", now - 1000, [pic_element(md5_text, len(plain_text), origin="/img/plain-text.png")]),
            message("m7", now - 900, [pic_element(md5_plain, len(plain), origin="/img/plain.png")]),
            message("m8", now - 800, [pic_element(hashlib.md5(b"z").hexdigest(), 9 * 1024 * 1024,
                                                   origin="/img/cat.png")]),
        ]
        job = self.run_simple_collect()
        self.assertEqual(job["state"], "done", job)
        self.assertEqual(job["kept"], 1, job)
        self.assertEqual(job["no_metadata"], 1, job)
        self.assertEqual(job["prefix_skipped"], 1, job)
        self.assertEqual(job["too_large"], 1, job)
        self.assertEqual(job["workflows_added"], 2, job)
        self.assertEqual(job["failed"], 0, job)
        # 原图/缩略图/数据库
        box = self.root / "images" / GROUP / (md5_cat + ".png")
        self.assertEqual(box.read_bytes(), cat)
        self.assertTrue((self.root / "thumbs" / (md5_cat + ".jpg")).is_file())
        self.assertFalse((self.root / "images" / GROUP / (md5_text + ".png")).exists())
        # 列表、详情与筛选
        data = self.invoke("items", query={})
        self.assertEqual(data["total"], 1)
        item = data["items"][0]
        self.assertEqual(item["md5"], md5_cat)
        self.assertEqual(item["favorite"], False)
        self.assertEqual(item["loras"], ["styleA.safetensors"])
        detail = self.invoke("item", query={"md5": md5_cat})
        self.assertEqual(detail["positive"], "a cat, masterpiece")
        self.assertEqual(detail["negative"], "lowres, blurry")
        self.assertEqual(detail["model"], "test.safetensors")
        self.assertEqual(detail["meta"]["sampler"]["seed"], 42)
        self.assertEqual(len(detail["workflows"]), 2)
        for q in ({"q": "masterpiece"}, {"source": "comfyui"}, {"model": "test.safetensors"},
                  {"lora": "styleA.safetensors"}):
            with self.subTest(q=q):
                self.assertEqual(self.invoke("items", query=q)["total"], 1)
        self.assertEqual(self.invoke("items", query={"lora": "off.safetensors"})["total"], 0)
        facets = self.invoke("facets", query={})
        self.assertEqual(facets["total"], 1)
        self.assertEqual(facets["models"][0]["value"], "test.safetensors")
        recipes = self.invoke("recipes", query={})
        self.assertEqual(recipes[0]["count"], 1)
        self.assertEqual(recipes[0]["loras"], ["styleA.safetensors"])
        stats = self.invoke("stats", query={})
        self.assertEqual(stats["total"], 1)
        # 媒体
        status, headers, raw = self.invoke("media", query={"md5": md5_cat, "kind": "original"})
        self.assertEqual(status, 200)
        self.assertEqual(headers["Content-Type"], "image/png")
        self.assertEqual(raw, cat)
        status, headers, thumb = self.invoke("media", query={"md5": md5_cat, "kind": "thumb"})
        self.assertEqual(status, 200)
        self.assertEqual(headers["Content-Type"], "image/jpeg")
        self.assertTrue(thumb.startswith(b"\xff\xd8"))
        with self.assertRaises(CliError):
            self.invoke("media", query={"md5": "../x", "kind": "original"})
        with self.assertRaises(CliError) as caught:
            self.invoke("media", query={"md5": hashlib.md5(b"nope").hexdigest(), "kind": "original"})
        self.assertEqual(caught.exception.code, "not_found")
        # workflow 候选
        workflows = self.invoke("prompts", query={"kind": "workflow"})
        self.assertEqual(workflows["total"], 2)
        formats = sorted(x["format"] for x in workflows["items"])
        self.assertEqual(formats, ["api", "ui"])
        wf_detail = self.invoke("prompt", query={"id": str(workflows["items"][0]["id"])})
        self.assertIn("class_type", wf_detail["content"] + wf_detail["content"])
        # 同一窗口重跑：去重不重复入库
        job2 = self.run_simple_collect()
        self.assertEqual(job2["state"], "done")
        self.assertEqual(job2["kept"], 0)
        self.assertEqual(self.invoke("status")["counts"]["images"], 1)

    def test_text_prompts_workflows_limits_and_seen(self):
        workflow_text = api_graph("from text")
        huge = '{"nodes":[],"links":[],"pad":"' + ("a" * (8 * 1024 * 1024 + 100)) + '"}'
        long_text = "x" * 1_000_001
        now = int(time.time() * 1000)
        self.http.messages[GROUP] = [
            message("t1", now - 8000, [{"elementType": 1, "textElement": {"content": workflow_text}}]),
            message("t2", now - 7000, [{"elementType": 1, "textElement": {"content": huge}}]),
            message("t3", now - 6000, [{"elementType": 1, "textElement": {"content": "PROMPT a cat, best quality"}}]),
            message("t4", now - 5000, [{"elementType": 1, "textElement": {"content": "提示词：my custom style"}}]),
            message("t5", now - 4000, [{"elementType": 1, "textElement": {"content": long_text}}]),
            message("t6", now - 3000, [{"elementType": 1, "textElement": {"content": "hi"}}]),
            message("t7", now - 2000, [{"elementType": 1, "textElement": {"content": "hello everyone"}}]),
        ]
        job = self.run_simple_collect(collect_prompts=True)
        self.assertEqual(job["state"], "done", job)
        self.assertEqual(job["workflows_added"], 1, job)
        self.assertEqual(job["workflow_too_large"], 1, job)
        self.assertEqual(job["prompts_added"], 2, job)
        self.assertEqual(job["text_too_long"], 1, job)
        self.assertNotIn(workflow_text, self.caps.text_calls)
        self.assertNotIn(long_text, self.caps.text_calls)
        self.assertIn("PROMPT a cat, best quality", self.caps.text_calls)
        self.assertIn("my custom style", self.caps.text_calls)
        self.assertNotIn("hi", self.caps.text_calls)
        prompts = self.invoke("prompts", query={"kind": "prompt"})
        self.assertEqual(prompts["total"], 2)
        detail = self.invoke("prompt", query={"id": str(prompts["items"][0]["id"])})
        self.assertIn("positive", detail["meta"])
        self.assertIn("content", detail)
        workflows = self.invoke("prompts", query={"kind": "workflow"})
        self.assertEqual(workflows["total"], 1)
        self.assertEqual(self.invoke("prompt", query={"id": str(workflows["items"][0]["id"])})["content"],
                         workflow_text)
        # 重跑同一窗口：seen_msgs 去重
        job2 = self.run_simple_collect(collect_prompts=True)
        self.assertEqual(job2["state"], "done")
        self.assertEqual(job2["prompts_added"], 0)
        self.assertEqual(job2["workflows_added"], 0)
        self.assertEqual(job2["workflow_too_large"], 0)
        # 手动导入、去重、删除
        imported = self.invoke("prompts/import", {"kind": "prompt", "text": "manual PROMPT cat"})
        self.assertFalse(imported["duplicate"])
        again = self.invoke("prompts/import", {"kind": "prompt", "text": "manual PROMPT cat"})
        self.assertTrue(again["duplicate"])
        wf_import = self.invoke("prompts/import", {"kind": "workflow", "text": ui_workflow()})
        self.assertEqual(wf_import["kind"], "workflow")
        with self.assertRaises(CliError):
            self.invoke("prompts/import", {"kind": "workflow", "text": "not json"})
        with self.assertRaises(CliError):
            self.invoke("prompts/import", {"kind": "prompt", "text": "short"})
        with self.assertRaises(CliError):
            self.invoke("prompts/import", {"kind": "prompt", "text": "x" * 1_000_001})
        deleted = self.invoke("prompts/delete", {"id": imported["id"]})
        self.assertTrue(deleted["deleted"])
        with self.assertRaises(CliError):
            self.invoke("prompt", query={"id": str(imported["id"])})

    def test_prompt_capture_off_skips_classification(self):
        now = int(time.time() * 1000)
        self.http.messages[GROUP] = [message("p1", now - 1000, [
            {"elementType": 1, "textElement": {"content": "PROMPT a cat, best quality"}}])]
        job = self.run_simple_collect(collect_prompts=False)
        self.assertEqual(job["state"], "done")
        self.assertEqual(job["prompts_added"], 0)
        self.assertEqual(self.caps.text_calls, [])

    def test_incremental_retries_download_outside_overlap(self):
        now = int(time.time() * 1000)
        data = png_bytes(api_graph())
        md5 = self.seed_image(data)
        self.http.messages[GROUP] = [message('old', now - 600_000, [pic_element(md5, len(data))])]
        with patch.object(self.qce, 'download_image', side_effect=TimeoutError()):
            self.assertEqual(self.run_simple_collect()['failed'], 1)
        self.invoke('start', {'mode': 'incremental'})
        self.assertEqual(self.wait_job()['kept'], 1)
        second = png_bytes(api_graph('other'))
        other = self.seed_image(second, origin='/img/other.png')
        self.http.messages[GROUP].append(message('missed', now - 600_000, [
            pic_element(other, len(second), origin='/img/other.png')]))
        self.http.qce_fail = True
        self.run_simple_collect()
        self.http.qce_fail = False
        with patch.object(self.qce, 'download_image', return_value=data):
            self.invoke('start', {'mode': 'incremental'})
            self.assertEqual(self.wait_job()['failed'], 1)
        self.invoke('start', {'mode': 'incremental'})
        self.assertEqual(self.wait_job()['kept'], 1)
        self.assertEqual(self.invoke('status')['counts']['images'], 2)
        self.assertFalse(self.invoke('status')['groups'][0]['last_error'])

    def test_rejected_origin_does_not_pin_cursor(self):
        now = int(time.time() * 1000)
        self.http.messages[GROUP] = [message('bad', now - 600_000, [pic_element('a' * 32, origin='//invalid')])]
        self.assertEqual(self.run_simple_collect()['failed'], 1)
        self.assertGreaterEqual(self.invoke('status')['groups'][0]['last_ms'], now)
        self.invoke('start', {'mode': 'incremental'})
        self.assertEqual(self.wait_job()['failed'], 0)

    def test_incremental_retries_inspection_publication_and_insert(self):
        import sqlite3
        core = 'agentbridge_plugin_qqcollect.qqcollect_core.'
        integration = sys.modules[core + 'integration']
        from agentbridge import sqlite_util
        transaction = sqlite_util.immediate_tx
        data = png_bytes(api_graph())
        md5 = self.seed_image(data)
        when = int(time.time() * 1000) - 600_000
        self.http.messages[GROUP] = [message('old', when, [pic_element(md5, len(data))])]
        folder = self.root / 'images' / GROUP
        with patch.object(os, 'fsync', side_effect=OSError('disk full')):
            self.assertEqual(self.run_simple_collect()['failed'], 1)
        self.assertEqual(self.invoke('status')['groups'][0]['last_ms'], when)
        with patch.object(integration, 'inspect_image', side_effect=CliError('plugin_error', 'temporary')):
            self.invoke('start', {'mode': 'incremental'})
            self.assertEqual(self.wait_job()['failed'], 1)
        self.assertEqual(self.invoke('status')['groups'][0]['last_ms'], when)
        folder.mkdir(parents=True, exist_ok=True)
        conflict = folder / (md5 + '.png')
        conflict.write_bytes(b'other')

        @contextmanager
        def interrupt_commit(db):
            with transaction(db):
                yield db
                if db.execute('SELECT 1 FROM images').fetchone():
                    raise sqlite3.OperationalError('busy')

        # 先恢复到最新游标，再独立测试手动回扫中的提交中断。
        histories = self.http.messages.pop(GROUP)
        self.run_simple_collect()
        self.http.messages[GROUP] = histories
        with patch.object(sqlite_util, 'immediate_tx', interrupt_commit):
            self.assertEqual(self.run_simple_collect()['state'], 'error')
        self.assertEqual(self.invoke('items', query={})['total'], 0)
        self.assertEqual((folder / (md5 + ' (2).png')).read_bytes(), data)
        self.invoke('start', {'mode': 'incremental'})
        self.assertEqual(self.wait_job()['kept'], 1)
        self.assertEqual(self.invoke('items', query={})['total'], 1)
        self.assertEqual(conflict.read_bytes(), b'other')
        self.assertCountEqual([p.read_bytes() for p in folder.iterdir()], [b'other', data])

    def test_keyword_change_rechecks_seen_message_once(self):
        self.http.messages[GROUP] = [message('old', int(time.time()*1000)-600_000, [
            {'elementType': 1, 'textElement': {'content': '画词：paper boat'}}])]
        self.assertEqual(self.run_simple_collect(collect_prompts=True)['prompts_added'], 0)
        for count in (1, 0):
            job = self.run_simple_collect(collect_prompts=True, prompt_keywords=['画词'])
            self.assertEqual(job['prompts_added'], count)
        self.assertEqual(self.caps.text_calls.count('paper boat'), 1)

    def test_fetch_failure_keeps_cursor_and_window_split(self):
        png = png_bytes(api_graph(), ui_workflow())
        md5 = self.seed_image(png, origin="/img/cat.png")
        now = int(time.time() * 1000)
        self.http.messages[GROUP] = [message("w1", now - 5000, [pic_element(md5, len(png), origin="/img/cat.png")])]
        job = self.run_simple_collect()
        self.assertEqual(job["kept"], 1)
        before = self.invoke("status")["groups"][0]
        self.assertTrue(before["last_ms"])
        self.http.qce_fail = True
        self.invoke("start", {"mode": "incremental"})
        job2 = self.wait_job()
        self.assertEqual(job2["state"], "done")
        after = self.invoke("status")["groups"][0]
        self.assertEqual(after["last_ms"], before["last_ms"])
        self.assertIn("窗口拉取失败", after["last_error"])
        self.assertEqual(self.invoke("status")["counts"]["images"], 1)
        # 窗口切分
        self.http.qce_fail = False
        self.http.cap_rule = lambda a, b, n: (b - a) > 3_000_000 and n > 0
        self.http.qce_calls.clear()
        self.http.messages[GROUP].append(
            message("w2", now - 1000, [pic_element(hashlib.md5(png + b"2").hexdigest(), len(png), origin="/img/cat.png")]))
        png2 = png + b"2"
        self.seed_image(png2, origin="/img/cat.png")
        # cursor 之前因失败停在 before['last_ms']，窗口约 2 分钟；用 days 确保覆盖
        job3 = self.run_simple_collect(days=0.1)
        self.assertEqual(job3["state"], "done")
        self.assertEqual(job3["kept"], 1, job3)
        self.assertGreaterEqual(len(self.http.qce_calls), 2)

    def test_cancel_and_retire(self):
        self.http.delay = 0.15
        now = int(time.time() * 1000)
        self.http.messages[GROUP] = [message("c1", now - 1000, [])]
        self.config()
        self.invoke("start", {"mode": "days", "days": 0.1})
        self.invoke("cancel")
        job = self.wait_job()
        self.assertEqual(job["state"], "cancelled", job)
        # 自动调度线程：开启后存在，关闭后停止，刷新插件不残留
        self.config(auto_enabled=True, auto_interval_minutes=5)
        time.sleep(0.05)
        self.assertTrue(any(t.name == "qqcollect-scheduler" and t.is_alive() for t in threading.enumerate()))
        self.config(auto_enabled=False)
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline and any(
                t.name == "qqcollect-scheduler" and t.is_alive() for t in threading.enumerate()):
            time.sleep(0.02)
        self.assertFalse(any(t.name == "qqcollect-scheduler" and t.is_alive() for t in threading.enumerate()))


class ActionTests(Isolated):
    def seed_collected(self):
        png = png_bytes(api_graph(), ui_workflow())
        md5 = self.seed_image(png, origin="/img/cat.png")
        now = int(time.time() * 1000)
        self.http.messages[GROUP] = [message("a1", now - 1000, [pic_element(md5, len(png), origin="/img/cat.png")])]
        job = self.run_simple_collect()
        self.assertEqual(job["kept"], 1, job)
        return md5, png

    def test_recipe_families_are_read_only_scoped_and_exact(self):
        self.config(blacklist=['99999'])
        core = 'agentbridge_plugin_qqcollect.qqcollect_core.'
        store = sys.modules[core + 'store'].Store(self.root)
        pixels = sys.modules[core + 'thumbs'].pixel_key
        one = pixels(png_bytes('a'))
        self.assertTrue(one)
        self.assertEqual(one, pixels(png_bytes('b')))
        two = pixels(png_bytes('a', color=(11, 20, 30)))
        self.assertNotEqual(one, two)
        def add(i, names='AB', weight=.3, key=one, sender='12345', group=GROUP):
            meta = dict(model='base', positive=str(i), pixel_key=key, groups=[dict(loras=[
                dict(name=n, model_weight=.5, clip_weight=weight, active=True) for n in names])])
            store.insert_image('%032x' % i, dict(group_code=group, file='x.png', ext='png',
                                                 time=i, sender_qq=sender), meta)
        add(1); add(2); add(3, weight=.4, key=two); add(4, 'BA'); add(5, 'ABA')
        add(6, sender='99999'); add(7, group='11111'); add(8); add(9, ''); add(10, '')
        with store.change_trash('%032x' % 8, 'trash', restore=False):
            pass
        rows = self.invoke('recipes', query={'group': GROUP})
        self.assertEqual(len(rows), 5)
        r = rows[0]
        self.assertEqual((r['count'], r['works'], r['variants']), (3, 2, 2))
        self.assertEqual([v['md5'] for v in r['covers']], ['%032x' % i for i in (3, 2)])
        self.assertEqual(self.invoke('recipes', query={'group': GROUP, 'limit': '1', 'offset': '1'}), rows[1:2])
        items = self.invoke('items', query={'recipe': r['recipe_key'], 'group': GROUP})
        self.assertEqual([v['md5'] for v in items['items']], ['%032x' % i for i in (3, 2, 1)])
        with self.assertRaises(CliError):
            self.invoke('items', query={'recipe': 'bad'})
        self.assertFalse(any(c['name'] in ('asset.contribute', 'run.submit') for c in self.caps.calls))

    def test_recipe_upgrade_uses_stored_metadata_without_originals(self):
        import sqlite3
        mod = sys.modules['agentbridge_plugin_qqcollect.qqcollect_core.store']
        with tempfile.TemporaryDirectory() as folder:
            store = mod.Store(Path(folder))
            db = sqlite3.connect(store.db_path)
            try:
                db.row_factory = sqlite3.Row
                db.execute('CREATE TABLE images(md5 TEXT PRIMARY KEY, group_code TEXT, deleted_at INTEGER, '
                           'msg_time INTEGER, model TEXT, source TEXT, lora_text TEXT, meta_json TEXT)')
                for i in (1, 2):
                    meta = dict(model='test', groups=[dict(loras=[dict(name='A', model_weight=i)])])
                    db.execute('INSERT INTO images VALUES(?,?,NULL,?,?,?,?,?)',
                               ('%032x' % i, GROUP, i, 'test', 'comfyui', mod._norm_lora_text(['A']), json.dumps(meta)))
                mod.Store._schema(db)
                mod.Store._schema(db)
                db.commit()
            finally:
                db.close()
            rows = store.recipes()
            self.assertEqual(len(rows), 1)
            self.assertEqual((rows[0]['works'], rows[0]['variants']), (2, 2))

    def test_favorite_mirror_bookmark_and_filters(self):
        md5, _ = self.seed_collected()
        res = self.invoke("favorite", {"md5": md5, "enabled": True})
        self.assertTrue(res["favorite"])
        self.assertTrue(res["mirrored"])
        mirror = [c for c in self.caps.calls if c["name"] == "annotations.update"][-1]["payload"]
        self.assertEqual(mirror["type"], "qqcollect")
        self.assertEqual(mirror["id"], json.dumps([GROUP, md5], ensure_ascii=False, separators=(",", ":")))
        self.assertTrue(mirror["favorite"])
        self.assertEqual(self.invoke("items", query={"favorite": "1"})["total"], 1)
        self.assertEqual(self.invoke("items", query={"favorite": "0"})["total"], 1)
        res = self.invoke("bookmark", {"md5": md5, "enabled": True})
        self.assertTrue(res["bookmarked"])
        self.assertEqual(self.invoke("items", query={"bookmarked": "1"})["total"], 1)
        # annotations 失败/缺失时本地照常，mirrored=false
        self.caps.annotations_fail = True
        res = self.invoke("favorite", {"md5": md5, "enabled": False})
        self.assertFalse(res["favorite"])
        self.assertFalse(res["mirrored"])
        self.assertEqual(self.invoke("items", query={"favorite": "1"})["total"], 0)
        self.caps.enabled.discard("annotations.update")
        res = self.invoke("favorite", {"md5": md5, "enabled": True})
        self.assertTrue(res["favorite"])
        self.assertFalse(res["mirrored"])
        with self.assertRaises(CliError):
            self.invoke("favorite", {"md5": md5, "enabled": "yes"})
        with self.assertRaises(CliError) as caught:
            self.invoke("favorite", {"md5": hashlib.md5(b"no").hexdigest(), "enabled": True})
        self.assertEqual(caught.exception.code, "not_found")

    def test_delete_trash_restore_and_recheck(self):
        md5, png = self.seed_collected()
        image = self.root / "images" / GROUP / (md5 + ".png")
        self.invoke("delete", {"md5": md5})
        self.assertEqual(self.invoke("items", query={})["total"], 0)
        trash_file = self.root / "trash" / GROUP / image.name
        with patch.object(os, "rename", side_effect=PermissionError("busy")):
            with self.assertRaises(CliError):
                self.invoke("restore", {"md5": md5})
        self.assertFalse(image.exists())
        self.assertEqual(trash_file.read_bytes(), png)
        trash = self.invoke("trash", query={})["items"]
        self.assertEqual(len(trash), 1)
        self.assertEqual(trash[0]["md5"], md5)
        with self.assertRaises(CliError) as caught:
            self.invoke("item", query={"md5": md5})
        self.assertEqual(caught.exception.code, "not_found")
        self.invoke("restore", {"md5": md5})
        self.assertEqual(self.invoke("items", query={})["total"], 1)
        self.assertEqual(image.read_bytes(), png)
        self.assertFalse(trash_file.exists())
        with self.assertRaises(CliError) as caught:
            self.invoke("restore", {"md5": md5})
        self.assertEqual(caught.exception.code, "not_found")
        # 删除失败回滚：文件缺失不写库
        image.unlink()
        with self.assertRaises(CliError):
            self.invoke("delete", {"md5": md5})
        self.assertEqual(self.invoke("items", query={})["total"], 1)
        # 恢复文件后重查：mock 判定无元数据 -> 移入待删
        image.write_bytes(png)
        self.caps.image_results[md5] = NO_META
        self.invoke("start", {"mode": "recheck"})
        job = self.wait_job()
        self.assertEqual(job["state"], "done", job)
        self.assertEqual(job["recheck_dropped"], 1)
        self.assertEqual(self.invoke("status")["counts"]["images"], 0)
        self.assertEqual(self.invoke("status")["counts"]["trash"], 1)
        # 恢复后重采同 md5：软删记录存在时跳过，不覆盖待删
        self.invoke("restore", {"md5": md5})
        self.assertEqual(self.invoke("status")["counts"]["images"], 1)

    def test_style_check_is_scoped_read_only_and_ignores_preview(self):
        md5, _ = self.seed_collected()
        preview = self.invoke("ingest/preview", {"md5": md5})
        request = {"md5": md5, "targets": ["stylelib"]}
        self.assertIsNone(self.invoke("ingest/preview", request)["style_match"])
        self.caps.enabled.update(("asset.list", "asset.source"))
        from copy import deepcopy
        self.caps.stored_style = dict(deepcopy(preview), slug="other", sampler={"seed": 999})
        self.assertEqual(self.invoke("ingest/preview", request), {"style_match": True})
        lookups = [c["payload"] for c in self.caps.calls if c["name"] == "asset.list"]
        self.assertEqual(lookups[-1], {"collection": "stylelib", "q": preview["positive"], "limit": 24})
        self.assertEqual(self.caps.calls[-1]["payload"], {"scope": "current", "id": 123})
        for change in ({"positive": "another style"}, {"negative": "different"}, {"model": "other"},
                       {"targets": ["promptlib"]}):
            self.assertFalse(self.invoke("ingest/preview", dict(request, **change))["style_match"])
        self.caps.stored_style["groups"][0]["loras"][0]["clip_weight"] = 0.12345
        self.assertFalse(self.invoke("ingest/preview", request)["style_match"])
        self.assertFalse(any(c["name"] == "asset.contribute" for c in self.caps.calls))
        self.caps.stored_style = preview
        self.assertEqual(self.invoke("ingest", request)["id"], 7)

    def test_ingest_image_prompt_and_extractor(self):
        md5, _ = self.seed_collected()
        preview = self.invoke("ingest/preview", {"md5": md5})
        self.assertEqual(preview["positive"], "a cat, masterpiece")
        self.assertEqual(preview["groups"][0]["loras"][0]["name"], "styleA.safetensors")
        custom_groups = [{"loras": [{"name": "edited.safetensors", "model_weight": 0.5, "clip_weight": 0.5,
                                     "active": True}]}]
        saved = self.invoke("ingest", {
            "md5": md5, "targets": ["promptlib"], "positive": "edited cat", "negative": "bad",
            "model": "edit.safetensors", "slug": "my-style", "tags": ["群友"],
            "groups": custom_groups, "sampler": {"steps": 18, "seed_text": "42"},
            "size": [1024, 1024], "keep_original": True,
        })
        self.assertEqual(saved["id"], 7)
        self.assertTrue(saved["has_original"])
        self.assertTrue(saved["preview_ready"])
        call = [c for c in self.caps.calls if c["name"] == "asset.contribute"][-1]["payload"]
        self.assertEqual(call["positive"], "edited cat")
        self.assertEqual(call["groups"], custom_groups)
        self.assertEqual(call["sampler"], {"steps": 18, "seed_text": "42"})
        self.assertEqual(call["size"], [1024, 1024])
        self.assertTrue(call["keep_original"])
        self.assertEqual(base64.b64decode(call["image_b64"]), self.http.images["/img/cat.png"])
        self.assertEqual(self.invoke("item", query={"md5": md5})["ingested_asset_id"], 7)
        with self.assertRaises(CliError):
            self.invoke("ingest", {"md5": md5, "targets": [], "positive": "x"})
        text = "画" * 999_999 + "🌟"
        imported = self.invoke("prompts/import", {"kind": "prompt", "text": text})
        cid = imported["id"]
        saved_text = self.invoke("prompts/ingest", {
            "id": cid, "targets": ["promptlib"], "positive": text, "negative": "",
            "model": "", "slug": "", "tags": [], "groups": [], "sampler": {}, "size": [],
        })
        self.assertEqual(saved_text["id"], 8)
        call = [c for c in self.caps.calls if c["name"] == "asset.contribute"][-1]["payload"]
        self.assertNotIn("image_b64", call)
        self.assertFalse(call["keep_original"])
        self.assertEqual(call["positive"], text)
        self.assertEqual(self.invoke("prompt", query={"id": str(cid)})["ingested_asset_id"], 8)
        # extractor
        libs = self.invoke("extractor_libraries")
        self.assertEqual(libs["libraries"][0]["id"], "lib1")
        saved_ext = self.invoke("prompts/save_extractor", {"id": cid, "library_id": "lib1"})
        self.assertEqual(saved_ext["id"], "entry-1")
        ps = [c for c in self.caps.calls if c["name"] == "prompt.save"][-1]["payload"]
        self.assertEqual(ps, {"text": text, "library_id": "lib1"})

    def test_blacklist_starred_collection_and_display(self):
        with self.assertRaises(CliError):
            self.config(blacklist=["0123"])
        with self.assertRaises(CliError):
            self.config(blacklist=["12345"], starred=["12345"])
        with self.assertRaises(CliError):
            self.config(blacklist=["abc"])
        with self.assertRaises(CliError):
            self.config(starred=["12345"] * 65)
        result = self.config(blacklist=["10001"], starred=["10002"])
        self.assertEqual(result["config"]["blacklist"], ["10001"])
        self.assertEqual(result["config"]["starred"], ["10002"])
        png_a = png_bytes(api_graph("blk cat"), ui_workflow(), color=(11, 22, 33))
        png_b = png_bytes(api_graph("star dog"), ui_workflow(), color=(44, 55, 66))
        png_c = png_bytes(api_graph("plain fox"), ui_workflow(), color=(77, 88, 99))
        md5_a = self.seed_image(png_a, origin="/img/a.png")
        md5_b = self.seed_image(png_b, origin="/img/b.png")
        md5_c = self.seed_image(png_c, origin="/img/c.png")
        now = int(time.time() * 1000)
        self.http.messages[GROUP] = [
            message("s1", now - 3000, [pic_element(md5_a, len(png_a), origin="/img/a.png")], sender="Bad", sender_qq="10001"),
            message("s2", now - 2000, [pic_element(md5_b, len(png_b), origin="/img/b.png")], sender="Star", sender_qq="10002"),
            message("s3", now - 1000, [pic_element(md5_c, len(png_c), origin="/img/c.png")], sender="Other", sender_qq="10003"),
            message("s4", now - 500, [{"elementType": 1, "textElement": {"content": "PROMPT a cat, masterpiece"}}],
                    sender="Other", sender_qq="10003"),
        ]
        job = self.run_simple_collect(collect_prompts=True)
        self.assertEqual(job["state"], "done", job)
        self.assertEqual(job["kept"], 2, job)
        self.assertEqual(job["blacklisted"], 1, job)
        self.assertEqual(job["prompts_added"], 1, job)
        self.assertEqual(self.invoke("items", query={})["total"], 2)
        starred = self.invoke("items", query={"special": "1"})
        self.assertEqual(starred["total"], 1)
        self.assertEqual(starred["items"][0]["md5"], md5_b)
        self.assertTrue(starred["items"][0]["starred"])
        self.assertEqual(starred["items"][0]["sender_qq"], "10002")
        other = self.invoke("items", query={"q": "10003"})["items"][0]
        self.assertEqual(other["sender_qq"], "10003")
        self.assertFalse(other["starred"])
        detail = self.invoke("item", query={"md5": md5_b})
        self.assertEqual(detail["sender_qq"], "10002")
        self.assertTrue(detail["starred"])
        prompts = self.invoke("prompts", query={"kind": "prompt"})
        self.assertEqual(prompts["total"], 1)
        cid = prompts["items"][0]["id"]
        # 已有数据也会按新黑名单隐藏（不需要重采），直接接口与标注深链同样不可访问
        self.config(blacklist=["10003"], starred=["10002"])
        self.assertEqual(self.invoke("items", query={})["total"], 1)
        self.assertEqual(self.invoke("items", query={"q": "10003"})["total"], 0)
        self.assertEqual(self.invoke("facets", query={})["total"], 1)
        self.assertEqual(self.invoke("stats", query={})["total"], 1)
        self.assertEqual(self.invoke("recipes", query={})[0]["count"], 1)
        self.assertEqual(self.invoke("items", query={"special": "1"})["total"], 1)
        self.assertEqual(self.invoke("status")["counts"]["images"], 1)
        self.assertEqual(self.invoke("prompts", query={"kind": "prompt"})["total"], 0)
        with self.assertRaises(CliError) as caught:
            self.invoke("prompt", query={"id": str(cid)})
        self.assertEqual(caught.exception.code, "not_found")
        with self.assertRaises(CliError) as caught:
            self.invoke("prompts/delete", {"id": cid})
        self.assertEqual(caught.exception.code, "not_found")
        with self.assertRaises(CliError) as caught:
            self.invoke("prompts/ingest", {"id": cid, "targets": ["promptlib"]})
        self.assertEqual(caught.exception.code, "not_found")
        for name, body, query in (
                ("item", None, {"md5": md5_c}), ("media", None, {"md5": md5_c, "kind": "thumb"}),
                ("ingest/preview", {"md5": md5_c}, None),
                ("ingest", {"md5": md5_c, "targets": ["promptlib"]}, None),
                ("favorite", {"md5": md5_c, "enabled": True}, None),
                ("bookmark", {"md5": md5_c, "enabled": True}, None),
                ("delete", {"md5": md5_c}, None),
                ("run", {"md5": md5_c, "workflow": "demo", "positive": "x"}, None)):
            with self.subTest(api=name):
                with self.assertRaises(CliError) as caught:
                    self.invoke(name, body, query)
                self.assertEqual(caught.exception.code, "not_found")
        batch = self.invoke("ingest/batch", {"md5s": [md5_c], "targets": ["promptlib"]})
        self.assertEqual((batch["succeeded"], batch["failed"]), (0, 1))
        with self.assertRaises(CliError):
            self.invoke("items", query={"special": "yes"})

    def test_same_md5_from_blacklisted_and_normal_sender_keeps_normal(self):
        png = png_bytes(api_graph("dup cat"), ui_workflow(), color=(3, 4, 5))
        md5 = self.seed_image(png, origin="/img/dup.png")
        now = int(time.time() * 1000)
        self.http.messages[GROUP] = [
            message("d1", now - 2000, [pic_element(md5, len(png), origin="/img/dup.png")], sender="Bad", sender_qq="10001"),
            message("d2", now - 1000, [pic_element(md5, len(png), origin="/img/dup.png")], sender="Good", sender_qq="10002"),
        ]
        job = self.run_simple_collect(blacklist=["10001"], starred=["10002"])
        self.assertEqual(job["state"], "done", job)
        self.assertEqual(job["kept"], 1, job)
        item = self.invoke("items", query={})["items"][0]
        self.assertEqual(item["sender_qq"], "10002")
        self.assertTrue(item["starred"])

    def test_bridge_share_is_a_download_hint_not_a_recipe(self):
        block = struct.pack('>I', 4) + b'brSgBS02' + struct.pack('>I', zlib.crc32(b'brSgBS02'))
        prefix = b'\x89PNG\r\n\x1a\n' + block
        self.assertTrue(self.qce.prefix_has_meta(prefix))

    def test_late_png_metadata_after_large_idat_is_downloaded(self):
        import random

        def chunk(kind, body):
            return struct.pack('>I', len(body)) + kind + body + struct.pack('>I', zlib.crc32(kind + body))

        width, height = 512, 512
        rng = random.Random(1234)
        raw = bytearray()
        for _ in range(height):
            raw.append(0)
            raw.extend(rng.randbytes(width))
        idat = zlib.compress(bytes(raw), 1)
        self.assertGreater(len(idat), 131072)
        text = chunk(b'tEXt', b'Comment\0{"prompt":"' + b'a' * 400_000 + b'","steps":28,"scale":4,"seed":1,"uc":"low"}')
        png = (b'\x89PNG\r\n\x1a\n'
               + chunk(b'IHDR', struct.pack('>IIBBBBB', width, height, 8, 0, 0, 0, 0))
               + chunk(b'IDAT', idat) + text + chunk(b'IEND', b''))
        self.assertTrue(self.qce.prefix_has_meta(png[:131072], probe=lambda start: png[start:start+131072]))
        plain = png.replace(text, b'')
        self.assertFalse(self.qce.prefix_has_meta(plain[:131072], probe=lambda start: plain[start:]))
        self.assertNotIn(b'Comment', png[-131072:])
        md5 = self.seed_image(png, origin="/img/late.png")
        now = int(time.time() * 1000)
        self.http.messages[GROUP] = [
            message("l1", now - 1000, [pic_element(md5, len(png), origin="/img/late.png")], sender_qq="10002")]
        job = self.run_simple_collect()
        self.assertEqual(job["state"], "done", job)
        self.assertEqual(job["kept"], 1, job)
        self.assertEqual(self.invoke("item", query={"md5": md5})["md5"], md5)

    def test_prefix_stealth_png_detection(self):
        def chunk(kind, body):
            return struct.pack('>I', len(body)) + kind + body + struct.pack('>I', zlib.crc32(kind + body))

        width = 128
        bits = []
        for byte in b'stealth_pngcomp':
            for shift in range(7, -1, -1):
                bits.append((byte >> shift) & 1)
        row = bytearray([0])
        for x in range(width):
            bit = bits[x] if x < len(bits) else 0
            row.extend((0, 0, 0, 254 + bit))
        stealth = (b'\x89PNG\r\n\x1a\n'
                   + chunk(b'IHDR', struct.pack('>IIBBBBB', width, 1, 8, 6, 0, 0, 0))
                   + chunk(b'IDAT', zlib.compress(bytes(row))) + chunk(b'IEND', b''))
        self.assertTrue(self.qce.prefix_has_meta(stealth))
        plain_row = bytearray([0]) + bytearray((0, 0, 0, 255)) * width
        plain = (b'\x89PNG\r\n\x1a\n'
                 + chunk(b'IHDR', struct.pack('>IIBBBBB', width, 1, 8, 6, 0, 0, 0))
                 + chunk(b'IDAT', zlib.compress(bytes(plain_row))) + chunk(b'IEND', b''))
        self.assertFalse(self.qce.prefix_has_meta(plain))

    def test_novelai_image_collected_and_ingested(self):
        nai_meta = dict(IMAGE_META, positive="1girl, v4 prompt", negative="lowres",
                        model="NovelAI Diffusion V5", size=[832, 1216],
                        source="novelai", reason="NovelAI V5 绘图元数据",
                        sampler={"steps": 28, "cfg": 4.0, "sampler": "k_euler_ancestral",
                                 "scheduler": "karras", "seed": 42})
        png = png_bytes("nai", None, color=(9, 8, 7))
        md5 = self.seed_image(png, origin="/img/nai.png")
        self.caps.image_results[md5] = nai_meta
        now = int(time.time() * 1000)
        self.http.messages[GROUP] = [
            message("n1", now - 1000, [pic_element(md5, len(png), origin="/img/nai.png")], sender_qq="10002")]
        self.config(starred=["10002"])
        job = self.run_simple_collect()
        self.assertEqual(job["kept"], 1, job)
        listing = self.invoke("items", query={"source": "novelai"})
        self.assertEqual(listing["total"], 1)
        self.assertEqual(listing["items"][0]["model"], "NovelAI Diffusion V5")
        detail = self.invoke("item", query={"md5": md5})
        self.assertEqual((detail["positive"], detail["negative"]), ("1girl, v4 prompt", "lowres"))
        self.assertEqual(detail["meta"]["sampler"]["seed"], 42)
        saved = self.invoke("ingest", {"md5": md5, "targets": ["promptlib"], "keep_original": True})
        self.assertEqual(saved["id"], 7)
        call = [c for c in self.caps.calls if c["name"] == "asset.contribute"][-1]["payload"]
        self.assertEqual((call["positive"], call["negative"], call["model"]),
                         ("1girl, v4 prompt", "lowres", "NovelAI Diffusion V5"))
        self.assertEqual(call["sampler"], {"steps": 28, "cfg": 4.0, "sampler": "k_euler_ancestral",
                                           "scheduler": "karras", "seed": 42})
        self.assertEqual(call["size"], [832, 1216])

    def test_group_files_scan_list_download_and_filters(self):
        self.config(blacklist=["90001"], starred=["90002"])
        self.http.file_folders[(GROUP, "")] = {
            "files": [
                {"file_id": "f1", "file_name": "guide.pdf", "file_size": 5, "busid": 102,
                 "uploader": "90001", "uploader_name": "bad", "upload_time": 1700000000},
                {"file_id": "f2", "file_name": "pack.zip", "file_size": 12, "busid": 102,
                 "uploader": "90002", "uploader_name": "star", "modify_time": 1700000100},
            ],
            "folders": [{"folder_id": "d1", "folder_name": "sub"}],
        }
        self.http.file_folders[(GROUP, "d1")] = {
            "files": [{"file_id": "f3", "file_name": "note.txt", "file_size": 4, "busid": 102,
                       "uploader": "90003", "uploader_name": "other"}],
            "folders": [],
        }
        self.http.images["/files/pack.zip"] = b"0123456789ab"
        self.http.file_urls["f2"] = "https://example.invalid/files/pack.zip"
        self.invoke("files/scan", {})
        job = self.wait_status_job("files_job")
        self.assertEqual(job["state"], "done", job)
        self.assertEqual(job["files"], 3, job)
        listing = self.invoke("files", query={"limit": "50"})
        self.assertEqual(listing["total"], 2)
        self.assertEqual({x["name"] for x in listing["items"]}, {"pack.zip", "note.txt"})
        self.assertEqual(self.invoke("files/groups")["groups"][0]["count"], 2)
        self.assertEqual(self.invoke("files", query={"special": "1"})["total"], 1)
        self.assertEqual(self.invoke("files", query={"q": "sub"})["total"], 1)
        self.assertEqual(self.invoke("files", query={"ext": "zip"})["total"], 1)
        self.assertEqual(self.invoke("files", query={"uploader": "90002"})["total"], 1)
        self.assertEqual(self.invoke("files", query={"min_size": "5", "max_size": "12"})["total"], 1)
        starred_item = self.invoke("files", query={"special": "1"})["items"][0]
        self.assertEqual(starred_item["name"], "pack.zip")
        self.assertEqual(starred_item["uploader_qq"], "90002")
        folder_item = self.invoke("files", query={"q": "note"})["items"][0]
        self.assertEqual(folder_item["folder_path"], "sub")
        self.invoke("files/download", {"ids": [starred_item["id"]]})
        dl = self.wait_status_job("file_download_job")
        self.assertEqual(dl["state"], "done", dl)
        self.assertEqual(dl["done"], 1, dl)
        target = self.root / "group_files" / "测试群" / "pack.zip"
        self.assertTrue(target.is_file())
        self.assertEqual(target.read_bytes(), b"0123456789ab")
        listed = self.invoke("files", query={"q": "pack"})["items"][0]
        self.assertTrue(listed["downloaded"])
        self.assertEqual(listed["downloaded_path"], str(target))
        self.assertFalse(self.invoke("files", query={"q": "pack"})["items"][0]["gone"])
        for payload in ({"ids": []}, {"ids": [1] * 21}, {"ids": ["bad"]}, {"ids": [True]}):
            with self.subTest(payload=payload):
                with self.assertRaises(CliError):
                    self.invoke("files/download", payload)
        with self.assertRaises(CliError):
            self.invoke("files/scan", {"group": "999999"})
        self.assertEqual(self.invoke("status")["counts"]["group_files"], 2)
        # 再扫一次少一个文件：未再出现的标记为已失效
        self.http.file_folders[(GROUP, "d1")]["files"] = []
        self.invoke("files/scan", {})
        self.assertEqual(self.wait_status_job("files_job")["state"], "done")
        self.assertTrue(self.invoke("files", query={"q": "note"})["items"][0]["gone"])
        # 超过单文件下载上限的索引项直接拒绝
        big = dict(self.http.file_folders[(GROUP, "")]["files"][0])
        big.update(file_id="big1", file_name="huge.bin", file_size=2 * 1024 * 1024 * 1024 + 1,
                   uploader="90002", uploader_name="star")
        self.http.file_folders[(GROUP, "")]["files"].append(big)
        self.invoke("files/scan", {})
        self.assertEqual(self.wait_status_job("files_job")["state"], "done")
        big_item = self.invoke("files", query={"q": "huge"})["items"][0]
        with self.assertRaises(CliError):
            self.invoke("files/download", {"ids": [big_item["id"]]})
        self.assertEqual(self.invoke("files/cancel")["files_job"]["running"], False)

    def test_group_file_download_refreshes_expired_file_id(self):
        self.config()
        self.http.file_folders[(GROUP, "")] = {
            "files": [{"file_id": "stale", "file_name": "new.bin", "file_size": 3, "busid": 102}],
            "folders": [],
        }
        self.invoke("files/scan", {})
        self.assertEqual(self.wait_status_job("files_job")["state"], "done")
        item = self.invoke("files", query={"q": "new"})["items"][0]
        self.http.file_folders[(GROUP, "")] = {
            "files": [{"file_id": "fresh", "file_name": "new.bin", "file_size": 3, "busid": 102}],
            "folders": [],
        }
        self.http.images["/files/new.bin"] = b"abc"
        self.http.file_urls["fresh"] = "https://example.invalid/files/new.bin"
        self.invoke("files/download", {"ids": [item["id"]]})
        dl = self.wait_status_job("file_download_job")
        self.assertEqual(dl["state"], "done", dl)
        self.assertEqual(dl["done"], 1, dl)
        listed = self.invoke("files", query={"q": "new"})["items"][0]
        self.assertEqual(listed["file_id"], "fresh")
        self.assertTrue((self.root / "group_files" / "测试群" / "new.bin").is_file())

    def test_ingest_batch_partial_failure_and_validation(self):
        png_a = png_bytes(api_graph("a cat"), ui_workflow(), color=(10, 20, 30))
        png_b = png_bytes(api_graph("b dog"), None, color=(40, 50, 60))
        png_c = png_bytes(api_graph("c fox"), None, color=(70, 80, 90))
        md5_a = self.seed_image(png_a, origin="/img/cat.png")
        md5_b = self.seed_image(png_b, origin="/img/dog.png")
        md5_c = self.seed_image(png_c, origin="/img/fox.png")
        self.caps.image_results[md5_b] = dict(IMAGE_META, positive="b dog", model="other.safetensors")
        self.caps.image_results[md5_c] = dict(IMAGE_META, positive="c fox")
        now = int(time.time() * 1000)
        self.http.messages[GROUP] = [
            message("b1", now - 3000, [pic_element(md5_a, len(png_a), origin="/img/cat.png")]),
            message("b2", now - 2000, [pic_element(md5_b, len(png_b), origin="/img/dog.png")]),
            message("b3", now - 1000, [pic_element(md5_c, len(png_c), origin="/img/fox.png")]),
        ]
        job = self.run_simple_collect()
        self.assertEqual(job["kept"], 3, job)
        self.caps.image_results[md5_c] = NO_META
        missing = hashlib.md5(b"missing").hexdigest()
        res = self.invoke("ingest/batch", {
            "md5s": [md5_a, missing, md5_c, md5_b, md5_a],
            "targets": ["promptlib"], "slug": "batch-style", "tags": ["批量"], "keep_original": False,
        })
        self.assertEqual(res["total"], 4)
        self.assertEqual(res["succeeded"], 2)
        self.assertEqual(res["failed"], 2)
        self.assertEqual(res["duplicates"], 0)
        by_md5 = {row["md5"]: row for row in res["results"]}
        self.assertTrue(by_md5[md5_a]["ok"])
        self.assertFalse(by_md5[missing]["ok"])
        self.assertFalse(by_md5[md5_c]["ok"])
        self.assertIn("生成数据", by_md5[md5_c]["error"])
        self.assertTrue(by_md5[md5_b]["ok"])
        calls = [c["payload"] for c in self.caps.calls if c["name"] == "asset.contribute"]
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0]["positive"], "a cat, masterpiece")
        self.assertEqual(calls[1]["positive"], "b dog")
        self.assertEqual(calls[1]["model"], "other.safetensors")
        self.assertEqual(calls[0]["slug"], "batch-style")
        self.assertEqual(calls[1]["tags"], ["批量"])
        self.assertFalse(calls[0]["keep_original"])
        self.assertEqual(base64.b64decode(calls[1]["image_b64"]), png_b)
        self.assertEqual(self.invoke("item", query={"md5": md5_a})["ingested_asset_id"], by_md5[md5_a]["id"])
        self.assertEqual(self.invoke("item", query={"md5": md5_b})["ingested_asset_id"], by_md5[md5_b]["id"])
        for payload in ({"md5s": [], "targets": ["promptlib"]},
                        {"md5s": ["bad"], "targets": ["promptlib"]},
                        {"md5s": [md5_a] * 41, "targets": ["promptlib"]},
                        {"md5s": [md5_a], "targets": []},
                        {"md5s": [md5_a], "targets": ["promptlib"], "keep_original": "yes"}):
            with self.subTest(payload=payload):
                with self.assertRaises(CliError):
                    self.invoke("ingest/batch", payload)
        self.caps.enabled.discard("asset.contribute")
        with self.assertRaises(CliError) as caught:
            self.invoke("ingest/batch", {"md5s": [md5_a], "targets": ["promptlib"]})
        self.assertEqual(caught.exception.code, "unavailable")

    def test_ingest_without_intake_unavailable(self):
        md5, _ = self.seed_collected()
        self.caps.enabled.discard("asset.contribute")
        self.assertEqual(self.invoke("ingest/preview", {"md5": md5})["positive"], "a cat, masterpiece")
        with self.assertRaises(CliError) as caught:
            self.invoke("ingest", {"md5": md5, "targets": ["promptlib"], "positive": "x",
                                   "negative": "", "model": "", "slug": "", "tags": [],
                                   "groups": [], "sampler": {}, "size": [], "keep_original": False})
        self.assertEqual(caught.exception.code, "unavailable")
        self.caps.enabled.discard("asset.inspect")
        with self.assertRaises(CliError) as caught:
            self.invoke("ingest/preview", {"md5": md5})
        self.assertEqual(caught.exception.code, "unavailable")
        self.caps.enabled.add("asset.inspect")
        imported = self.invoke("prompts/import", {"kind": "prompt", "text": "PROMPT a cat, best quality"})
        self.caps.enabled.discard("asset.contribute")
        with self.assertRaises(CliError) as caught:
            self.invoke("prompts/ingest", {"id": imported["id"], "targets": ["promptlib"], "positive": "x",
                                           "negative": "", "model": "", "slug": "", "tags": [],
                                           "groups": [], "sampler": {}, "size": []})
        self.assertEqual(caught.exception.code, "unavailable")
        self.caps.enabled.discard("prompt.libraries")
        with self.assertRaises(CliError) as caught:
            self.invoke("extractor_libraries")
        self.assertEqual(caught.exception.code, "unavailable")
        with self.assertRaises(CliError) as caught:
            self.invoke("prompts/save_extractor", {"id": 999, "library_id": "lib1"})
        self.assertEqual(caught.exception.code, "not_found")

    def test_run_targets_variants_and_submit(self):
        md5, _ = self.seed_collected()
        targets = self.invoke("run/targets")
        by_id = {w["id"]: w for w in targets["workflows"]}
        self.assertEqual(by_id["demo"]["positive_field"], "positive")
        self.assertEqual(by_id["demo"]["negative_field"], "negative")
        self.assertEqual(by_id["demo"]["seed_fields"], ["seed"])
        self.assertEqual(by_id["multi"]["positive_field"], "positive")
        self.assertIsNone(by_id["multi"]["negative_field"])
        self.assertEqual(by_id["multi"]["seed_fields"], ["seed_a"])
        self.assertEqual(by_id["noslot"]["positive_field"], None)
        self.assertTrue(targets["run_available"])
        self.assertIn("default_run_workflow", targets)
        with self.assertRaises(CliError) as caught:
            self.invoke("run", {"md5": md5, "workflow": "noslot", "positive": "x"})
        self.assertEqual(caught.exception.code, "bad_param")
        pos, neg = "光" * 999_999 + "🌟", "雾" * 999_999 + "尾"
        res = self.invoke("run", {"md5": md5, "workflow": "demo", "positive": pos,
                                  "negative": neg, "seed_mode": "keep"})
        self.assertEqual(res["prompt_id"], "pid-1")
        payload = [c for c in self.caps.calls if c["name"] == "run.submit"][-1]["payload"]
        self.assertEqual(payload["workflow"], "demo")
        self.assertEqual(payload["params"], {"positive": pos, "negative": neg, "seed": 42})
        self.invoke("run", {"md5": md5, "workflow": "demo", "positive": "x", "negative": "", "seed_mode": "none"})
        payload = [c for c in self.caps.calls if c["name"] == "run.submit"][-1]["payload"]
        self.assertEqual(payload["params"], {"positive": "x", "negative": ""})
        self.invoke("run", {"md5": md5, "workflow": "demo", "positive": "x", "negative": "", "seed_mode": "random"})
        payload = [c for c in self.caps.calls if c["name"] == "run.submit"][-1]["payload"]
        self.assertIsInstance(payload["params"]["seed"], int)
        self.assertEqual(payload["params"]["negative"], "")
        self.invoke("run", {"md5": md5, "workflow": "multi", "positive": "m", "negative": "ignored",
                            "seed_mode": "keep"})
        payload = [c for c in self.caps.calls if c["name"] == "run.submit"][-1]["payload"]
        self.assertEqual(payload["params"], {"positive": "m", "seed_a": 42})
        with self.assertRaises(CliError) as caught:
            self.invoke("run", {"md5": md5, "workflow": "missing", "positive": "x"})
        self.assertEqual(caught.exception.code, "bad_param")
        self.caps.enabled.discard("run.submit")
        self.assertFalse(self.invoke("run/targets")["run_available"])
        with self.assertRaises(CliError) as caught:
            self.invoke("run", {"md5": md5, "workflow": "demo", "positive": "x"})
        self.assertEqual(caught.exception.code, "unavailable")

    def test_qce_network_safety_and_redirect(self):
        with self.assertRaises(Exception):
            self.qce.validate_origin("//evil.example/x")
        with self.assertRaises(Exception):
            self.qce.validate_origin("http://evil.example/x")
        with self.assertRaises(Exception):
            self.qce.validate_origin("/a/../b")
        with self.assertRaises(Exception):
            self.qce.validate_origin("/a\\b")
        self.assertEqual(self.qce.qq_url("/img/cat.png", "rk"), self.http.base + "/img/cat.png?rkey=rk")
        self.assertEqual(self.qce.qq_url("/img/cat.png?x=1", "rk"), self.http.base + "/img/cat.png?x=1&rkey=rk")
        png = png_bytes(api_graph(), None)
        self.http.images["/img/cat.png"] = png
        cfg = {"qce_url": self.http.base, "onebot_url": self.http.base, "groups": []}
        box = {"v": "RKEY123", "refresh": lambda: "RKEY123"}
        rec = {"local": "", "origin": "/img/cat.png", "md5": "a" * 32}
        with patch.dict(os.environ, {"HTTP_PROXY": "http://127.0.0.1:1", "HTTPS_PROXY": "http://127.0.0.1:1"}):
            data = self.qce.download_image(cfg, rec, box)
        self.assertEqual(data, png)
        prefix = self.qce.fetch_prefix(cfg, rec, box)
        self.assertTrue(prefix.startswith(b"\x89PNG"))
        self.assertTrue(self.qce.prefix_has_meta(prefix))
        # 302 不跟随
        self.http.image_requests.clear()
        with self.assertRaises(self.qce.CollectError):
            self.qce.download_image(cfg, dict(rec, origin="/redirect"), box)
        self.assertEqual(self.http.image_requests, [])
        with self.assertRaises(Exception):
            self.qce.download_image(cfg, dict(rec, origin="//evil/x"), box)


class RegressionTests(Isolated):
    def seed_collected(self, png=None):
        png = png or png_bytes(api_graph(), ui_workflow())
        md5 = self.seed_image(png, origin="/img/cat.png")
        now = int(time.time() * 1000)
        self.http.messages[GROUP] = [message("r1", now - 1000, [pic_element(md5, len(png), origin="/img/cat.png")])]
        job = self.run_simple_collect()
        self.assertEqual(job["kept"], 1, job)
        return md5, png

    def test_workflow_comment_description_and_jpeg_comment(self):
        import io as _io
        from PIL import Image, PngImagePlugin
        from agentbridge import media_meta
        ts = sys.modules["agentbridge_plugin_qqcollect.qqcollect_core.textscan"]
        wf = ts.workflows_from_fields({"comment": json.dumps({"workflow": ui_workflow()})})
        self.assertEqual(len(wf), 1)
        self.assertEqual(wf[0]["format"], "ui")
        self.assertEqual(json.loads(wf[0]["raw"])["nodes"][0]["type"], "KSampler")
        self.assertEqual(ts.workflows_from_fields({"description": ui_workflow()})[0]["format"], "ui")
        self.assertEqual(ts.workflows_from_fields({"prompt": api_graph()})[0]["format"], "api")
        self.assertEqual(ts.workflows_from_fields({"parameters": ui_workflow()})[0]["format"], "ui")
        self.assertEqual(ts.workflows_from_fields({"comment": "not json"}), [])
        jpg_buf = _io.BytesIO()
        Image.new("RGB", (1024, 1024), (1, 2, 3)).save(jpg_buf, "JPEG")
        jpg = jpg_buf.getvalue()
        payload = ui_workflow().encode("utf-8")
        com = b"\xff\xfe" + (len(payload) + 2).to_bytes(2, "big") + payload
        with_com = jpg[:2] + com + jpg[2:]
        path = home / "com.jpg"
        path.write_bytes(with_com)
        fields, _size, _dup = media_meta.read_container_tags(path)
        self.assertIn("comment", fields)
        self.assertEqual(ts.workflows_from_fields(fields)[0]["format"], "ui")
        png_buf = _io.BytesIO()
        info = PngImagePlugin.PngInfo()
        info.add_text("Comment", ui_workflow())
        Image.new("RGB", (1024, 1024), (4, 5, 6)).save(png_buf, "PNG", pnginfo=info)
        png = png_buf.getvalue()
        md5 = self.seed_image(png, origin="/img/comment.png")
        now = int(time.time() * 1000)
        self.http.messages[GROUP] = [
            message("cm1", now - 1000, [pic_element(md5, len(png), origin="/img/comment.png")])]
        job = self.run_simple_collect()
        self.assertEqual(job["state"], "done", job)
        self.assertEqual(job["workflows_added"], 1, job)
        items = self.invoke("prompts", query={"kind": "workflow"})["items"]
        self.assertEqual(items[0]["format"], "ui")

    def test_workflow_capture_off_then_enabled(self):
        now = int(time.time() * 1000)
        self.http.messages[GROUP] = [message("wf1", now - 1000, [
            {"elementType": 1, "textElement": {"content": ui_workflow()}}])]
        job1 = self.run_simple_collect(collect_workflows=False, collect_prompts=False)
        self.assertEqual(job1["state"], "done")
        self.assertEqual(job1["workflows_added"], 0)
        seen = sys.modules["agentbridge_plugin_qqcollect.qqcollect_core.store"].Store(self.root).seen_ids(GROUP)
        self.assertEqual(seen, set())
        job2 = self.run_simple_collect(collect_workflows=True, collect_prompts=False)
        self.assertEqual(job2["state"], "done")
        self.assertEqual(job2["workflows_added"], 1, job2)

    def test_incomplete_pagination_keeps_cursor(self):
        md5, png = self.seed_collected()
        before = self.invoke("status")["groups"][0]
        self.assertTrue(before["last_ms"])
        self.http.incomplete = True
        self.invoke("start", {"mode": "incremental"})
        job = self.wait_job()
        self.assertEqual(job["state"], "done", job)
        after = self.invoke("status")["groups"][0]
        self.assertEqual(after["last_ms"], before["last_ms"])
        self.assertIn("窗口拉取失败", after["last_error"])

    def test_cancel_with_queued_downloads_returns_quickly(self):
        now = int(time.time() * 1000)
        base = png_bytes(api_graph(), ui_workflow())
        msgs = []
        for i in range(24):
            data = base + bytes([i])
            md5 = hashlib.md5(data).hexdigest()
            origin = "/img/q%d.png" % i
            msgs.append(message("q%d" % i, now - 2000 + i, [pic_element(md5, len(data), origin=origin)]))
        self.http.messages[GROUP] = msgs
        self.config()
        blocked, release = threading.Event(), threading.Event()
        service = sys.modules["agentbridge_plugin_qqcollect.qqcollect_core.service"]
        wait = service.wait
        requests = []

        def waiting(*args, **kwargs):
            blocked.set()
            return wait(*args, **kwargs)

        def slow_prefix(*args, **kwargs):
            requests.append(True)
            release.wait(4)
            return b""

        with patch.object(self.qce, "fetch_prefix", slow_prefix), patch.object(service, "wait", waiting):
            try:
                self.invoke("start", {"mode": "days", "days": 0.1})
                self.assertTrue(blocked.wait(3))
                self.invoke("cancel")
                self.assertEqual(self.wait_job(timeout=1)["state"], "cancelled")
            finally:
                release.set()
        self.assertLessEqual(len(requests), 12)

    def test_delete_db_failure_rollback_and_recollect_skips_trash(self):
        md5, png = self.seed_collected()
        store_mod = sys.modules["agentbridge_plugin_qqcollect.qqcollect_core.store"]
        path = self.root / "images" / GROUP / (md5 + ".png")
        with patch.object(store_mod.Store, "change_trash", side_effect=CliError("bad_param", "db fail")), \
                patch.object(os, "rename", side_effect=AssertionError("登记失败前不应移动文件")):
            with self.assertRaises(CliError):
                self.invoke("delete", {"md5": md5})
        self.assertEqual(path.read_bytes(), png)
        self.assertEqual(self.invoke("items", query={})["total"], 1)
        self.invoke("delete", {"md5": md5})
        self.assertEqual(self.invoke("status")["counts"]["images"], 0)
        self.assertEqual(self.invoke("status")["counts"]["trash"], 1)
        job = self.run_simple_collect()
        self.assertEqual(job["state"], "done", job)
        self.assertGreaterEqual(job["duplicates"], 1)
        self.assertEqual(self.invoke("status")["counts"]["images"], 0)
        self.assertFalse(path.exists())

    def test_collect_does_not_commit_incomplete_or_cancelled_inspection(self):
        png = png_bytes(api_graph(), ui_workflow())
        md5 = self.seed_image(png)
        now = int(time.time() * 1000)
        self.http.messages[GROUP] = [message("a", now - 1000, [pic_element(md5, len(png), origin="/img/cat.png")])]
        self.caps.image_results[md5] = {}
        self.assertEqual(self.run_simple_collect()["state"], "error")
        self.assertFalse(self.invoke("status")["groups"][0]["last_ms"])

        def cancel_inspection(raw):
            self.invoke("cancel")
            return IMAGE_META

        integration = sys.modules["agentbridge_plugin_qqcollect.qqcollect_core.integration"]
        with patch.object(integration, "inspect_image", cancel_inspection):
            self.assertEqual(self.run_simple_collect()["state"], "cancelled")
        self.assertEqual(self.invoke("status")["counts"]["images"], 0)
        self.assertFalse((self.root / "images" / GROUP / (md5 + ".png")).exists())
        self.caps.image_results.clear()
        self.assertEqual(self.run_simple_collect()["kept"], 1)

    def test_recheck_requires_explicit_result_and_stops_after_cancel(self):
        md5, png = self.seed_collected()
        image = self.root / "images" / GROUP / (md5 + ".png")
        self.caps.image_results[md5] = {}
        self.invoke("start", {"mode": "recheck"})
        self.assertEqual(self.wait_job()["state"], "error")
        self.assertEqual(image.read_bytes(), png)

        def cancel_inspection(raw):
            self.invoke("cancel")
            return NO_META

        integration = sys.modules["agentbridge_plugin_qqcollect.qqcollect_core.integration"]
        with patch.object(integration, "inspect_image", cancel_inspection):
            self.invoke("start", {"mode": "recheck"})
            self.assertEqual(self.wait_job()["state"], "cancelled")
        self.assertEqual(image.read_bytes(), png)
        self.assertEqual(self.invoke("status")["counts"]["trash"], 0)

    def test_trash_commit_failure_and_conflicting_recovery(self):
        import sqlite3
        from agentbridge import sqlite_util

        md5, png = self.seed_collected()
        image = self.root / "images" / GROUP / (md5 + ".png")
        trash = self.root / "trash" / GROUP / image.name
        transaction = sqlite_util.immediate_tx

        @contextmanager
        def fail_commit(db):
            with transaction(db):
                yield db
                if image.exists():
                    trash.write_bytes(b"other")
                raise sqlite3.OperationalError("commit")

        with patch.object(sqlite_util, "immediate_tx", fail_commit):
            with self.assertRaises(sqlite3.OperationalError):
                self.invoke("delete", {"md5": md5})
        self.assertEqual(image.read_bytes(), png)
        self.invoke("delete", {"md5": md5})
        with patch.object(sqlite_util, "immediate_tx", fail_commit):
            with self.assertRaises(CliError) as caught:
                self.invoke("restore", {"md5": md5})
        self.assertIn("提交失败：OperationalError，恢复补偿失败：FileExistsError", caught.exception.message)
        self.assertIsInstance(caught.exception.__cause__, sqlite3.OperationalError)
        self.assertEqual((image.read_bytes(), trash.read_bytes()), (png, b"other"))
        self.assertEqual(self.invoke("status")["counts"]["trash"], 1)

    def test_seen_prune_and_qce_limits(self):
        store_mod = sys.modules["agentbridge_plugin_qqcollect.qqcollect_core.store"]
        store = store_mod.Store(self.root)
        store.add_seen("g", [str(i) for i in range(50005)])
        store.prune_seen()
        self.assertEqual(len(store.seen_ids("g")), 50000)
        self.assertIsNone(self.qce.valid_local_path(str(home)))
        self.assertIsNone(self.qce.valid_local_path(str(home / "missing.png")))
        sample = home / "sample.bin"
        sample.write_bytes(b"12345")
        self.assertIsNone(self.qce.valid_local_path(str(sample), max_bytes=4))
        self.assertEqual(self.qce.valid_local_path(str(sample), max_bytes=5, cache_dirs=[home]), sample)
        png = png_bytes(api_graph(), None)
        self.http.images["/img/cat.png"] = png
        cfg = {"qce_url": self.http.base, "onebot_url": self.http.base, "groups": []}
        box = {"v": "RKEY123", "refresh": lambda: "RKEY123"}
        rec = {"local": "", "origin": "/img/cat.png", "md5": "b" * 32}
        with self.assertRaises(self.qce.CollectError):
            self.qce.download_image(cfg, rec, box, max_bytes=10)
        self.assertEqual(self.qce.qq_url("/img/a.png", "x&y#z"),
                         self.http.base + "/img/a.png?rkey=x%26y%23z")
        with self.assertRaises(self.qce.CollectError):
            self.qce.qq_url("/img/a.png", "bad key")

    def test_concurrent_start_only_one_job(self):
        self.http.delay = 0.2
        now = int(time.time() * 1000)
        self.http.messages[GROUP] = [message("s1", now - 1000, [])]
        self.config()
        barrier = threading.Barrier(2)
        results = []

        def run():
            barrier.wait()
            try:
                self.invoke("start", {"mode": "days", "days": 0.1})
                results.append("ok")
            except CliError as exc:
                results.append(exc.code)

        threads = [threading.Thread(target=run) for _ in range(2)]
        for th in threads:
            th.start()
        for th in threads:
            th.join(5)
        self.assertEqual(sorted(results), ["bad_param", "ok"])
        job = self.wait_job()
        self.assertIn(job["state"], ("done", "cancelled"))


    def test_pool_capacity_processes_all_images(self):
        now = int(time.time() * 1000)
        base = png_bytes(api_graph(), ui_workflow())
        msgs = []
        for i in range(25):
            data = base + ("x%d" % i).encode("ascii")
            md5 = hashlib.md5(data).hexdigest()
            origin = "/img/cap%d.png" % i
            self.http.images[origin] = data
            msgs.append(message("cap%d" % i, now - 5000 + i, [pic_element(md5, len(data), origin=origin)]))
        self.http.messages[GROUP] = msgs
        # This case checks capacity, not throughput. Slow CI disks can take
        # more than the single-image deadline to persist all 25 fixtures.
        job = self.run_simple_collect(job_timeout=30.0)
        self.assertEqual(job["state"], "done", job)
        self.assertEqual(job["prefix_passed"], 25, job)
        self.assertEqual(job["downloaded"], 25, job)
        self.assertEqual(job["kept"], 25, job)
        self.assertEqual(self.invoke("status")["counts"]["images"], 25)
        self.assertEqual(self.invoke("items", query={"limit": "120"})["total"], 25)

    def test_cancel_during_download_phase(self):
        now = int(time.time() * 1000)
        base = png_bytes(api_graph(), ui_workflow())
        msgs = []
        for i in range(24):
            data = base + ("d%d" % i).encode("ascii")
            md5 = hashlib.md5(data).hexdigest()
            origin = "/img/dl%d.png" % i
            self.http.images[origin] = data
            msgs.append(message("dl%d" % i, now - 5000 + i, [pic_element(md5, len(data), origin=origin)]))
        self.http.messages[GROUP] = msgs
        self.http.image_delay = 0.4
        self.config()
        self.invoke("start", {"mode": "days", "days": 0.1})
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            job = self.invoke("status")["job"]
            if any(r["range"] is None for r in self.http.image_requests):
                break
            time.sleep(0.02)
        self.assertTrue(any(r["range"] is None for r in self.http.image_requests), "download phase did not start")
        self.invoke("cancel")
        started = time.monotonic()
        job = self.wait_job()
        elapsed = time.monotonic() - started
        self.assertEqual(job["state"], "cancelled", job)
        self.assertLess(elapsed, 1.0)
        time.sleep(0.7)
        full = [r for r in self.http.image_requests if r["range"] is None]
        self.assertLessEqual(len(full), 10)

    def test_prefix_exception_is_isolated(self):
        now = int(time.time() * 1000)
        good = png_bytes(api_graph(), ui_workflow())
        bad = good + b"bad"
        md5_good = self.seed_image(good, origin="/img/good.png")
        md5_bad = self.seed_image(bad, origin="/img/bad.png")
        self.http.messages[GROUP] = [
            message("px1", now - 2000, [pic_element(md5_bad, len(bad), origin="/img/bad.png")]),
            message("px2", now - 1000, [pic_element(md5_good, len(good), origin="/img/good.png")]),
        ]
        orig = self.qce.fetch_prefix

        def wrapped(cfg, rec, box, **kw):
            if rec.get("origin") == "/img/bad.png":
                raise ValueError("boom")
            return orig(cfg, rec, box, **kw)

        self.caps.image_results[md5_bad] = IMAGE_META
        self.caps.image_results[md5_good] = IMAGE_META
        with patch.object(self.qce, "fetch_prefix", side_effect=wrapped):
            job = self.run_simple_collect()
        self.assertEqual(job["state"], "done", job)
        self.assertEqual(job["failed"], 1, job)
        self.assertEqual(job["kept"], 1, job)
        self.assertEqual(self.invoke("items", query={})["items"][0]["md5"], md5_good)

    def test_http_error_detail_and_fatal_account_error(self):
        msg, fatal = self.qce._http_error_message(500, b'{"result": -2, "message": "native query failed"}')
        self.assertTrue(fatal)
        self.assertIn("result=-2", msg)
        self.assertIn("登录账号已加入目标群", msg)
        msg, fatal = self.qce._http_error_message(500, b"result=2004007: reach max retry time limit!")
        self.assertFalse(fatal)
        self.assertIn("result=2004007", msg)
        self.assertIn("毫秒", msg)
        msg, fatal = self.qce._http_error_message(500, b'{"error": "boom"}')
        self.assertFalse(fatal)
        self.assertIn("HTTP 500", msg)
        self.assertNotIn("登录账号", msg)
        # result=-2 直接失败，不再切分重试
        now = int(time.time() * 1000)
        self.http.messages[GROUP] = [message("e1", now - 1000, [])]
        self.http.qce_fail = True
        self.http.qce_error = (500, {"result": -2, "message": "native query failed"})
        self.config()
        self.invoke("start", {"mode": "days", "days": 0.1})
        job = self.wait_job()
        self.assertEqual(job["state"], "error", job)
        self.assertIn("result=-2", job["error"])
        self.assertIn("登录账号已加入目标群", job["error"])
        self.assertEqual(self.http.error_calls, 1)
        # 2004007 非致命：记录带错误码的日志，任务不出现致命错误
        self.http.error_calls = 0
        self.http.qce_error = (500, {"result": 2004007, "message": "reach max retry time limit!"})
        self.invoke("start", {"mode": "days", "days": 0.1})
        job2 = self.wait_job()
        self.assertEqual(job2["state"], "done", job2)
        self.assertGreaterEqual(self.http.error_calls, 1)
        self.assertTrue(any("result=2004007" in line and "毫秒" in line
                            for line in self.invoke("status")["logs"]))
        # OneBot 返回失败时在日志里保留 retcode 原因
        self.http.qce_fail = False
        self.http.error_calls = 0
        png = png_bytes(api_graph("rkey cat"), None)
        md5 = self.seed_image(png, origin="/img/rkey.png")
        self.http.onebot_error = {"status": "failed", "retcode": 100, "message": "user not in group"}
        self.http.messages[GROUP] = [message("r1", now - 1000, [pic_element(md5, len(png), origin="/img/rkey.png")])]
        job3 = self.run_simple_collect(days=0.1)
        self.assertEqual(job3["state"], "done", job3)
        logs = self.invoke("status")["logs"]
        self.assertTrue(any("OneBot 取 rkey 失败" in line and "retcode=100" in line for line in logs))

    def test_auth_failure_aborts_job(self):
        now = int(time.time() * 1000)
        self.http.messages[GROUP] = [message("au1", now - 1000, [])]
        self.http.auth_fail = True
        self.config()
        self.invoke("start", {"mode": "days", "days": 0.1})
        job = self.wait_job()
        self.assertEqual(job["state"], "error", job)
        self.assertIn("认证失败", job["error"])
        self.assertIsNone(self.invoke("status")["groups"][0]["last_ms"])

    def test_run_default_host_workflow(self):
        with patch.object(sys.modules["agentbridge.config"], "load", return_value={"default_workflow": "demo"}):
            result = self.invoke("run/targets")
        self.assertEqual(result["default_run_workflow"], "demo")
        with patch.object(sys.modules["agentbridge.config"], "load", return_value={"default_workflow": "missing"}):
            result = self.invoke("run/targets")
        self.assertEqual(result["default_run_workflow"], "")


if __name__ == "__main__":
    unittest.main()
