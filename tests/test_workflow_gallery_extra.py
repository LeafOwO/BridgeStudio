"""工作流整理元数据/依赖清单（K-15）与图库差异/批量文件操作（K-16）。"""
from __future__ import annotations

import base64
import contextlib
import importlib
import io
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "tools")]
import source_release  # noqa: E402

TEMP = tempfile.TemporaryDirectory(dir=ROOT / "tests")
unittest.addModuleCleanup(TEMP.cleanup)
WORK = Path(TEMP.name)
APP = WORK / "app"
HOME = WORK / "home"
HOME.mkdir()
for _name, _data in source_release.collect().items():
    _out = APP / _name
    _out.parent.mkdir(parents=True, exist_ok=True)
    _out.write_bytes(_data)
for _key in list(os.environ):
    if _key.startswith(("AGENT_BRIDGE_", "INTAKE_", "EXTRACTOR_", "TAG_LIBRARY_", "PREVIZ_")):
        del os.environ[_key]
os.environ.update(AGENT_BRIDGE_HOME=str(HOME), AGENT_BRIDGE_ROOT=str(APP))
sys.path[:0] = [str(APP / "py"), str(APP / "web")]

from agentbridge import config, plugins, registry  # noqa: E402
from agentbridge.output import CliError  # noqa: E402

PNG_1x1 = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==")


def _route(ctx, method, path):
    for m, p, fn in ctx._routes:
        if m == method and p == path:
            return fn
    raise AssertionError(f"missing route {method} {path}")


class WorkflowMetaTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with contextlib.redirect_stderr(io.StringIO()):
            plugins.discover(refresh=True)
        cls.ctx = next(c for c in plugins.discover() if c.plugin_id == "workflow")
        cls.meta = importlib.import_module("agentbridge_plugin_workflow.meta")
        cls.wf = sorted(registry.load_all())[0]

    def setUp(self):
        meta_path = config.state_dir("workflows") / "meta.json"
        if meta_path.exists():
            meta_path.unlink()

    def test_meta_validation_persistence_and_corrupt_fallback(self):
        res = self.meta.update_meta(self.wf, {"favorite": True, "tags": ["写实", "测试", "写实"], "note": "备注", "cover": "covers/a.png", "order": 5})
        self.assertTrue(res["meta"]["favorite"])
        self.assertEqual(res["meta"]["tags"], ["写实", "测试"])
        loaded = self.meta.list_meta()
        self.assertEqual(loaded[self.wf]["note"], "备注")
        for bad in ({"unknown": 1}, {"favorite": "yes"}, {"tags": ["a"] * 21}, {"tags": ["x" * 30]}, {"note": 3}, {"order": -1}):
            with self.subTest(bad=bad), self.assertRaises(CliError):
                self.meta.update_meta(self.wf, bad)
        with self.assertRaises(CliError):
            self.meta.update_meta("missing-workflow", {"favorite": True})
        # 清空字段后元数据项可移除
        res = self.meta.update_meta(self.wf, {"favorite": False, "tags": [], "note": "", "cover": "", "order": 5})
        self.assertNotIn("favorite", res["meta"])
        self.assertNotIn("tags", res["meta"])
        # 损坏文件改名隔离并回退为空表
        meta_file = config.state_dir("workflows") / "meta.json"
        meta_file.write_text("{broken", encoding="utf-8")
        self.assertEqual(self.meta.list_meta(), {})
        quarantined = list(meta_file.parent.glob("meta.json.corrupt-*"))
        self.assertTrue(quarantined)

    def test_dependencies_and_routes_auth(self):
        dep = self.meta.analyze_dependencies(self.wf)
        self.assertEqual(dep["workflow"], self.wf)
        self.assertGreaterEqual(dep["node_count"], 1)
        self.assertIn("classes", dep)
        self.assertIn("models", dep)
        text = self.meta.format_dependencies(dep)
        self.assertIn("节点类名", text)
        # 模型/LoRA 分类
        self.assertEqual(self.meta._classify_model("ckpt_name", "model.safetensors"), "checkpoints")
        self.assertEqual(self.meta._classify_model("lora_name", "style.safetensors"), "loras")
        self.assertEqual(self.meta._classify_model("vae_name", "vae.pt"), "vae")
        self.assertEqual(self.meta._classify_model("control_net_name", "c.safetensors"), "controlnet")
        get_meta = _route(self.ctx, "GET", "/api/workflow/meta")
        post_meta = _route(self.ctx, "POST", "/api/workflow/meta")
        get_deps = _route(self.ctx, "GET", "/api/workflow/dependencies")
        trash = _route(self.ctx, "POST", "/api/workflow/trash")
        with plugins.request_context("viewer", "127.0.0.1"):
            with self.assertRaises(CliError) as ex:
                post_meta({}, {"workflow": self.wf, "changes": {"favorite": True}})
            self.assertEqual(ex.exception.code, "forbidden")
        with plugins.request_context("admin", "127.0.0.1"):
            out = plugins.call_route(get_meta, {"id": [self.wf]})
            self.assertEqual(out["workflow"], self.wf)
            saved = plugins.call_route(post_meta, {}, {"workflow": self.wf, "changes": {"favorite": True}})
            self.assertTrue(saved["meta"]["favorite"])
            deps = plugins.call_route(get_deps, {"id": [self.wf]})
            self.assertIn("text", deps)
            with self.assertRaises(CliError):
                plugins.call_route(trash, {}, {"id": self.wf})
            builtin = next((w for w in registry.load_all().values() if w.get("_source") == "builtin"), None)
            if builtin is not None:
                with self.assertRaises(CliError) as ex:
                    plugins.call_route(trash, {}, {"id": builtin["id"], "confirm": True})
                self.assertIn(ex.exception.code, ("forbidden", "bad_param"))


class GalleryExtraTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with contextlib.redirect_stderr(io.StringIO()):
            plugins.discover(refresh=True)
        cls.ctx = next(c for c in plugins.discover() if c.plugin_id == "gallery")
        cls.extra = importlib.import_module("agentbridge_plugin_gallery.extra")
        cls.folders = importlib.import_module("agentbridge_plugin_gallery.folders")
        cls.web_api = importlib.import_module("agentbridge_plugin_gallery.web_api")
        cls.out = WORK / "output"
        cls.out.mkdir()
        config.update(lambda c: c.__setitem__("output_dir", str(cls.out)))
        config.update(lambda c: c.__setitem__("comfy_dir", str(WORK / "comfy-unused")))
        cls.scope = cls.web_api.output_scope(cls.out)

    def _make(self, rel, data=PNG_1x1):
        path = self.out / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def _ref(self, rel):
        path = self.out / rel
        return {"scope": self.scope, "relative": rel, "version": self.folders.version_for(os.stat(path))}

    def test_diff_only_parsed_fields(self):
        a = {"scope": self.scope, "relative": "a.png", "version": "1"}
        b = {"scope": self.scope, "relative": "b.png", "version": "2"}
        da = {"source": "comfyui", "positive": "cat", "negative": "", "manual": {},
              "auto": {"source": "comfyui", "model": "m1.safetensors", "settings": {"steps": 20, "cfg": 7},
                       "loras": [{"name": "l1", "model_weight": 0.8, "clip_weight": 0.8}]}}
        db = {"source": "comfyui", "positive": "dog", "negative": "", "manual": {},
              "auto": {"source": "comfyui", "model": "m1.safetensors", "settings": {"steps": 28, "cfg": 7},
                       "loras": [{"name": "l2", "model_weight": 1.0, "clip_weight": 1.0}]}}
        with patch.object(self.extra.shelf, "detail", side_effect=[da, db]):
            res = self.extra.diff_items(a, b)
        by_key = {f["key"]: f for f in res["fields"]}
        self.assertTrue(by_key["positive"]["changed"])
        self.assertFalse(by_key["model"]["changed"])
        self.assertTrue(by_key["settings.steps"]["changed"])
        self.assertFalse(by_key["settings.cfg"]["changed"])
        self.assertTrue(by_key["loras"]["changed"])
        self.assertNotIn("negative", by_key)  # 两边都空白的已解析字段不展示
        self.assertEqual(res["changed"], 3)
        with self.assertRaises(CliError):
            self.extra.diff_items({"scope": self.scope, "relative": "x.png"}, b)

    def test_batch_move_copy_rename_and_rejections(self):
        self._make("a.png")
        self._make("b.png")
        with self.assertRaises(CliError):
            self.extra.batch_files({"action": "move", "items": [self._ref("a.png")], "target_rel": "x"})
        res = self.extra.batch_files({"action": "copy", "items": [self._ref("a.png")], "target_rel": "copied", "confirm": True})
        self.assertEqual((res["success"], res["failed"]), (1, 0))
        self.assertTrue((self.out / "copied" / "a.png").is_file())
        self.assertTrue((self.out / "a.png").is_file())
        # 同名目标拒绝覆盖
        dup = self.extra.batch_files({"action": "copy", "items": [self._ref("a.png")], "target_rel": "copied", "confirm": True})
        self.assertEqual(dup["failed"], 1)
        self.assertEqual(dup["results"][0]["code"], "file_exists")
        # 移动后重命名
        moved = self.extra.batch_files({"action": "move", "items": [self._ref("b.png")], "target_rel": "moved", "confirm": True})
        self.assertEqual(moved["success"], 1)
        self.assertFalse((self.out / "b.png").exists())
        renamed = self.extra.batch_files({"action": "rename", "items": [self._ref("moved/b.png")], "new_name": "c.png", "confirm": True})
        self.assertEqual(renamed["success"], 1)
        self.assertTrue((self.out / "moved" / "c.png").is_file())
        self.assertFalse((self.out / "moved" / "b.png").exists())
        # 扩展名不变、越界目标、非 admin
        with self.assertRaises(CliError):
            self.extra.batch_files({"action": "rename", "items": [self._ref("moved/c.png")], "new_name": "c.txt", "confirm": True})
        with self.assertRaises(CliError):
            self.extra.batch_files({"action": "move", "items": [self._ref("a.png")], "target_rel": "../evil", "confirm": True})
        with self.assertRaises(CliError):
            self.extra.batch_files({"action": "move", "items": [self._ref("a.png")], "target_rel": "ok", "confirm": False})
        # 版本不符在逐项结果里拒绝且不移动文件
        bad_ver = self.extra.batch_files({"action": "move", "items": [{"scope": self.scope, "relative": "a.png", "version": "bad"}], "target_rel": "ok", "confirm": True})
        self.assertEqual(bad_ver["failed"], 1)
        self.assertFalse((self.out / "ok" / "a.png").exists())
        # 路由权限：仅本机管理员
        files_route = _route(self.ctx, "POST", "/api/gallery/files")
        with plugins.request_context("viewer", "127.0.0.1"):
            with self.assertRaises(CliError) as ex:
                files_route({}, {"action": "copy", "confirm": True, "items": [], "target_rel": "x"})
            self.assertEqual(ex.exception.code, "forbidden")
        with plugins.request_context("admin", "127.0.0.1"):
            out = files_route({}, {"action": "copy", "items": [self._ref("a.png")], "target_rel": "via-route", "confirm": True})
            self.assertEqual(out["success"], 1)


if __name__ == "__main__":
    unittest.main()
