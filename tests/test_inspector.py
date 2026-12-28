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
import time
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
        self.assertEqual(self.package.__version__, "3.7")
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
        self.assertEqual((status, hello["data"]["version"]), (200, "3.7"))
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

    def test_moss_layout_prompt_keeps_bbox(self):
        P = self.node.P
        layout = json.dumps({
            "summary": {"caption": "scene"},
            "items": [{"label": "character", "caption": "girl", "bbox": [-10, -20, 30, 40]}],
            "bbox_coord_space": "abs_centralized", "bbox_format": "yxyx",
        }, ensure_ascii=False, separators=(",", ":"))
        self.assertEqual(P._json_prompt_text(layout), layout)
        self.assertEqual(P._json_prompt_text('{"positive_full":"1girl, solo"}'), "1girl, solo")
        graph = {
            "1": {"class_type": "PrimitiveStringMultiline", "inputs": {"value": layout}},
            "2": {"class_type": "JoinStringMulti",
                  "inputs": {"inputcount": 2, "delimiter": " ", "string_1": "quality", "string_2": ["1", 0]}},
            "3": {"class_type": "CLIPTextEncode", "inputs": {"text": ["2", 0]}},
            "4": {"class_type": "KSampler", "inputs": {
                "model": ["3", 0], "positive": ["3", 0], "negative": ["3", 0],
                "seed": 1, "steps": 1, "cfg": 1.0, "sampler_name": "euler",
                "scheduler": "simple", "denoise": 1.0, "latent_image": ["3", 0]}},
        }
        report = P.parse_comfy_prompt(graph)
        self.assertIn('"bbox":[-10,-20,30,40]', report["positive"])
        self.assertIn('"bbox_format":"yxyx"', report["positive"])

    @staticmethod
    def _prompt_graph(ctype, inputs):
        return {
            "1": {"class_type": ctype, "inputs": inputs},
            "2": {"class_type": "CLIPTextEncode", "inputs": {"text": ["1", 0]}},
            "3": {"class_type": "KSampler", "inputs": {
                "model": ["2", 0], "positive": ["2", 0], "negative": ["2", 0],
                "seed": 1, "steps": 1, "cfg": 1.0, "sampler_name": "euler",
                "scheduler": "simple", "denoise": 1.0, "latent_image": ["2", 0]}},
        }

    def test_json_prompt_formats_and_roles(self):
        P = self.node.P
        layout = json.dumps({
            "summary": {"caption": "scene"},
            "items": [{"label": "character", "caption": "girl", "bbox": [-10, -20, 30, 40]}],
            "bbox_coord_space": "abs_centralized", "bbox_format": "yxyx",
        }, ensure_ascii=False, separators=(",", ":"))
        wrapped = json.dumps({"positive": "good prompt", "negative": "lowres, blurry"})
        self.assertEqual(P._json_prompt_text(wrapped, role="positive"), "good prompt")
        self.assertEqual(P._json_prompt_text(wrapped, role="negative"), "lowres, blurry")
        self.assertEqual(P._json_prompt_text(json.dumps({"positive": layout})), layout)
        # 旧版纯 caption 外壳仍展平；未知 JSON 与 bbox 行表原样保留，不静默丢
        self.assertEqual(P._json_prompt_text('{"summary":{"caption":"scene"},"items":[{"caption":"girl"}]}'),
                         "scene, girl")
        self.assertEqual(P._json_prompt_text('{"foo":[1,2]}'), '{"foo":[1,2]}')
        rows = '[{"id":"obj_1","bbox":[1,2,3,4],"desc":"cat"}]'
        self.assertEqual(P._json_prompt_text(rows), rows)
        # 未知 JSON 在 _strip_lora_tags 中同样原样保留（不剥 <lora:...>、不折叠空白）
        unknown_json = '{"foo":"a  b","x":"<lora:foo:1>"}'
        self.assertEqual(P._strip_lora_tags(unknown_json), unknown_json)
        self.assertEqual(P._strip_lora_tags("  " + unknown_json + "  "), unknown_json)
        # 端到端 analyze_metadata 不把未知 JSON 改写
        graph = self._prompt_graph("CLIPTextEncode", {"text": unknown_json})
        report = P.analyze_metadata({"prompt": json.dumps(graph)})
        self.assertEqual(report["positive"], unknown_json)

    def test_strip_lora_tags_deep_json_and_recursion_guard(self):
        P = self.node.P
        deep = "[" * 20000 + "]" * 20000
        self.assertEqual(P._strip_lora_tags(deep), deep)
        self.assertEqual(P._json_prompt_text(deep), deep)
        # 深层 JSON 提示词走 analyze_metadata 也不抛 RecursionError
        graph = self._prompt_graph("CLIPTextEncode", {"text": deep})
        report = P.analyze_metadata({"prompt": json.dumps(graph)})
        self.assertEqual(report["positive"], deep)

    def test_split_caption_rows_preserves_behavior_and_stays_linear(self):
        P = self.node.P
        caption = 'two cats [{"id":"a","bbox":[100,100,300,300],"desc":"cat [left]"}]'
        prompt, rows = P._split_caption_rows(caption)
        self.assertEqual(prompt, "two cats")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["id"], "a")
        self.assertEqual(rows[0]["desc"], "cat [left]")
        prompt, rows = P._split_caption_rows("a [b] subject, [not json]")
        self.assertEqual(prompt, "a [b] subject, [not json]")
        self.assertEqual(rows, [])
        # Flux3PromptBuilderKJ 的 import_caption 仍可走拆分并还原 bbox 行表
        flux_ins = {
            "width": 1024, "height": 1024, "prompt": "", "import_mode": "when empty",
            "import_caption": caption, "references": {}, "elements_data": "",
        }
        positive = P.parse_comfy_prompt(self._prompt_graph("Flux3PromptBuilderKJ", flux_ins))["positive"]
        self.assertTrue(positive.startswith("two cats "))
        restored = json.loads(positive[len("two cats "):])
        self.assertEqual(restored[0]["id"], "a")
        self.assertEqual(restored[0]["bbox"], [100, 100, 300, 300])
        # 大量 '[' 的输入在线性时间返回且不抛错（旧实现 O(n²) 反复 json.loads）
        hostile = "[" * 10000 + "]" * 10000
        started = time.perf_counter()
        prompt, rows = P._split_caption_rows(hostile)
        elapsed = time.perf_counter() - started
        self.assertIsInstance(rows, list)
        self.assertEqual(prompt, "")
        self.assertLess(elapsed, 0.8)
        # 所有后缀都非法时同样快速返回
        broken = "prompt " + "[" * 6000 + "x" + "]" * 6000
        started = time.perf_counter()
        prompt, rows = P._split_caption_rows(broken)
        broken_elapsed = time.perf_counter() - started
        self.assertEqual((prompt, rows), (broken, []))
        self.assertLess(broken_elapsed, 0.8)

    def test_moss_layout_nodes_reconstruct_bbox(self):
        P = self.node.P
        state = {"version": 1, "width": 1024, "height": 1024, "summary": "scene cap",
                 "summary_extra": {"canvas": "single"},
                 "items": [
                     {"id": "a", "label": "character", "caption": "girl",
                      "bbox": [100, 200, 300, 500], "tags": ["t1"]},
                     {"id": "b", "label": "text", "caption": "sign", "text": "HELLO",
                      "bbox": [0, 0, 100, 50]}]}
        report = P.parse_comfy_prompt(self._prompt_graph("MOSS_Layout_Editor",
                                                         {"layout_state": json.dumps(state)}))
        layout = json.loads(report["positive"])
        self.assertEqual((layout["bbox_coord_space"], layout["bbox_format"]), ("abs_centralized", "yxyx"))
        self.assertEqual(layout["items"][0]["bbox"], [-312, -412, -12, -212])
        self.assertEqual(layout["items"][1]["text"], "HELLO")
        self.assertEqual(layout["summary"], {"canvas": "single", "caption": "scene cap"})

        kj_ins = {
            "width": 1000, "height": 500, "prompt": "scene", "meta": "m1,m2", "canvas": "single",
            "output_format": "compact", "import_mode": "when empty", "import_json": "",
            "elements_data": json.dumps([
                {"x": 0.1, "y": 0.2, "w": 0.2, "h": 0.4, "type": "character", "desc": "hero", "tags": "a,b"},
                {"x": 0.5, "y": 0.5, "w": 0.1, "h": 0.1, "type": "obj", "desc": "cup"}]),
        }
        layout = json.loads(P.parse_comfy_prompt(self._prompt_graph("MossImagePromptBuilderKJ", kj_ins))["positive"])
        self.assertEqual([it["bbox"] for it in layout["items"]], [[-150, -400, 50, -200], [0, 0, 50, 100]])
        self.assertEqual([it["label"] for it in layout["items"]], ["character", "object"])
        self.assertEqual(layout["summary"], {"meta": ["m1", "m2"], "canvas": "single", "caption": "scene"})

        cbb = {"class_type": "CreateBoundingBoxes", "inputs": {
            "width": 1000, "height": 500,
            "editor_state": [
                {"x": 100, "y": 100, "width": 200, "height": 100,
                 "metadata": {"type": "obj", "desc": "cat", "palette": ["#ff0000"]}},
                {"x": 500, "y": 250, "width": 100, "height": 50,
                 "metadata": {"type": "text", "desc": "sign", "text": "HI"}}]}}
        graph = self._prompt_graph("MOSSImageLayoutPrompt", {
            "prompt": "two things", "element": ["9", 2], "width": 1000, "height": 500, "character_boxes": "1"})
        graph["9"] = cbb
        layout = json.loads(P.parse_comfy_prompt(graph)["positive"])
        self.assertEqual([it["label"] for it in layout["items"]], ["character", "text"])
        self.assertEqual(layout["items"][0]["bbox"], [-150, -400, -50, -200])
        self.assertEqual(layout["items"][1]["text"], "HI")

    def test_flux3_and_ideogram_layout_nodes(self):
        P = self.node.P
        cbb = {"class_type": "CreateBoundingBoxes", "inputs": {
            "width": 1000, "height": 500,
            "editor_state": [
                {"x": 100, "y": 100, "width": 200, "height": 100, "metadata": {"type": "obj", "desc": "cat"}},
                {"x": 500, "y": 250, "width": 100, "height": 50,
                 "metadata": {"type": "text", "desc": "sign", "text": "HI"}}]}}
        graph = self._prompt_graph("Flux3LayoutPrompt", {"prompt": "two things", "element": ["9", 2]})
        graph["9"] = cbb
        positive = P.parse_comfy_prompt(graph)["positive"]
        self.assertTrue(positive.startswith("two things "))
        rows = json.loads(positive[len("two things "):])
        self.assertEqual(rows[0], {"id": "obj_1", "bbox": [200, 100, 400, 300], "desc": "cat"})
        self.assertEqual(rows[1]["desc"], 'sign "HI"')

        flux_ins = {
            "width": 1024, "height": 1024, "prompt": "put <a> into <b>", "import_mode": "when empty",
            "import_caption": "", "references": {"ref_1": ["9", 0], "ref_2": None},
            "elements_data": json.dumps([
                {"id": "a", "view": 1, "x": 0.1, "y": 0.1, "w": 0.2, "h": 0.2, "desc": "cat"},
                {"id": "a", "view": 0, "x": 0.5, "y": 0.5, "w": 0.2, "h": 0.2, "desc": "cat in box"}]),
        }
        positive = P.parse_comfy_prompt(self._prompt_graph("Flux3PromptBuilderKJ", flux_ins))["positive"]
        rows = json.loads(positive.split(" ", 4)[-1])
        self.assertEqual(rows[0]["from"], "ref_image_0")
        self.assertEqual((rows[0]["src_bbox"], rows[0]["tgt_bbox"]), ([100, 100, 300, 300], [500, 500, 700, 700]))

        ideo_ins = {
            "width": 1024, "height": 1024, "high_level_description": "a poster", "background": "beach",
            "style": {"style": "none"}, "aesthetics": "", "lighting": "", "medium": "",
            "style_palette_data": "", "import_mode": "when empty", "import_json": "",
            "output_format": "compact", "coord_mode": "normalized", "bbox_order": "yx",
            "elements_data": json.dumps([
                {"x": 0.1, "y": 0.2, "w": 0.2, "h": 0.3, "type": "obj", "desc": "lighthouse",
                 "palette": ["#aabbcc"]},
                {"x": 0.5, "y": 0.5, "w": 0.2, "h": 0.1, "type": "text", "text": "SALE", "desc": "banner"}]),
        }
        caption = json.loads(P.parse_comfy_prompt(self._prompt_graph("Ideogram4PromptBuilderKJ", ideo_ins))["positive"])
        self.assertEqual(caption["high_level_description"], "a poster")
        elements = caption["compositional_deconstruction"]["elements"]
        self.assertEqual(elements[0]["bbox"], [200, 100, 500, 300])
        self.assertEqual(elements[0]["color_palette"], ["#AABBCC"])
        self.assertEqual(elements[1]["text"], "SALE")

        core_ins = {"high_level_description": "hi", "background": "bg",
                    "style": {"style": "art_style", "art_style": "ink"}, "aesthetics": "muted",
                    "lighting": "soft", "medium": "illustration", "color_palette": ["#112233"],
                    "element": [{"type": "obj", "bbox": [100, 200, 300, 400], "desc": "cat"}]}
        caption = json.loads(P.parse_comfy_prompt(self._prompt_graph("BuildJsonPromptIdeogram", core_ins))["positive"])
        self.assertEqual(caption["style_description"]["art_style"], "ink")
        self.assertEqual(caption["compositional_deconstruction"]["elements"][0]["bbox"], [100, 200, 300, 400])

    def test_custom_prompt_node_inputs(self):
        P = self.node.P
        self.assertEqual(P.parse_comfy_prompt(self._prompt_graph("DF_Text_Box", {"Text": "dragon in sky"}))["positive"],
                         "dragon in sky")
        graph = {
            "1": {"class_type": "PrimitiveStringMultiline", "inputs": {"value": "1girl, solo"}},
            "2": {"class_type": "PrimitiveStringMultiline", "inputs": {"value": "solo, red dress"}},
            "3": {"class_type": "AnimaV6PromptAssemble",
                  "inputs": {"main": ["1", 0], "supplement": ["2", 0], "mode": "合并去重"}},
            "4": {"class_type": "CLIPTextEncode", "inputs": {"text": ["3", 0]}},
            "5": {"class_type": "KSampler", "inputs": {
                "model": ["4", 0], "positive": ["4", 0], "negative": ["4", 0],
                "seed": 1, "steps": 1, "cfg": 1.0, "sampler_name": "euler",
                "scheduler": "simple", "denoise": 1.0, "latent_image": ["4", 0]}},
        }
        self.assertEqual(P.parse_comfy_prompt(graph)["positive"], "1girl, solo, red dress")

        graph = {
            "1": {"class_type": "PrimitiveStringMultiline", "inputs": {"value": "pos text"}},
            "2": {"class_type": "easy negative", "inputs": {"negative": "lowres, bad hands"}},
            "3": {"class_type": "CLIPTextEncode", "inputs": {"text": ["1", 0]}},
            "4": {"class_type": "CLIPTextEncode", "inputs": {"text": ["2", 0]}},
            "5": {"class_type": "KSampler", "inputs": {
                "model": ["1", 0], "positive": ["3", 0], "negative": ["4", 0],
                "seed": 1, "steps": 1, "cfg": 1.0, "sampler_name": "euler",
                "scheduler": "simple", "denoise": 1.0, "latent_image": ["1", 0]}},
        }
        report = P.parse_comfy_prompt(graph)
        self.assertEqual((report["positive"], report["negative"]), ("pos text", "lowres, bad hands"))

        self.assertEqual(P.parse_comfy_prompt(self._prompt_graph(
            "K2EditorialBuilder", {"k2ed_提示词": "K2 long prompt", "随机种子": 1}))["positive"], "K2 long prompt")

        composer = {"text_1": "red dress", "text_2": "smile", "text_in_opt": "extra", "active": True}
        positive = P.parse_comfy_prompt(self._prompt_graph("promptComposerTextMultiple", composer))["positive"]
        self.assertTrue(all(part in positive for part in ("red dress", "smile", "extra")))

        state = {"version": 1, "width": 1024, "height": 1024, "summary": "scene",
                 "items": [{"label": "object", "caption": "cup", "bbox": [100, 100, 200, 200]}]}
        graph = self._prompt_graph("LLM_Prompt_Formatter",
                                   {"user_text": "make it pretty", "layout": ["9", 0]})
        graph["9"] = {"class_type": "MOSS_Layout_Editor", "inputs": {"layout_state": json.dumps(state)}}
        positive = P.parse_comfy_prompt(graph)["positive"]
        self.assertIn("make it pretty", positive)
        self.assertIn('"bbox":[-412,-412,-312,-312]', positive)

        join_graph = {
            "1": {"class_type": "PrimitiveStringMultiline", "inputs": {"value": "a cat"}},
            "2": {"class_type": "PrimitiveStringMultiline",
                  "inputs": {"value": '[{"id":"obj_1","bbox":[1,2,3,4],"desc":"cat"}]'}},
            "3": {"class_type": "JoinStringMulti",
                  "inputs": {"inputcount": 2, "delimiter": " ", "return_list": False,
                             "string_1": ["1", 0], "string_2": ["2", 0]}},
            "4": {"class_type": "CLIPTextEncode", "inputs": {"text": ["3", 0]}},
            "5": {"class_type": "KSampler", "inputs": {
                "model": ["4", 0], "positive": ["4", 0], "negative": ["4", 0],
                "seed": 1, "steps": 1, "cfg": 1.0, "sampler_name": "euler",
                "scheduler": "simple", "denoise": 1.0, "latent_image": ["4", 0]}},
        }
        self.assertIn('"bbox":[1,2,3,4]', P.parse_comfy_prompt(join_graph)["positive"])

    def test_zml_chinese_model_key_and_lora_loader_data(self):
        P = self.node.P
        layout = json.dumps({
            "summary": {"caption": "scene"},
            "items": [{"label": "character", "caption": "girl", "bbox": [-10, -20, 30, 40]}],
            "bbox_coord_space": "abs_centralized", "bbox_format": "yxyx",
        }, ensure_ascii=False, separators=(",", ":"))
        entries = {"entries": [
            {"item_type": "folder", "name": "画风"},
            {"item_type": "lora", "lora_name": "Moss/画风/a.safetensors",
             "weight": 0.4, "clip_weight": 0.45, "enabled": True},
            {"item_type": "lora", "lora_name": "Moss/画风/off.safetensors",
             "weight": 1, "clip_weight": 1, "enabled": False},
            {"item_type": "lora", "lora_name": "Moss/工具/b.safetensors",
             "weight": -2, "clip_weight": -1, "enabled": True},
        ]}
        graph = {
            "183": {"class_type": "UNETLoader", "inputs": {
                "unet_name": "moss_image_heal_bf16.safetensors", "weight_dtype": "default"}},
            "185": {"class_type": "CLIPLoader", "inputs": {
                "clip_name": "qwen.safetensors", "type": "moss_image", "device": "default"}},
            "186": {"class_type": "ZmlPowerLoraLoader", "inputs": {
                "lora_loader_data": json.dumps(entries, ensure_ascii=False),
                "model": ["183", 0], "clip": ["185", 0]}},
            "254": {"class_type": "ZmlLoraLoaderModelOnly", "inputs": {
                "lora_名称": "Moss/工具/单lora.safetensors", "模型_强度": 0.7, "模型": ["186", 0]}},
            "187": {"class_type": "promptComposerTextMultiple", "inputs": {
                "text_1": "", "text_2": "", "text_3": layout, "weight_1": 1.0, "active": True}},
            "190": {"class_type": "CLIPTextEncode", "inputs": {"text": ["187", 0], "clip": ["185", 0]}},
            "191": {"class_type": "CLIPTextEncode", "inputs": {"text": "blur", "clip": ["185", 0]}},
            "194": {"class_type": "KSampler", "inputs": {
                "seed": 7, "steps": 35, "cfg": 4.0, "sampler_name": "euler",
                "scheduler": "sgm_uniform", "denoise": 1.0, "model": ["254", 0],
                "positive": ["190", 0], "negative": ["191", 0], "latent_image": ["211", 0]}},
            "211": {"class_type": "EmptyLatentImage", "inputs": {
                "width": 64, "height": 64, "batch_size": 1}},
        }
        report = P.parse_comfy_prompt(graph)
        self.assertEqual(report["positive"], layout)
        self.assertEqual(report["models"], ["moss_image_heal_bf16.safetensors"])
        by_name = {l["name"]: (l["model_weight"], l["clip_weight"]) for l in report["loras"]}
        self.assertEqual(by_name, {
            "Moss/画风/a.safetensors": (0.4, 0.45),
            "Moss/工具/b.safetensors": (-2.0, -1.0),
            "Moss/工具/单lora.safetensors": (0.7, 0.7),
        })
        names = [l["name"] for l in report["loras"]]
        self.assertEqual(len(names), 3)
        self.assertEqual(len(names), len(set(names)))
        zml_single = next(l for l in report["loras"]
                          if l["name"] == "Moss/工具/单lora.safetensors")
        self.assertEqual(zml_single["origin"], "zml_lora_model_only")
        self.assertFalse(report.get("other_loras"))

    def test_workflow_named_widgets_and_classification(self):
        P = self.node.P
        layout = json.dumps({
            "summary": {"caption": "cap"},
            "items": [{"label": "object", "caption": "cup", "bbox": [-10, -20, 30, 40]}],
            "bbox_coord_space": "abs_centralized", "bbox_format": "yxyx",
        }, ensure_ascii=False, separators=(",", ":"))
        workflow = {"nodes": [
            {"id": 1, "type": "PrimitiveStringMultiline", "mode": 0,
             "widgets_values": [layout], "widgets_values_named": {"value": layout}, "inputs": []},
            {"id": 2, "type": "CLIPTextEncode", "mode": 0,
             "widgets_values": [""], "widgets_values_named": {"text": ""},
             "inputs": [{"name": "text", "link": 1, "type": "STRING"}]},
            {"id": 3, "type": "KSampler", "mode": 0,
             "widgets_values": [1, "fixed", 8, 1.0, "euler", "simple", 1.0],
             "widgets_values_named": {"seed": 1, "steps": 8, "cfg": 1.0,
                                      "sampler_name": "euler", "scheduler": "simple", "denoise": 1.0},
             "inputs": [{"name": "positive", "link": 2, "type": "CONDITIONING"},
                        {"name": "negative", "link": 2, "type": "CONDITIONING"},
                        {"name": "model", "link": 3, "type": "MODEL"},
                        {"name": "latent_image", "link": 2, "type": "LATENT"}]},
            {"id": 4, "type": "UNETLoader", "mode": 0,
             "widgets_values": ["moss_image_sft_int8_convrot.safetensors", "default"],
             "widgets_values_named": {"unet_name": "moss_image_sft_int8_convrot.safetensors",
                                      "weight_dtype": "default"}, "inputs": []},
            {"id": 5, "type": "CLIPLoader", "mode": 0,
             "widgets_values": ["qwen3.5_9b_int8_convrot.safetensors", "moss_image", "default"],
             "widgets_values_named": {"clip_name": "qwen3.5_9b_int8_convrot.safetensors",
                                      "type": "moss_image", "device": "default"}, "inputs": []},
        ], "links": [[1, 1, 0, 2, 0, "STRING"], [2, 2, 0, 3, 0, "CONDITIONING"],
                    [3, 4, 0, 3, 0, "MODEL"]]}
        report = P.analyze_metadata({"workflow": json.dumps(workflow)}, size=(1024, 1024))
        self.assertEqual(report["source"], "comfy-workflow")
        self.assertIn('"bbox":[-10,-20,30,40]', report["positive"])
        self.assertEqual(report["base_model"], "moss_image_sft_int8_convrot.safetensors")
        self.assertEqual(report["family"], "MOSS-Image")
        self.assertEqual(P.category_line(report), "ComfyUI 工作流 · 方图 1024×1024 · MOSS-Image · 无 LoRA · 1 段采样")

        state = {"version": 1, "width": 1024, "height": 1024, "summary": "cap",
                 "items": [{"label": "object", "caption": "cup", "bbox": [100, 100, 300, 300]}]}
        layout_state = json.dumps(state)
        workflow = {"nodes": [
            {"id": 1, "type": "MOSS_Layout_Editor", "mode": 0,
             "widgets_values": [layout_state, ""], "widgets_values_named": {"layout_state": layout_state},
             "inputs": []},
        ], "links": []}
        parsed = P.parse_comfy_workflow(workflow)
        self.assertIn('"bbox_coord_space":"abs_centralized"', parsed["positive"])
        self.assertIn('"bbox":[-412,-412,-212,-212]', parsed["positive"])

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
