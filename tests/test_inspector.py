"""离线回归：只复制节点 Python 白名单，使用标准库合成图、假 ComfyUI 和 Mock HTTP。"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import importlib.util
import io
import json
import os
import socket
import struct
import sys
import tempfile
import unittest
import urllib.error
import urllib.request
import zlib
from contextlib import ExitStack
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch


ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "companions" / "ComfyUI-Image-Meta-Inspector"
BASE = "http://127.0.0.1:8196"
NAME = "合成.png"


def png(pixel=10):
    def chunk(key, data):
        return struct.pack(">I", len(data)) + key + data + struct.pack(">I", zlib.crc32(key + data))

    text = b"parameters\0paper boat\nNegative prompt: blur\nSteps: 17, Sampler: Euler, CFG scale: 5, Seed: 29, Size: 1x1"
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
            + chunk(b"tEXt", text) + chunk(b"IDAT", zlib.compress(bytes([0, pixel, 20, 30])))
            + chunk(b"IEND", b""))


def write_bytes(path, data):
    tmp = path.with_suffix(".tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)


class Routes(dict):
    def post(self, path):
        def add(fn):
            if path in self:
                raise AssertionError(path)
            self[path] = fn
            return fn
        return add

    get = post


class InspectorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        stack = ExitStack()
        cls.addClassCleanup(stack.close)
        for obj, name in ((socket, "getaddrinfo"), (socket.socket, "connect"), (socket.socket, "connect_ex")):
            stack.enter_context(patch.object(obj, name, side_effect=AssertionError("network forbidden")))
        stack.enter_context(patch.object(os, "environ", {}))
        stack.enter_context(patch.object(sys, "dont_write_bytecode", True))
        tmp = Path(stack.enter_context(tempfile.TemporaryDirectory(dir=ROOT / "tests", prefix="imi-")))
        pkg = tmp / "inspector_fixture"
        pkg.mkdir()
        for filename in ("nodes.py", "__init__.py", "parsers.py"):
            write_bytes(pkg / filename, (SOURCE / filename).read_bytes())
        inbox = tmp / "input"
        inbox.mkdir()
        cls.picture = inbox / NAME
        mods = {name: ModuleType(name) for name in ("folder_paths", "nodes", "server", "aiohttp")}
        mods["folder_paths"].get_input_directory = lambda: str(inbox)
        mods["folder_paths"].get_annotated_filepath = lambda name: str(inbox / name)
        mods["folder_paths"].get_filename_list = lambda key: []
        mods["nodes"].LoadImage = Mock()
        mods["nodes"].LoadImage.return_value.load_image.return_value = ("pixels", "mask")
        mods["nodes"].LoadImage.INPUT_TYPES.return_value = {"required": {"image": ([NAME],)}}
        cls.server = SimpleNamespace(routes=Routes(), send_sync=Mock())
        mods["server"].PromptServer = SimpleNamespace(instance=cls.server)
        mods["aiohttp"].web = SimpleNamespace(json_response=lambda body, status=200: (status, body))
        spec = importlib.util.spec_from_file_location(pkg.name, pkg / "__init__.py")
        cls.package = importlib.util.module_from_spec(spec)
        mods[pkg.name] = cls.package
        stack.enter_context(patch.dict(sys.modules, mods))
        with patch.object(urllib.request.OpenerDirector, "open", side_effect=AssertionError("startup HTTP")):
            spec.loader.exec_module(cls.package)
        cls.node = cls.package.nodes

    def setUp(self):
        self.node._SCANS.clear()
        env = patch.object(os, "environ", {})
        env.start()
        self.addCleanup(env.stop)
        self.raw = png()
        self.digest = hashlib.sha256(self.raw).hexdigest()
        write_bytes(self.picture, self.raw)
        self.sent = []
        self.imported = {
            "asset": {"id": 27, "sha256": self.digest, "preview_ready": True, "duplicate": True},
            "original": {"path": "hidden-original"},
            "results": [{"target": "ink", "library_id": "ink", "ok": True, "indexed": True,
                         "legacy_status": "disabled", "asset_id": 27}],
        }
        http = patch.object(urllib.request.OpenerDirector, "open", side_effect=self.respond)
        self.http = http.start()
        self.addCleanup(http.stop)

    def respond(self, request, timeout):
        self.assertTrue(request.full_url.startswith(BASE + "/api/"))
        path = request.full_url[len(BASE):]
        body = json.loads(request.data) if request.data else None
        self.sent.append((request.method, path, body))
        if path == "/api/intake/scan":
            data = {"content_id": hashlib.sha256(base64.b64decode(body["data_b64"])).hexdigest(),
                    "source": "a1111", "positive": "paper boat", "groups": [{"loras": [{}, {}]}],
                    "sampler": {"seed_text": "9007199254740997"}, "thumb_url": "hidden-thumb"}
        elif path == "/api/status":
            data = {"version": "test", "comfy_up": False, "queue": {"running": 0}}
        elif path == "/api/intake/libraries":
            data = {"libraries": [{"id": "notes", "default": True, "path": "hidden-lib"},
                                  {"id": "ink"}, {"id": "none", "enabled": False}],
                    "last_targets": ["ink", "none", "gone"], "last_import_at": "now"}
        elif path == "/api/intake/import":
            data = self.imported
        elif path == "/api/intake/assets?id=27":
            data = {"id": 27, "tags": ["old", "ink"], "collections": ["ink"], "preview_ready": True,
                    "variants": [{"storage_key": "hidden"}]}
        elif path == "/api/intake/assets":
            data = {"id": 27, "tags": body["tags"], "changed": True}
        else:
            self.fail("unexpected path")
        return io.BytesIO(json.dumps({"ok": True, "data": data}).encode())

    def route(self, name, payload=None, headers=None):
        # 所有 await 都由内存 Mock 同步完成；不创建事件循环或本机套接字。
        call = self.server.routes["/image_meta_inspector/" + name]
        base_headers = {"Host": "127.0.0.1:8188", "Origin": "http://127.0.0.1:8188",
                        "Content-Type": "application/json"}
        base_headers.update(headers or {})
        request = SimpleNamespace(json=AsyncMock(return_value=payload), headers=base_headers,
                                  method="POST", remote="127.0.0.1")
        with patch.object(asyncio, "to_thread", AsyncMock(side_effect=lambda fn, *a: fn(*a))):
            with self.assertRaises(StopIteration) as done:
                call(request).send(None)
        return done.exception.value

    def scan(self, **kw):
        return self.node.framework_action({"action": "scan", "image": NAME, **kw})

    def confirm(self, **kw):
        return self.node.framework_action({"action": "import", "image": NAME, "targets": ["ink"], **kw})

    def test_independent_node_and_routes(self):
        n = self.node
        self.assertEqual(self.package.__version__, "3.6")
        self.assertEqual(self.package.WEB_DIRECTORY, "./web")
        self.assertEqual(list(self.package.NODE_CLASS_MAPPINGS), ["ImageMetaInspector"])
        inspector = self.package.NODE_CLASS_MAPPINGS["ImageMetaInspector"]
        self.assertEqual(inspector.RETURN_TYPES, ("IMAGE", "MASK") + ("STRING",) * 10)
        self.assertEqual(inspector.RETURN_NAMES, ("图像", "遮罩", "正向提示词", "负向提示词", "LoRA 串",
                         "LoRA 串(路径)", "LoRA 权重表", "采样参数", "分类", "报告", "缺失模型", "完整报告"))
        self.assertIn("image", inspector.INPUT_TYPES()["required"])
        result = inspector().inspect(NAME)
        report = n.build_report(NAME)
        keys = ("positive", "negative", "lora_tags", "lora_tags_path", "lora_rows", "settings_json",
                "category", "summary", "missing", "report_json")
        self.assertEqual(result["result"], ("pixels", "mask", *(report[k] for k in keys)))
        self.assertEqual(result["result"][2:4], ("paper boat", "blur"))
        n.register_routes()
        self.assertEqual(len(self.server.routes), 5)
        status, hello = self.route("hello")
        self.assertEqual((status, hello["data"]["version"]), (200, "3.6"))
        self.assertEqual(hello["data"]["outputs"], list(inspector.RETURN_NAMES))
        self.assertEqual(self.route("report", {"image": NAME})[1]["positive"], "paper boat")
        self.assertTrue(self.route("push", {"prompt": "test"})[1]["broadcast"])
        self.assertEqual(self.server.send_sync.call_args.args[0], "image_meta_inspector.push")
        self.http.assert_not_called()

    def test_routes_reject_cross_origin_and_remote_host(self):
        for headers in ({"Host": "example.invalid:8188"},
                        {"Origin": "http://example.invalid:8188"},
                        {"Origin": None},
                        {"Sec-Fetch-Site": "cross-site"},
                        {"Content-Type": "text/plain"},
                        {"X-Forwarded-For": "203.0.113.9"},
                        {"Forwarded": "for=203.0.113.9"},
                        {"X-Real-IP": "203.0.113.9"}):
            status, body = self.route("hello", headers=headers)
            self.assertEqual(status, 403)
            self.assertFalse(body["ok"])
        status, body = self.route("report", {"image": NAME}, headers={"Origin": "http://evil.invalid"})
        self.assertEqual(status, 403)
        # 真实 TCP 对端不是回环：伪造 Host/Origin 也拒绝
        call = self.server.routes["/image_meta_inspector/push"]
        request = SimpleNamespace(
            json=AsyncMock(return_value={"prompt": "test"}),
            headers={"Host": "127.0.0.1:8188", "Origin": "http://127.0.0.1:8188",
                     "Content-Type": "application/json"},
            method="POST", remote="203.0.113.9")
        with self.assertRaises(StopIteration) as done:
            call(request).send(None)
        self.assertEqual(done.exception.value[0], 403)
        # GET 探活无 Origin 允许（真实浏览器直接打开）
        self.assertTrue(self.node.request_allowed(SimpleNamespace(
            headers={"Host": "127.0.0.1:8188"}, method="GET", remote="127.0.0.1")))
        self.assertFalse(self.node.request_allowed(SimpleNamespace(
            headers={"Host": "127.0.0.1:8188", "Content-Type": "application/json"},
            method="POST", remote="127.0.0.1")))
        self.assertTrue(self.node.request_allowed(SimpleNamespace(
            headers={"Host": "127.0.0.1:8188", "Origin": "http://127.0.0.1:8188",
                     "Content-Type": "application/json"}, method="POST", remote="127.0.0.1")))

    def test_scan_confirm_contract(self):
        scan = self.scan(temporary=False, path="ignored", data_b64="ignored")
        self.assertEqual(self.sent[0][:2], ("POST", "/api/intake/scan"))
        first = self.sent[0][2]
        self.assertEqual(first, {"name": NAME, "temporary": True, "data_b64": base64.b64encode(self.raw).decode()})
        self.assertTrue(scan["temporary"])
        self.assertEqual(scan["content_id"], self.digest)
        self.assertEqual((scan["groups"], scan["loras"]), (1, 2))
        self.assertEqual(scan["sampler"]["seed_text"], "9007199254740997")
        self.assertEqual(scan["default_targets"], ["ink"])
        self.assertEqual(scan["last_targets"], ["ink"])
        self.assertEqual(self.node.pick_default_targets(scan["libraries"], ["none"]), ["notes"])
        self.assertNotIn("hidden", json.dumps(scan))
        self.assertNotIn("data_b64", scan)
        self.assertNotIn(first["data_b64"], repr(self.node._SCANS))
        result = self.confirm(content_id=scan["content_id"], tags=[" ink ", "ink", "水"], slug="boat",
                              path="ignored", data_b64="ignored", register_legacy=True)
        self.assertEqual(self.sent[-1][:2], ("POST", "/api/intake/import"))
        self.assertEqual(self.sent[-1][2], {"name": NAME, "data_b64": first["data_b64"], "targets": ["ink"],
                                            "tags": ["ink", "水"], "slug": "boat", "register_legacy": False})
        self.assertTrue(result["ok"] and result["indexed"] and result["duplicate"] and result["preview_ready"])
        self.assertEqual((result["asset_id"], result["legacy_status"]), (27, "disabled"))
        self.assertTrue(result["can_edit_tags"])
        self.assertFalse(result["tags_ready"])
        self.assertEqual(result["results"][0]["library_id"], "ink")
        self.assertNotIn("hidden-original", json.dumps(result))

    def test_legacy_panel_and_partial_success(self):
        status, data = self.route("framework", {"action": "scan", "image": NAME})
        self.assertEqual(status, 200)
        scan = data["data"]
        self.imported["results"].append({"target": "notes", "ok": False, "asset_id": 27,
                                        "indexed": True, "legacy_status": "failed", "error": "export_failed"})
        status, data = self.route("framework", {"action": "import", "image": scan["image"],
                                                "upload": scan["upload"], "targets": ["ink", "notes"]})
        self.assertEqual(status, 200)
        self.assertTrue(data["ok"])
        result = data["data"]
        self.assertFalse(result["ok"])
        self.assertTrue(result["indexed"])
        self.assertEqual(result["legacy_status"], "mixed")
        self.assertEqual(result["results"][1]["legacy_status"], "failed")
        self.assertNotIn("upload", self.sent[-1][2])
        self.assertNotIn("path", self.sent[-1][2])

    def test_legacy_image_or_upload_requires_unique_scan(self):
        with self.assertRaises(self.node.FrameworkError):
            self.confirm()
        scan = self.scan()
        self.assertTrue(self.confirm(targets="ink")['ok'])
        self.assertTrue(self.confirm(image="", upload=scan["upload"])["ok"])
        write_bytes(self.picture, png(99))
        self.scan()
        with self.assertRaises(self.node.FrameworkError):
            self.confirm()

    def test_changed_same_length_same_mtime_never_posts(self):
        scan = self.scan()
        stat = self.picture.stat()
        write_bytes(self.picture, png(11))
        self.assertEqual(stat.st_size, self.picture.stat().st_size)
        os.utime(self.picture, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        before = len(self.sent)
        for fields in ({"upload": scan["upload"]}, {"content_id": self.digest}, {},
                       {"content_id": self.digest, "upload": "other"}, {"content_id": "0" * 64},
                       {"image": "other.png", "content_id": self.digest}, {"base": "127.0.0.1:8296"}):
            with self.subTest(fields=fields), self.assertRaises(self.node.FrameworkError):
                self.confirm(**fields)
        self.assertEqual(len(self.sent), before)

    def test_expired_or_missing_scan(self):
        with self.assertRaises(self.node.FrameworkError):
            self.confirm(content_id=self.digest)
        self.http.assert_not_called()
        self.scan()
        with patch.object(self.node, "_SCAN_TTL", -1), self.assertRaises(self.node.FrameworkError):
            self.confirm(content_id=self.digest)
        self.assertNotIn("/api/intake/import", [row[1] for row in self.sent])

    def test_no_path_or_retry_and_no_old_upload(self):
        with patch.object(self.node, "FRAMEWORK_UPLOAD_LIMIT", 5), self.assertRaises(self.node.FrameworkError):
            self.scan()
        with self.assertRaises(self.node.InvalidImagePath):
            self.scan(image="../not-an-input.png")
        self.http.assert_not_called()
        for reply in ({"ok": False, "error": {"code": "bad_param"}}, {"upload": "old.png"},
                      {"content_id": "0" * 64}, {"content_id": self.digest, "upload": "old.png"}):
            self.http.reset_mock()
            self.http.side_effect = [io.BytesIO(json.dumps(reply).encode())]
            with self.assertRaises(self.node.FrameworkError):
                self.scan()
            self.http.assert_called_once()
            self.assertEqual(self.node._SCANS, {})

    def test_asset_and_tag_edit(self):
        action = self.node.framework_action
        item = action({"action": "asset", "asset_id": 27})
        self.assertEqual(item["tags"], ["old", "ink"])
        self.assertTrue(item["tags_ready"] and item["preview_ready"])
        self.assertNotIn("variants", item)
        for tags in (["old", "墨"], []):
            changed = action({"action": "tags", "asset_id": "27", "tags": tags})
            self.assertEqual(self.sent[-1], ("POST", "/api/intake/assets", {"action": "tags", "id": 27, "tags": tags}))
            self.assertTrue(changed["changed"])
            self.assertEqual(changed["tags"], tags)
        self.http.reset_mock()
        for tags in (None, "one", [""], [1], ["x" * 81], ["x"] * 65):
            with self.assertRaises(self.node.FrameworkError):
                action({"action": "tags", "asset_id": 27, "tags": tags})
        for key in (None, -1, True, 0, 2**63, "27&other=1"):
            with self.assertRaises(self.node.FrameworkError):
                action({"action": "asset", "asset_id": key})
        self.http.assert_not_called()

    def test_new_base_only(self):
        n = self.node
        os.environ.update(AGENT_BRIDGE_URL="http://127.0.0.1:8190", AGENT_BRIDGE_TOKEN="synthetic-only")
        with patch("builtins.open", side_effect=AssertionError("configuration read")):
            self.assertEqual(n.framework_token(), ("", "none"))
            self.assertEqual(n.framework_base(), BASE)
            os.environ[n.FRAMEWORK_URL_ENV] = "127.0.0.1:8296/"
            self.assertEqual(n.framework_base(), "http://127.0.0.1:8296")
            self.assertEqual(n.framework_base({"base": "http://127.0.0.1:8296/"}),
                             "http://127.0.0.1:8296")
            with self.assertRaises(n.FrameworkError):
                n.framework_base({"base": "https://example.invalid:8443/"})
            for base in ("localhost:8196", "http://localhost:8196", "localhost:8190",
                         "http://[::1]:08190", "file:///abc", "http://" + "u:p@localhost",
                         BASE + "/path", BASE + "?t=sample", BASE + "#fragment"):
                with self.assertRaises(n.FrameworkError):
                    n.framework_probe({"base": base})
        self.http.assert_not_called()

    def test_auth_is_request_only_and_errors_are_private(self):
        marker = "synthetic-only"
        data = self.scan(token=marker)
        self.assertEqual(data["auth"], "panel")
        self.assertNotIn(marker, repr(data) + repr(self.sent) + repr(self.node._SCANS))
        for call in self.http.call_args_list:
            req = call.args[0]
            self.assertEqual(req.get_header("Authorization"), "Bearer " + marker)
            self.assertNotIn(marker, req.full_url)
        self.node.framework_probe()
        self.assertFalse(self.http.call_args.args[0].has_header("Authorization"))
        for status in (401, 403, 302):
            self.http.reset_mock()
            detail = {"error": {"code": "test", "message": marker, "hint": marker}}
            self.http.side_effect = urllib.error.HTTPError(BASE, status, marker, {}, io.BytesIO(json.dumps(detail).encode()))
            result = self.node.framework_probe()
            self.assertNotIn(marker, repr(result))
            self.assertEqual(bool(result.get("needs_token")), status in (401, 403))
            self.http.assert_called_once()

    def test_offline_or_invalid_response_still_allows_local_report(self):
        for response in (urllib.error.URLError("offline"), TimeoutError(), io.BytesIO(b"not json")):
            self.http.side_effect = [response]
            self.assertFalse(self.node.framework_probe()["online"])
            self.assertEqual(self.node.build_report(NAME)["positive"], "paper boat")

    def test_mismatched_receipt(self):
        self.scan()
        self.imported["asset"]["sha256"] = "0" * 64
        with self.assertRaises(self.node.FrameworkError) as exc:
            self.confirm(content_id=self.digest)
        self.assertEqual(exc.exception.code, "asset_conflict")
        self.assertEqual(sum(path.endswith("/import") for _, path, _ in self.sent), 1)


if __name__ == "__main__":
    unittest.main()
