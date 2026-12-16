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
    if _key.startswith(("AGENT_BRIDGE_", "INTAKE_", "EXTRACTOR_", "TAG_LIBRARY_", "PREVIZ_")):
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

    def _subgraph_ui(self):
        sid = "11111111-2222-3333-4444-555555555555"
        return {
            "nodes": [
                {
                    "id": 1, "type": sid, "mode": 0,
                    "inputs": [
                        {"name": "text", "type": "STRING", "link": 2},
                        {"name": "seed", "type": "INT", "link": None},
                    ],
                    "outputs": [{"name": "out", "type": "*", "links": [3]}],
                    "widgets_values": ["ignored", 123],
                    "widgets_values_named": {"text": "ignored", "seed": 123},
                },
                {
                    "id": 2, "type": "CLIPTextEncode", "mode": 0, "inputs": [],
                    "outputs": [{"name": "CONDITIONING", "type": "CONDITIONING", "links": [2]}],
                    "widgets_values": ["hello"],
                },
                {
                    "id": 3, "type": "KSampler", "mode": 0,
                    "inputs": [{"name": "positive", "type": "CONDITIONING", "link": 3}],
                    "outputs": [],
                    "widgets_values": [0, "randomize", 20, 7.0, "euler", "normal", 1.0],
                },
            ],
            "links": [
                {"id": 2, "origin_id": 2, "origin_slot": 0, "target_id": 1, "target_slot": 0, "type": "STRING"},
                {"id": 3, "origin_id": 1, "origin_slot": 0, "target_id": 3, "target_slot": 0, "type": "*"},
            ],
            "definitions": {"subgraphs": [{
                "id": sid, "name": "Sub",
                "inputNode": {"id": -10}, "outputNode": {"id": -20},
                "inputs": [
                    {"id": "i0", "name": "text", "type": "STRING", "linkIds": [101]},
                    {"id": "i1", "name": "seed", "type": "INT", "linkIds": [104]},
                ],
                "outputs": [{"id": "o0", "name": "out", "type": "*", "linkIds": [103]}],
                "nodes": [
                    {
                        "id": 10, "type": "KSampler", "mode": 0,
                        "inputs": [
                            {"name": "positive", "type": "CONDITIONING", "link": 102},
                            {"name": "seed", "type": "INT", "link": 104, "widget": {"name": "seed"}},
                        ],
                        "outputs": [{"name": "OUT", "type": "*", "links": [103]}],
                        "widgets_values": [0, "randomize", 20, 7.0, "euler", "normal", 1.0],
                    },
                    {
                        "id": 11, "type": "CLIPTextEncode", "mode": 0,
                        "inputs": [{"name": "text", "type": "STRING", "link": 101, "widget": {"name": "text"}}],
                        "outputs": [{"name": "CONDITIONING", "type": "CONDITIONING", "links": [102]}],
                        "widgets_values": ["default"],
                    },
                ],
                "links": [
                    {"id": 101, "origin_id": -10, "origin_slot": 0, "target_id": 11, "target_slot": 0, "type": "STRING"},
                    {"id": 102, "origin_id": 11, "origin_slot": 0, "target_id": 10, "target_slot": 0, "type": "CONDITIONING"},
                    {"id": 103, "origin_id": 10, "origin_slot": 0, "target_id": -20, "target_slot": 0, "type": "*"},
                    {"id": 104, "origin_id": -10, "origin_slot": 1, "target_id": 10, "target_slot": 1, "type": "INT"},
                ],
            }]},
        }

    def test_uiconvert_flattens_subgraph_links_and_widget_constants(self):
        ui = self._subgraph_ui()
        before = copy.deepcopy(ui)
        result = uiconvert.convert(ui, INFO, strict=True)
        self.assertEqual(ui, before)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["stats"]["subgraphs"], 1)
        self.assertEqual(result["warnings"], [])
        graph = result["graph"]
        self.assertEqual(set(graph), {"2", "3", "4", "5"})
        self.assertEqual(graph["2"]["inputs"]["text"], "hello")
        self.assertEqual(graph["5"]["inputs"]["text"], ["2", 0])
        self.assertEqual(graph["4"]["inputs"]["positive"], ["5", 0])
        self.assertEqual(graph["4"]["inputs"]["seed"], 123)
        self.assertEqual(graph["3"]["inputs"]["positive"], ["4", 0])
        self.assertEqual(importer._ui_classes(ui), ["CLIPTextEncode", "KSampler"])
        flat = uiconvert.flatten(ui)
        by_id = {node["id"]: node for node in flat["nodes"]}
        for link in flat["links"]:
            origin = by_id[link["origin_id"]]
            slots = origin.get("outputs") or []
            self.assertIn(link["id"], slots[link["origin_slot"]]["links"])
        for link in flat["links"]:
            right = by_id[link["target_id"]]["inputs"][link["target_slot"]]
            self.assertEqual(right["link"], link["id"])

    def test_uiconvert_subgraph_widget_mapping_without_socket_guess(self):
        ui = self._subgraph_ui()
        definition = ui["definitions"]["subgraphs"][0]
        # 接口 0 是 promoted socket（目标槽没有 widget 元数据），接口 1 是 widget。
        definition["nodes"][1]["inputs"][0].pop("widget", None)
        instance = ui["nodes"][0]
        instance["inputs"][0]["link"] = None
        instance.pop("widgets_values_named", None)
        instance["widgets_values"] = [777]
        result = uiconvert.convert(ui, INFO, strict=False)
        graph = result["graph"]
        self.assertEqual(graph["4"]["inputs"]["seed"], 777)
        self.assertEqual(graph["5"]["inputs"]["text"], "default")
        self.assertNotEqual(graph["5"]["inputs"]["text"], 777)

    def test_uiconvert_muted_subgraph_scope_overrides_inner_bypass(self):
        ui = self._subgraph_ui()
        ui["nodes"][0]["mode"] = 2            # 外层实例 muted
        ui["definitions"]["subgraphs"][0]["nodes"][0]["mode"] = 4  # 内部 KSampler bypass
        flat = uiconvert.flatten(ui)
        internal = [n for n in flat["nodes"] if n["id"] in (4, 5)]
        self.assertTrue(internal and all(n["mode"] == 2 for n in internal))
        result = uiconvert.convert(ui, INFO, strict=False)
        graph = result["graph"]
        self.assertNotIn("positive", graph["3"]["inputs"])
        self.assertTrue(any("必填输入 positive 链路断开" in w for w in result["warnings"]))
        self.assertFalse(any(node["type"] == "PrimitiveNode" and node.get("mode") != 2
                             for node in flat["nodes"]))

    def test_preview_flattens_subgraph_object_info_classes(self):
        ui = self._subgraph_ui()
        with patch.object(importer, "ComfyClient", FakeComfy):
            res = importer.preview(text=json.dumps(ui, ensure_ascii=False), filename="Sub Flow.json")
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["source_format"], "ui")
        self.assertEqual(res["convert"]["subgraphs"], 1)
        self.assertEqual(FakeComfy.calls, [["CLIPTextEncode", "KSampler"]])
        self.assertEqual(set(res["graph"]), {"2", "3", "4", "5"})

    def test_uiconvert_context_base_ctx_muted_and_widget_values(self):
        # 真实 rgthree Context 级联输入叫 base_ctx；muted 上游不向下游传递字段。
        ui = {
            "nodes": [
                {"id": 1, "type": "CLIPTextEncode", "mode": 0, "inputs": [],
                 "outputs": [{"name": "CONDITIONING", "type": "CONDITIONING", "links": [2]}],
                 "widgets_values": ["cat"]},
                {"id": 3, "type": "PrimitiveNode", "mode": 0, "inputs": [],
                 "outputs": [{"name": "INT", "type": "INT", "links": [12]}],
                 "widgets_values": [42]},
                {"id": 2, "type": "Context (rgthree)", "mode": 0,
                 "inputs": [{"name": "positive", "type": "CONDITIONING", "link": 2}],
                 "outputs": [{"name": "context", "type": "CONTEXT", "links": [11]}]},
                {"id": 5, "type": "Context Big (rgthree)", "mode": 0,
                 "inputs": [
                     {"name": "base_ctx", "type": "CONTEXT", "link": 11},
                     {"name": "seed", "type": "INT", "link": 12},
                     {"name": "steps", "type": "INT", "link": None, "widget": {"name": "steps"}},
                 ],
                 "outputs": [
                     {"name": "positive", "type": "CONDITIONING", "links": [13]},
                     {"name": "seed", "type": "INT", "links": [14]},
                     {"name": "steps", "type": "INT", "links": [15]},
                 ],
                 "widgets_values": [25]},
                {"id": 4, "type": "KSampler", "mode": 0,
                 "inputs": [
                     {"name": "positive", "type": "CONDITIONING", "link": 13},
                     {"name": "seed", "type": "INT", "link": 14},
                     {"name": "steps", "type": "INT", "link": 15},
                 ],
                 "outputs": [],
                 "widgets_values": [0, "randomize", 20, 7.0, "euler", "normal", 1.0]},
            ],
            "links": [
                [2, 1, 0, 2, 0, "CONDITIONING"],
                [11, 2, 0, 5, 0, "CONTEXT"],
                [12, 3, 0, 5, 1, "INT"],
                [13, 5, 0, 4, 0, "CONDITIONING"],
                [14, 5, 1, 4, 1, "INT"],
                [15, 5, 2, 4, 2, "INT"],
            ],
        }
        ok = uiconvert.convert(ui, INFO, strict=True)
        self.assertEqual(ok["status"], "ok")
        self.assertEqual(ok["graph"]["4"]["inputs"]["positive"], ["1", 0])
        self.assertEqual(ok["graph"]["4"]["inputs"]["seed"], 42)
        self.assertEqual(ok["graph"]["4"]["inputs"]["steps"], 25)
        muted = copy.deepcopy(ui)
        muted["nodes"][2]["mode"] = 2  # 上游 Context muted
        blocked = uiconvert.convert(muted, INFO, strict=False)
        self.assertNotIn("positive", blocked["graph"]["4"]["inputs"])
        self.assertEqual(blocked["graph"]["4"]["inputs"]["seed"], 42)
        self.assertEqual(blocked["graph"]["4"]["inputs"]["steps"], 25)
        self.assertTrue(any("Context 节点 5 的输出 positive" in w for w in blocked["warnings"]))

    def test_uiconvert_routes_rgthree_context_outputs_and_chains(self):
        ui = {
            "nodes": [
                {"id": 1, "type": "CLIPTextEncode", "mode": 0, "inputs": [],
                 "outputs": [{"name": "CONDITIONING", "type": "CONDITIONING", "links": [2]}],
                 "widgets_values": ["cat"]},
                {"id": 3, "type": "PrimitiveNode", "mode": 0, "inputs": [],
                 "outputs": [{"name": "INT", "type": "INT", "links": [12]}],
                 "widgets_values": [42]},
                {"id": 2, "type": "Context (rgthree)", "mode": 0,
                 "inputs": [{"name": "positive", "type": "CONDITIONING", "link": 2}],
                 "outputs": [{"name": "context", "type": "CONTEXT", "links": [11]}]},
                {"id": 5, "type": "Context Big (rgthree)", "mode": 0,
                 "inputs": [
                     {"name": "context", "type": "CONTEXT", "link": 11},
                     {"name": "seed", "type": "INT", "link": 12},
                 ],
                 "outputs": [
                     {"name": "positive", "type": "CONDITIONING", "links": [13]},
                     {"name": "seed", "type": "INT", "links": [14]},
                 ]},
                {"id": 4, "type": "KSampler", "mode": 0,
                 "inputs": [
                     {"name": "positive", "type": "CONDITIONING", "link": 13},
                     {"name": "seed", "type": "INT", "link": 14},
                 ],
                 "outputs": [],
                 "widgets_values": [0, "randomize", 20, 7.0, "euler", "normal", 1.0]},
            ],
            "links": [
                [2, 1, 0, 2, 0, "CONDITIONING"],
                [11, 2, 0, 5, 0, "CONTEXT"],
                [12, 3, 0, 5, 1, "INT"],
                [13, 5, 0, 4, 0, "CONDITIONING"],
                [14, 5, 1, 4, 1, "INT"],
            ],
        }
        result = uiconvert.convert(ui, INFO, strict=True)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["stats"]["contexts"], 2)
        self.assertNotIn("2", result["graph"])
        self.assertNotIn("5", result["graph"])
        self.assertEqual(result["graph"]["4"]["inputs"]["positive"], ["1", 0])
        self.assertEqual(result["graph"]["4"]["inputs"]["seed"], 42)
        self.assertEqual(result["warnings"], [])

    def test_analyzer_infers_video_workflow_fields(self):
        from toolflow_core import analyzer
        graph = {
            "1": {"class_type": "VHS_LoadVideo", "inputs": {
                "video": "in.mp4", "force_rate": 12, "force_size": "Disabled",
                "custom_width": 512, "custom_height": 512, "frame_load_cap": 16,
                "skip_first_frames": 0, "select_every_nth": 1,
            }},
            "2": {"class_type": "VHS_VideoCombine", "inputs": {
                "images": ["1", 0], "frame_rate": 12, "format": "video/h264-mp4",
                "filename_prefix": "out", "loop_count": 0, "pingpong": False, "crf": 19,
            }},
        }
        analysis = analyzer.analyze(graph, None, [], [], {})
        fields = {f["key"]: f for f in analysis["prompts"]["fields"]}
        for key in ("video", "force_rate", "force_size", "custom_width", "custom_height",
                    "frame_load_cap", "skip_first_frames", "select_every_nth",
                    "frame_rate", "format", "filename_prefix", "loop_count", "pingpong", "crf"):
            self.assertIn(key, fields)
        self.assertEqual((fields["video"]["node"], fields["video"]["type"]), ("1", "text"))
        self.assertEqual(fields["frame_rate"]["type"], "float")
        self.assertEqual(fields["pingpong"]["type"], "bool")
        self.assertEqual(fields["crf"]["node"], "2")

    def test_tools_ui2api_reuses_toolflow_converter(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("bridge_ui2api", ROOT / "tools" / "ui2api.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        ui = self._subgraph_ui()
        direct = uiconvert.convert(copy.deepcopy(ui), copy.deepcopy(INFO), strict=False)
        built = mod.build(copy.deepcopy(ui), copy.deepcopy(INFO))
        self.assertEqual(built, direct["graph"])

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
