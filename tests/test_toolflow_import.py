"""Offline toolflow import tests. Run with the portable runtime, no ComfyUI needed."""
from __future__ import annotations

import copy
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "py"), str(ROOT / "plugins" / "toolflow")]

TEMP = tempfile.TemporaryDirectory()
unittest.addModuleCleanup(TEMP.cleanup)
HOME = Path(TEMP.name)
for _key in list(os.environ):
    if _key.startswith(("AGENT_BRIDGE_", "INTAKE_", "EXTRACTOR_")):
        del os.environ[_key]
os.environ.update(AGENT_BRIDGE_HOME=str(HOME), AGENT_BRIDGE_ROOT=str(HOME))

from agentbridge import registry  # noqa: E402
from agentbridge.output import CliError  # noqa: E402
from toolflow_core import api, importer, uiconvert  # noqa: E402
from toolflow_core.errors import E_BAD_PARAM, E_BLOCKED  # noqa: E402


INFO = {
    "CLIPTextEncode": {
        "input": {
            "required": {
                "text": ["STRING", {"multiline": True}],
                "clip": ["CLIP"],
            },
            "optional": {
                "note": ["STRING", {}],
            },
        }
    },
    "KSampler": {
        "input": {
            "required": {
                "model": ["MODEL"],
                "positive": ["CONDITIONING"],
                "negative": ["CONDITIONING"],
                "latent_image": ["LATENT"],
                "seed": ["INT", {"default": 0, "control_after_generate": True}],
                "steps": ["INT", {"default": 20}],
                "cfg": ["FLOAT", {"default": 7.0}],
                "sampler_name": [["euler", "dpmpp_2m"], {}],
                "scheduler": [["normal", "karras"], {}],
                "denoise": ["FLOAT", {"default": 1.0}],
            }
        }
    },
}


def ui_workflow(prompt: str = "a cat") -> dict:
    return {
        "nodes": [
            {
                "id": 1, "type": "CLIPTextEncode", "mode": 0, "title": "Positive",
                "inputs": [],
                "outputs": [{"name": "CONDITIONING", "type": "CONDITIONING", "links": [1]}],
                "widgets_values": [prompt],
            },
            {
                "id": 2, "type": "KSampler", "mode": 0, "title": "Sampler",
                "inputs": [
                    {"name": "positive", "type": "CONDITIONING", "link": 1},
                ],
                "outputs": [],
                "widgets_values": [0, "randomize", 20, 7.0, "euler", "normal", 1.0],
            },
            {"id": 3, "type": "Note", "mode": 0, "widgets_values": ["a note"]},
        ],
        "links": [[1, 1, 0, 2, 0, "CONDITIONING"]],
    }


def api_graph(prompt: str = "a cat") -> dict:
    return {
        "1": {"class_type": "CLIPTextEncode", "inputs": {"text": prompt, "clip": ["2", 0]}},
        "2": {
            "class_type": "KSampler",
            "inputs": {
                "positive": ["1", 0], "seed": 0, "steps": 20, "cfg": 7.0,
                "sampler_name": "euler", "scheduler": "normal", "denoise": 1.0,
            },
        },
    }


class FakeComfy:
    calls: list[list[str]] = []
    objects: dict = {}

    def __init__(self, timeout: float = 20.0):
        self.timeout = timeout

    def object_info_for(self, classes, *, refresh: bool = False):
        type(self).calls.append(list(classes))
        return {k: v for k, v in type(self).objects.items() if k in classes}

    def object_info(self):
        raise AssertionError("full /object_info must not be called")


class FakeCtx:
    def __init__(self, write: bool = True, local: bool = True):
        self._write = write
        self._local = local

    def can_write(self) -> bool:
        return self._write

    def is_loopback(self) -> bool:
        return self._local


class ToolflowImportTests(unittest.TestCase):
    def setUp(self):
        FakeComfy.calls = []
        FakeComfy.objects = copy.deepcopy(INFO)

    def route(self, method: str, path: str, ctx=None):
        handlers = api.routes(ctx or FakeCtx())
        return {(m, p): h for m, p, h in handlers}[method, path]

    def test_auto_id_handles_api_raw_suffix_and_reserved_names(self):
        self.assertFalse(registry.valid_id('foo.api'))
        self.assertFalse(registry.valid_id('foo.raw'))
        self.assertEqual(importer._suggested_id(filename='foo.api.json'), 'foo')
        self.assertEqual(importer._suggested_id(filename='my.raw.json'), 'my')
        self.assertEqual(importer._suggested_id(filename='my.api.flow.json'), 'my_api_flow')
        self.assertTrue(registry.valid_id(importer._suggested_id(filename='CON.json')))
        self.assertEqual(len(importer._read_text(text='x' * (9 * 1024 * 1024))), 9 * 1024 * 1024)

    def test_preview_ui_uses_per_class_object_info(self):
        with patch.object(importer, "ComfyClient", FakeComfy):
            res = importer.preview(
                text=json.dumps(ui_workflow(), ensure_ascii=False),
                filename="My Workflow!!.json",
            )
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["source_format"], "ui")
        self.assertEqual(res["suggested_id"], "My_Workflow")
        self.assertEqual(FakeComfy.calls, [["CLIPTextEncode", "KSampler"]])
        self.assertNotIn("Note", FakeComfy.calls[0])
        self.assertEqual(sorted(res["graph"]), ["1", "2"])
        self.assertEqual(res["analysis"]["prompts"]["positive"]["sources"][0]["text"], "a cat")

    def test_preview_api_uses_graph_classes_only(self):
        with patch.object(importer, "ComfyClient", FakeComfy):
            res = importer.preview(
                text=json.dumps(api_graph(), ensure_ascii=False),
                filename="API Flow.json",
            )
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["source_format"], "api")
        self.assertEqual(res["suggested_id"], "API_Flow")
        self.assertEqual(FakeComfy.calls, [["CLIPTextEncode", "KSampler"]])

    def test_offline_ui_still_blocked(self):
        class OfflineComfy:
            def __init__(self, timeout: float = 20.0):
                pass

            def object_info_for(self, classes, *, refresh: bool = False):
                return {}

        with patch.object(importer, "ComfyClient", OfflineComfy):
            with self.assertRaises(CliError) as err:
                importer.preview(text=json.dumps(ui_workflow(), ensure_ascii=False))
        self.assertEqual(err.exception.code, E_BLOCKED)

    def test_import_workflow_parses_and_converts_once(self):
        text = json.dumps(ui_workflow(), ensure_ascii=False)
        with patch.object(importer, "ComfyClient", FakeComfy), \
                patch.object(importer, "preview", side_effect=AssertionError("preview called")), \
                patch.object(uiconvert, "convert", wraps=uiconvert.convert) as convert, \
                patch.object(importer.workflow_store, "mutate") as mutate:
            res = importer.import_workflow(text=text, filename="Cat Trip.json")
        self.assertEqual(res["status"], "ok")
        self.assertFalse(res["applied"])
        self.assertEqual(res["id"], "Cat_Trip")
        self.assertEqual(res["source_format"], "ui")
        self.assertEqual(convert.call_count, 1)
        self.assertEqual(len(FakeComfy.calls), 1)
        mutate.assert_not_called()
        self.assertEqual(res["analysis"]["workflow"], "Cat_Trip")

    def test_auto_id_and_invalid_id(self):
        cases = {
            "My Cool Flow.json": "My_Cool_Flow",
            "../../CON.json": "wf_CON",
            "工作流.json": "工作流",
            "x" * 100 + ".json": "x" * 64,
        }
        text = json.dumps(api_graph(), ensure_ascii=False)
        with patch.object(importer, "ComfyClient", FakeComfy):
            for filename, expected in cases.items():
                with self.subTest(filename=filename):
                    res = importer.import_workflow(text=text, filename=filename)
                    self.assertEqual(res["id"], expected)
                    self.assertTrue(registry.valid_id(res["id"]))
                    self.assertLessEqual(len(res["id"]), 64)
        with patch.object(importer, "ComfyClient", FakeComfy):
            bad = importer.preview(text=text, filename="../odd.json")
            self.assertEqual(bad["suggested_id"], "odd")
            with self.assertRaises(CliError) as err:
                importer.import_workflow(text=text, wf_id="../bad")
        self.assertEqual(err.exception.code, E_BAD_PARAM)

        path_dir = Path(tempfile.mkdtemp(dir=HOME))
        path = path_dir / "Path Named.json"
        path.write_text(text, encoding="utf-8")
        before = path.read_bytes()
        with patch.object(importer, "ComfyClient", FakeComfy):
            by_path = importer.import_workflow(path=str(path))
            preview = importer.preview(path=str(path))
        self.assertEqual(by_path["id"], "Path_Named")
        self.assertEqual(preview["suggested_id"], "Path_Named")
        self.assertEqual(path.read_bytes(), before)

    def test_preview_reports_missing_classes(self):
        class PartialComfy(FakeComfy):
            objects = {"CLIPTextEncode": INFO["CLIPTextEncode"]}

        with patch.object(importer, "ComfyClient", PartialComfy):
            res = importer.preview(
                text=json.dumps(ui_workflow(), ensure_ascii=False),
                filename="Partial.json",
            )
        self.assertEqual(res["status"], "blocked")
        self.assertEqual(res["missing_classes"], ["KSampler"])
        self.assertIsNone(res["analysis"])
        self.assertIn("suggested_id", res)

    def test_api_import_and_analyze_accept_filename(self):
        text = json.dumps(ui_workflow(), ensure_ascii=False)
        with patch.object(importer, "ComfyClient", FakeComfy):
            imported = self.route("POST", "/api/toolflow/v1/import")(
                {}, {"text": text, "filename": "Web Upload.json", "apply": False},
            )
            analyzed = self.route("POST", "/api/toolflow/v1/analyze")(
                {}, {"text": text, "filename": "Web Upload.json"},
            )
        self.assertEqual(imported["id"], "Web_Upload")
        self.assertFalse(imported["applied"])
        self.assertEqual(analyzed["suggested_id"], "Web_Upload")

        status, _headers, body = self.route("POST", "/api/toolflow/v1/import")(
            {}, {"text": text, "id": "../bad"},
        )
        self.assertEqual(status, 400)
        self.assertEqual(json.loads(body.decode("utf-8"))["error"]["code"], E_BAD_PARAM)

    def test_uiconvert_structured_blocking_warnings(self):
        ui = ui_workflow()
        before = copy.deepcopy(ui)
        result = uiconvert.convert(ui, INFO, strict=True)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(ui, before)
        self.assertTrue(all(isinstance(w, str) for w in result["warnings"]))

        optional = {
            "nodes": [
                {
                    "id": 1, "type": "CLIPTextEncode", "mode": 0,
                    "inputs": [{"name": "note", "type": "STRING", "link": 99}],
                    "outputs": [], "widgets_values": ["hi"],
                }
            ],
            "links": [],
        }
        opt_res = uiconvert.convert(optional, INFO, strict=True)
        self.assertEqual(opt_res["status"], "ok")
        self.assertTrue(any("链路断开" in w for w in opt_res["warnings"]))

        required = copy.deepcopy(optional)
        required["nodes"][0]["inputs"] = [{"name": "clip", "type": "CLIP", "link": 99}]
        req_res = uiconvert.convert(required, INFO, strict=True)
        self.assertEqual(req_res["status"], "blocked")
        self.assertIsNone(req_res["graph"])

        missing = uiconvert.convert(
            {"nodes": [{"id": 1, "type": "MissingNode", "mode": 0}], "links": []},
            INFO, strict=True,
        )
        self.assertEqual(missing["status"], "blocked")
        self.assertEqual(missing["missing_classes"], ["MissingNode"])

    def test_import_apply_true_dedup_source_and_force(self):
        text = json.dumps(ui_workflow("first cat"), ensure_ascii=False)
        with patch.object(importer, "ComfyClient", FakeComfy):
            applied = importer.import_workflow(
                text=text, filename="Apply Flow.json", name="Apply Flow", apply=True,
            )
        self.assertEqual(applied["status"], "ok")
        self.assertTrue(applied["applied"])
        self.assertEqual(applied["id"], "Apply_Flow")
        spec_path = Path(applied["spec_file"])
        self.assertTrue(spec_path.is_file())
        self.assertTrue(Path(applied["api_file"]).is_file())
        src = spec_path.parent / "_src_Apply_Flow.ui.json"
        self.assertTrue(src.is_file())
        self.assertEqual(src.read_text(encoding="utf-8"), text)
        self.assertEqual(json.loads(Path(applied["api_file"]).read_text(encoding="utf-8"))["1"]["class_type"],
                         "CLIPTextEncode")

        FakeComfy.calls = []
        with patch.object(importer, "ComfyClient", FakeComfy):
            existing = importer.analyze_existing("Apply_Flow")
        self.assertEqual(existing["workflow"], "Apply_Flow")
        self.assertEqual(FakeComfy.calls, [["CLIPTextEncode", "KSampler"]])

        with patch.object(importer, "ComfyClient", FakeComfy):
            duplicate = importer.import_workflow(text=text, filename="Apply Flow.json")
        self.assertEqual(duplicate["status"], "duplicate")
        self.assertFalse(duplicate["applied"])
        self.assertEqual(duplicate["duplicate_of"]["id"], "Apply_Flow")
        self.assertEqual(duplicate["duplicate_of_id"], "Apply_Flow")
        self.assertEqual(duplicate["duplicate_reason"], "source")
        self.assertIn("Apply_Flow", duplicate["message"])
        self.assertIn("完全一致", duplicate["message"])

        with patch.object(importer, "ComfyClient", FakeComfy):
            allowed = importer.import_workflow(
                text=text, filename="Apply Flow.json", allow_duplicate=True,
            )
        self.assertEqual(allowed["status"], "ok")

        changed = json.dumps(ui_workflow("second cat"), ensure_ascii=False)
        with patch.object(importer, "ComfyClient", FakeComfy):
            with self.assertRaises(CliError):
                importer.import_workflow(
                    text=changed, wf_id="Apply_Flow", apply=True, force=False,
                )
            forced = importer.import_workflow(
                text=changed, wf_id="Apply_Flow", apply=True, force=True,
            )
        self.assertTrue(forced["applied"])
        self.assertEqual(forced["id"], "Apply_Flow")

    def test_remaps_only_on_copied_graph(self):
        graph = {
            "1": {
                "class_type": "CheckpointLoaderSimple",
                "inputs": {"ckpt_name": "old.safetensors"},
            }
        }
        analysis = {
            "assets": [{
                "kind": "checkpoint", "node": "1", "input": "ckpt_name",
                "value": "old.safetensors", "status": "remapped",
                "local_name": "new.safetensors",
            }],
            "lora": {"stacks": []},
            "prompts": {},
            "source": {"nodes": 1},
        }
        prep = {
            "status": "ok", "source_format": "api", "source_fingerprint": "fp",
            "suggested_id": "copy-check", "convert": None, "convert_raw": None,
            "analysis": analysis, "graph": graph,
        }
        holder = Path(tempfile.mkdtemp(dir=HOME))
        saved = {}

        def fake_mutate(wf_id, reason, *, mutate_spec=None, mutate_graph=None, **kwargs):
            spec_data = {}
            if mutate_spec:
                mutate_spec(spec_data)
            graph_data = {}
            if mutate_graph:
                mutate_graph(graph_data)
            saved.update(spec_data=spec_data, graph_data=graph_data)
            return {
                "spec_path": str(holder / f"{wf_id}.json"),
                "api_path": str(holder / f"{wf_id}.api.json"),
                "backup": None,
            }

        with patch.object(importer, "_prepare_preview_data", return_value=prep), \
                patch.object(importer, "_find_duplicate_workflow", return_value=None), \
                patch.object(importer.workflow_store, "mutate", side_effect=fake_mutate), \
                patch.object(importer.store, "write_analysis"):
            res = importer.import_workflow(
                text="{}", wf_id="copy-check", apply=True, force=True,
            )
        self.assertTrue(res["applied"])
        self.assertEqual(graph["1"]["inputs"]["ckpt_name"], "old.safetensors")
        self.assertEqual(saved["graph_data"]["1"]["inputs"]["ckpt_name"], "new.safetensors")

    def test_auto_id_nfc_unicode_and_collision_suffix(self):
        self.assertEqual(registry.auto_id("Cafe\u0301"), "Caf\u00e9")
        self.assertEqual(registry.auto_id("工作流"), "工作流")
        self.assertEqual(registry.auto_id("🎨"), "wf_imported")
        with patch.object(importer, "ComfyClient", FakeComfy):
            first = importer.import_workflow(
                text=json.dumps(ui_workflow("撞名一"), ensure_ascii=False),
                filename="撞名.json", apply=True,
            )
            preview = importer.preview(
                text=json.dumps(ui_workflow("撞名二"), ensure_ascii=False),
                filename="撞名.json",
            )
            second = importer.import_workflow(
                text=json.dumps(ui_workflow("撞名二"), ensure_ascii=False),
                filename="撞名.json", apply=True,
            )
        self.assertEqual(first["id"], "撞名")
        self.assertEqual(preview["suggested_id"], "撞名_2")
        self.assertEqual(second["id"], "撞名_2")

    def test_preview_keeps_conversion_warnings(self):
        ui = ui_workflow()
        ui["nodes"][0]["inputs"] = [{"name": "note", "type": "STRING", "link": 99}]
        with patch.object(importer, "ComfyClient", FakeComfy):
            res = importer.preview(text=json.dumps(ui, ensure_ascii=False), filename="Warn Flow.json")
        self.assertEqual(res["status"], "ok")
        self.assertTrue(any("链路断开" in w for w in (res.get("warnings") or [])))

    def test_power_lora_and_lora_manager_remap_preserve_clip(self):
        from toolflow_core import analyzer
        power = {"class_type": "Power Lora Loader (rgthree)", "inputs": {
            "lora_1": {"on": True, "lora": "old.safetensors", "strength": 0.8, "strengthTwo": 0.4}}}
        items = analyzer._parse_lora_items(power)
        self.assertEqual(
            [(i["name"], i["strength"], i["clip_strength"], i["active"]) for i in items],
            [("old.safetensors", 0.8, 0.4, True)],
        )
        graph = {"1": json.loads(json.dumps(power))}
        importer._apply_remaps(graph, {"lora": {"stacks": [{"node": "1", "format": "power", "items": [
            {"name": "old.safetensors", "status": "remapped", "local_name": "sub/new.safetensors"},
        ]}]}})
        self.assertEqual(graph["1"]["inputs"]["lora_1"]["lora"], "sub/new.safetensors")
        mgraph = {"1": {"class_type": "Lora Loader (LoraManager)", "inputs": {"text": "<lora:old:0.8:0.4>"}}}
        importer._apply_remaps(mgraph, {"lora": {"stacks": [{"node": "1", "format": "manager", "items": [
            {"name": "old", "strength": 0.8, "clip_strength": 0.4, "status": "remapped",
             "local_name": "sub/new.safetensors"},
        ]}]}})
        self.assertEqual(mgraph["1"]["inputs"]["text"], "<lora:sub/new.safetensors:0.8:0.4>")

    def test_atomic_replace_retries_and_exdev_copy(self):
        import errno
        import os as _os
        from agentbridge import workflow_store

        root = Path(tempfile.mkdtemp(dir=HOME))
        src, dst = root / "src.txt", root / "dst.txt"
        src.write_text("hello", encoding="utf-8")
        real = _os.replace
        calls = []

        def flaky(a, b):
            calls.append((Path(a), Path(b)))
            if len(calls) < 3:
                raise PermissionError(errno.EACCES, "locked")
            return real(a, b)

        with patch.object(workflow_store.os, "replace", side_effect=flaky):
            workflow_store._atomic_replace(src, dst)
        self.assertEqual(dst.read_text(encoding="utf-8"), "hello")
        self.assertFalse(src.exists())
        self.assertEqual(len(calls), 3)

        src2, dst2 = root / "src2.txt", root / "dst2.txt"
        src2.write_text("world", encoding="utf-8")

        def exdev(a, b):
            if Path(a) == src2 and Path(b) == dst2:
                raise OSError(errno.EXDEV, "cross-device")
            return real(a, b)

        with patch.object(workflow_store.os, "replace", side_effect=exdev):
            workflow_store._atomic_replace(src2, dst2)
        self.assertEqual(dst2.read_text(encoding="utf-8"), "world")
        self.assertFalse(src2.exists())
        self.assertEqual([p.name for p in root.iterdir() if ".copying" in p.name], [])


if __name__ == "__main__":
    unittest.main()
