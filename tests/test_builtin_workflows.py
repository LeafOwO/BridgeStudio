"""Offline checks for bundled starter workflows (MOSS / Anima / Krea 2)."""
import json
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "py")]
TEMP = tempfile.TemporaryDirectory(dir=ROOT / "tests")
unittest.addModuleCleanup(TEMP.cleanup)
HOME = Path(TEMP.name)
for key in list(os.environ):
    if key.startswith(("AGENT_BRIDGE_", "INTAKE_", "EXTRACTOR_", "TAG_LIBRARY_", "PREVIZ_")):
        del os.environ[key]
os.environ.update(
    AGENT_BRIDGE_HOME=str(HOME),
    AGENT_BRIDGE_ROOT=str(ROOT),
    EXTRACTOR_HOME=str(HOME / "extractor"),
    INTAKE_STATE=str(HOME),
    INTAKE_VAULT=str(HOME),
)
(HOME / "config.json").write_text("{}", encoding="utf-8")

from agentbridge import registry  # noqa: E402
from agentbridge.services.workflow import validate_fields  # noqa: E402

EXPECTED = {
    "moss": {
        "UNETLoader", "CLIPLoader", "VAELoader", "CLIPTextEncode",
        "EmptyFlux2LatentImage", "SkipLayerGuidanceDiTSimple", "KSampler",
        "VAEDecode", "SaveImage",
    },
    "anima": {
        "UNETLoader", "CLIPLoader", "VAELoader", "CLIPTextEncode",
        "EmptyLatentImage", "KSampler", "VAEDecode", "SaveImage",
    },
    "krea2": {
        "UNETLoader", "CLIPLoader", "VAELoader", "CLIPTextEncode",
        "ConditioningZeroOut", "EmptyLatentImage", "KSampler", "VAEDecode", "SaveImage",
    },
}


class BuiltinWorkflowTests(unittest.TestCase):
    def test_studio_inline_lora_injection_and_disable(self):
        from agentbridge.services import lora, run_api
        for wf in ("moss","anima","krea2","mimi_moss_k2_native"):
            spec = registry.get(wf)
            graph = registry.load_graph(spec)
            variant = registry.variant_id(spec,None)
            groups = lora.studio_fields(graph,variant)
            self.assertTrue(groups,wf)
            params = {g["key"]:[dict(name=f"model{idx}.safetensors",strength=.48,clipStrength=.25)]
                      for idx,g in enumerate(groups)}
            result = run_api.prepare_submission(wf,params,dry_run=True)['graph']
            for idx,g in enumerate(groups):
                node_id = f'bs_lora_{idx}_0'
                new = result[node_id]
                self.assertEqual(new['inputs']['lora_name'], f'model{idx}.safetensors')
                self.assertEqual(new['inputs']['strength_model'],.48)
                self.assertEqual(new['inputs']['strength_clip'],.25)
                self.assertTrue(any(n['inputs'].get('model') == [node_id,0] for n in result.values()))
                self.assertTrue(any(n['inputs'].get('clip') == [node_id,1] for n in result.values()))
                params[g["key"]][0]['active']=False
            unused = run_api.prepare_submission(wf,params,dry_run=True)['graph']
            self.assertEqual(unused,run_api.prepare_submission(wf,{},dry_run=True)['graph'])
            self.assertEqual(graph,registry.load_graph(spec))

    def test_shared_encoder_does_not_leak_clip_between_models(self):
        from agentbridge.services import lora
        for order in (('left','right'),('right','left')):
            for which in (0,1):
                graph = {
                    'a':dict(class_type='UNETLoader',inputs={}),
                    'b':dict(class_type='UNETLoader',inputs={}),
                    'clip':dict(class_type='CLIPLoader',inputs={}),
                    'text':dict(class_type='CLIPTextEncode',inputs=dict(clip=['clip',0])),
                }
                for nid in order:
                    graph[nid] = dict(class_type='KSampler', inputs=dict(
                        model=['a' if nid=='left' else 'b',0],positive=['text',0]))
                slots = lora.studio_fields(graph)
                self.assertEqual([s['lora_model_only'] for s in slots], [True,True])
                other = list(graph[order[1-which]]['inputs']['model'])
                result = lora.insert_studio_loras(graph, {
                    slots[which]['key']:[dict(name='test.safetensors',strength=.5,clipStrength=.9)]})
                self.assertEqual(result['text']['inputs']['clip'],['clip',0])
                self.assertEqual(result[order[1-which]]['inputs']['model'],other)
                loader = result[order[which]]['inputs']['model'][0]
                self.assertEqual(result[loader]['class_type'],'LoraLoaderModelOnly')
                self.assertNotIn('clip',result[loader]['inputs'])

    def test_native_lora_only_replaces_selected_node(self):
        from agentbridge.services import lora
        graph = {'1':dict(class_type='CheckpointLoaderSimple',inputs={}),
                 '2':dict(class_type='LoraLoader',inputs=dict(lora_name='first',model=['1',0],clip=['1',1])),
                 '3':dict(class_type='LoraLoader',inputs=dict(lora_name='second',model=['2',0],clip=['2',1])),
                 '4':dict(class_type='KSampler',inputs=dict(model=['3',0]))}
        result = lora.insert_studio_loras(graph,{'studio_loras_0':[]})
        self.assertEqual(result['3']['inputs'],dict(lora_name='second',model=['1',0],clip=['1',1]))
        self.assertEqual(result['4']['inputs']['model'],['3',0])

    @classmethod
    def setUpClass(cls):
        registry.load_all(refresh=True)

    MIMI_FILES = (
        "mimi_moss_k2.json", "mimi_moss_k2.api.json",
        "mimi_moss_k2.moss.api.json", "mimi_moss_k2.k2.api.json",
        "mimi_moss_k2_native.json", "mimi_moss_k2_native.api.json",
        "mimi_moss_k2_native.moss.api.json", "mimi_moss_k2_native.k2.api.json",
    )
    NATIVE_CORE = {
        "UNETLoader", "CLIPLoader", "VAELoader", "CLIPTextEncode", "EmptyLatentImage",
        "ResolutionSelector", "KSampler", "KSamplerAdvanced", "SkipLayerGuidanceDiTSimple",
        "ConditioningZeroOut", "VAEDecode", "VAEEncode", "SaveImage", "PreviewImage",
        "PrimitiveStringMultiline", "StringConcatenate",
    }

    def test_mimi_workflow_is_registered_without_lora_and_with_download_links(self):
        for wf in ("mimi_moss_k2", "mimi_moss_k2_native"):
            with self.subTest(wf=wf):
                spec = registry.get(wf)
                self.assertEqual(spec["_source"], "builtin")
                self.assertEqual(spec["prompt_slot"], "positive")
                self.assertEqual(spec["variant_field"], "run_mode")
                self.assertEqual(set(spec["api_variants"]), {"dual", "moss", "k2"})
                clean = validate_fields(spec["fields"])
                self.assertEqual(len({f["key"] for f in clean}), len(clean))
                keys = {f["key"] for f in clean}
                self.assertNotIn("negative", keys)  # 被 ConditioningZeroOut 置零，不暴露
                self.assertIn("aspect_ratio", keys)
                self.assertIn("moss_seed", keys)
                self.assertIn("k2_start_step", keys)
                self.assertFalse(any(k.startswith("lora") or "lora" in k for k in keys), keys)
                self.assertFalse(any(f.get("type") == "loras" for f in spec["fields"]))
                self.assertTrue(set(spec.get("defaults", {})) <= keys)
        plain = registry.get("mimi_moss_k2")
        self.assertIn("https://github.com/kijai/ComfyUI-KJNodes", plain["description"])
        self.assertIn("https://github.com/yolain/ComfyUI-Easy-Use", plain["description"])
        urls = {item["name"]: item["url"] for item in plain.get("custom_nodes", [])}
        self.assertEqual(urls.get("ComfyUI-KJNodes"), "https://github.com/kijai/ComfyUI-KJNodes")
        self.assertEqual(urls.get("ComfyUI-Easy-Use"), "https://github.com/yolain/ComfyUI-Easy-Use")
        native = registry.get("mimi_moss_k2_native")
        self.assertFalse(native.get("custom_nodes"))
        for name in self.MIMI_FILES:
            path = ROOT / "workflows" / "_builtin" / name
            self.assertTrue(path.is_file(), name)
            text = path.read_text(encoding="utf-8")
            json.loads(text)
            self.assertNotIn("lora", text.lower(), f"{name} 含 LoRA 信息")
            self.assertIsNone(re.search(
                r"(?i)(?<![\w])(?:[a-z]:[/\\]|/(?:home|users|tmp|root|mnt)/|source_path)", text),
                name)
        self.assertIn("custom_nodes", registry.describe(plain))

    def test_mimi_modes_apply_values_and_skip_inactive_variant_fields(self):
        for wf, expect in (
            ("mimi_moss_k2", {
                "dual": {"16", "276", "54", "302", "19", "290"},
                "moss": {"555", "559", "547", "290"},
                "k2": {"563", "567", "548", "473"},
            }),
            ("mimi_moss_k2_native", {
                "dual": {"16", "276", "54", "900"},
                "moss": {"555", "559", "900"},
                "k2": {"563", "567", "900"},
            }),
        ):
            spec = registry.get(wf)
            for mode, nodes in expect.items():
                with self.subTest(wf=wf, mode=mode):
                    params = {"run_mode": mode, "positive": "smoke test"}
                    original = registry.load_graph(spec, params)
                    before = json.dumps(original, sort_keys=True)
                    rendered = registry.apply_values(original, spec, params)
                    self.assertEqual(json.dumps(original, sort_keys=True), before)
                    self.assertTrue(nodes <= set(rendered), sorted(nodes - set(rendered)))
                    self.assertEqual(rendered["76"]["inputs"]["value"], "smoke test")
                    for node in rendered.values():
                        for value in node.get("inputs", {}).values():
                            if (isinstance(value, list) and len(value) == 2
                                    and isinstance(value[1], int)):
                                self.assertIn(str(value[0]), rendered)
            with self.assertRaises(Exception):
                registry.load_graph(spec, {"run_mode": "bogus"})
        from agentbridge import registry as reg
        from agentbridge.output import CliError
        plain = registry.get("mimi_moss_k2")
        with self.assertRaises(CliError):
            reg.validate_param_shape(plain, {"run_mode": "dual", "moss_save": True})

    def test_mimi_field_targets_exist_in_each_applicable_variant(self):
        for wf in ("mimi_moss_k2", "mimi_moss_k2_native"):
            spec = registry.get(wf)
            graphs = {v: registry.load_graph(spec, {"run_mode": v}) for v in ("dual", "moss", "k2")}
            for f in spec["fields"]:
                if f.get("virtual"):
                    continue
                for vid in (f.get("variants") or ["dual", "moss", "k2"]):
                    with self.subTest(wf=wf, field=f["key"], variant=vid):
                        node_id, inp = registry.field_target(f, vid)
                        node = graphs[vid].get(node_id)
                        self.assertIsNotNone(node)
                        self.assertIn(inp, node.get("inputs", {}))
                        val = node["inputs"][inp]
                        self.assertFalse(
                            isinstance(val, list) and len(val) == 2 and isinstance(val[1], int),
                            f"linked input {node_id}.{inp}")

    def test_mimi_seed_defaults_and_native_save_semantics(self):
        for wf in ("mimi_moss_k2", "mimi_moss_k2_native"):
            spec = registry.get(wf)
            with self.subTest(wf=wf):
                self.assertNotIn("moss_seed", spec["defaults"])
                self.assertNotIn("k2_seed", spec["defaults"])
                fields = {f["key"]: f for f in spec["fields"]}
                self.assertEqual(fields["moss_seed"]["variant_defaults"]["moss"], 204783239721160)
                self.assertEqual(fields["moss_seed"]["variant_defaults"]["dual"], 795073221152557)
                self.assertEqual(fields["k2_seed"]["variant_defaults"]["k2"], 531892625379992)
                self.assertEqual(fields["k2_seed"]["variant_defaults"]["dual"], 945871504766238)
                checks = {
                    "dual": [("16", "seed", 795073221152557), ("276", "noise_seed", 945871504766238)],
                    "moss": [("555", "seed", 204783239721160)],
                    "k2": [("563", "seed", 531892625379992)],
                }
                for mode, cases in checks.items():
                    params = {"run_mode": mode, "positive": "seed check"}
                    graph = registry.apply_values(registry.load_graph(spec, params), spec, params)
                    for nid, inp, want in cases:
                        self.assertEqual(graph[nid]["inputs"][inp], want, (wf, mode, nid))
        native = registry.get("mimi_moss_k2_native")
        native_keys = {f["key"] for f in native["fields"]}
        self.assertNotIn("save_moss_prefix", native_keys)
        self.assertNotIn("save_k2", native_keys)
        self.assertNotIn("302", registry.load_graph(native, {"run_mode": "dual"}))
        self.assertIn("302", registry.load_graph(registry.get("mimi_moss_k2"), {"run_mode": "dual"}))

    def test_analyzer_and_editor_handle_native_and_variant_workflows(self):
        sys.path[:0] = [str(ROOT / "plugins" / "toolflow")]
        from toolflow_core import analyzer, editor  # noqa: E402

        native = registry.get("mimi_moss_k2_native")
        for vid in ("dual", "moss", "k2"):
            graph = registry.load_graph(native, {"run_mode": vid})
            an = analyzer.analyze(graph, None, [], [], {})
            fields = {f["key"]: f for f in an["prompts"]["fields"]}
            self.assertIn("positive", fields, vid)
            self.assertIn(fields["positive"]["node"], {"76", "293"}, vid)
            self.assertTrue(an["prompts"]["positive"]["sources"], vid)
            self.assertIsNotNone(an["prompts"]["composed_text"], vid)
        plain = registry.get("mimi_moss_k2")
        self.assertIsNone(editor._check_fields_against_graph("mimi_moss_k2", plain["fields"]))
        self.assertIsNone(editor._check_fields_against_graph("mimi_moss_k2_native", native["fields"]))

    def test_mimi_workflow_excludes_lora_and_notes_and_native_is_core_only(self):
        plain = registry.get("mimi_moss_k2")
        for vid in ("dual", "moss", "k2"):
            graph = registry.load_graph(plain, {"run_mode": vid})
            classes = {n["class_type"] for n in graph.values()}
            self.assertNotIn("Note", classes)
            self.assertNotIn("Fast Groups Bypasser (rgthree)", classes)
            self.assertNotIn("Fast Groups Muter (rgthree)", classes)
            for cls in ("Lora Loader (LoraManager)", "Power Lora Loader (rgthree)",
                        "Any Switch (rgthree)", "easy anythingIndexSwitch",
                        "ImpactInt", "VRAMCleanup"):
                self.assertNotIn(cls, classes, f"{vid} still has {cls}")
            self.assertFalse(any("lora" in json.dumps(n, ensure_ascii=False).lower()
                                 for n in graph.values()), vid)
            self.assertIn("JoinStringMulti", classes)
            self.assertIn("easy blocker", classes)
        native = registry.get("mimi_moss_k2_native")
        for vid in ("dual", "moss", "k2"):
            graph = registry.load_graph(native, {"run_mode": vid})
            classes = {n["class_type"] for n in graph.values()}
            self.assertTrue(classes <= self.NATIVE_CORE, classes - self.NATIVE_CORE)
            self.assertIn("StringConcatenate", classes)
            self.assertFalse(any("lora" in json.dumps(n, ensure_ascii=False).lower()
                                 for n in graph.values()), vid)
            # 原生版没有保存开关（始终保存）
            for n in graph.values():
                for v in n.get("inputs", {}).values():
                    if isinstance(v, list) and len(v) == 2 and isinstance(v[1], int):
                        self.assertIn(str(v[0]), graph)

    def test_node_catalog_knows_mimi_custom_nodes(self):
        from agentbridge import node_catalog  # noqa: E402

        for cls in ("Fast Groups Bypasser (rgthree)", "Fast Groups Muter (rgthree)",
                    "Any Switch (rgthree)", "easy anythingIndexSwitch", "ImpactInt",
                    "Lora Loader (LoraManager)", "Power Lora Loader (rgthree)",
                    "JoinStringMulti", "ResolutionSelector", "VRAMCleanup",
                    "easy cleanGpuUsed", "easy blocker"):
            self.assertTrue(node_catalog.meta(cls), cls)
        self.assertTrue(node_catalog.is_frontend_only("Fast Groups Muter (rgthree)"))
        self.assertTrue(node_catalog.is_frontend_only("Fast Groups Bypasser (rgthree)"))
        self.assertTrue(node_catalog.accepts_dynamic_input("Any Switch (rgthree)", "any_03"))
        self.assertTrue(node_catalog.accepts_dynamic_input("JoinStringMulti", "string_7"))
        self.assertTrue(node_catalog.is_zeroing_node("ConditioningZeroOut"))
        self.assertEqual(set(node_catalog.resolution_fields("ResolutionSelector")),
                         {"aspect_ratio", "megapixels", "multiple"})
        self.assertTrue(node_catalog.is_output_node("SaveImage"))

    def test_expected_builtin_specs_load(self):
        self.assertEqual(registry.load_errors(), [])
        for wf, classes in EXPECTED.items():
            with self.subTest(wf=wf):
                spec = registry.get(wf)
                self.assertEqual(spec["_source"], "builtin")
                self.assertEqual(spec["prompt_slot"], "positive")
                self.assertTrue(spec.get("name"))
                self.assertTrue(spec.get("description"))
                clean = validate_fields(spec["fields"])
                keys = {f["key"] for f in clean}
                self.assertEqual(len(keys), len(clean))
                self.assertIn(spec["prompt_slot"], keys)
                self.assertTrue(set(spec.get("defaults", {})) <= keys)
                graph = registry.load_graph(spec)
                self.assertTrue(graph)
                self.assertEqual({n["class_type"] for n in graph.values()}, classes)
                for node in graph.values():
                    for value in node.get("inputs", {}).values():
                        if isinstance(value, list) and len(value) == 2:
                            self.assertIn(str(value[0]), graph, f"{wf} dangling link {value}")
                for field in spec["fields"]:
                    node = graph.get(str(field["node"]))
                    self.assertIsNotNone(node, f"{wf}.{field['key']} node")
                    self.assertIn(field["input"], node.get("inputs", {}),
                                  f"{wf}.{field['key']} input")
                    self.assertNotIsInstance(node["inputs"][field["input"]], list,
                                             f"{wf}.{field['key']} target is linked, not a literal")
                    if field.get("lookup"):
                        lid, linp = field["lookup"]
                        self.assertIn(lid, graph)
                        self.assertIn(linp, graph[lid]["inputs"])

    def test_apply_values_overrides_prompt_size_models_and_keeps_template_clean(self):
        positive_nodes = {"moss": "4", "anima": "11", "krea2": "51"}
        latent_nodes = {"moss": "6", "anima": "28", "krea2": "52"}
        sampler_nodes = {"moss": "7", "anima": "19", "krea2": "53"}
        for wf in EXPECTED:
            with self.subTest(wf=wf):
                spec = registry.get(wf)
                original = registry.load_graph(spec)
                before = json.dumps(original, sort_keys=True)
                params = {
                    "positive": "a quiet test prompt",
                    "width": 768,
                    "height": 512,
                    "steps": 7,
                    "cfg": 1.5,
                    "seed": 123456789,
                    "filename_prefix": "synthetic",
                    "unet": "demo-unet.safetensors",
                    "clip": "demo-clip.safetensors",
                    "vae": "demo-vae.safetensors",
                }
                rendered = registry.apply_values(original, spec, params)
                self.assertEqual(json.dumps(original, sort_keys=True), before)
                self.assertEqual(rendered[positive_nodes[wf]]["inputs"]["text"], "a quiet test prompt")
                latent = rendered[latent_nodes[wf]]["inputs"]
                self.assertEqual((latent["width"], latent["height"]), (768, 512))
                sampler = rendered[sampler_nodes[wf]]["inputs"]
                self.assertEqual((sampler["steps"], sampler["cfg"], sampler["seed"]), (7, 1.5, 123456789))
                self.assertEqual(rendered["9"]["inputs"]["filename_prefix"], "synthetic")
                for node in rendered.values():
                    if node["class_type"] == "UNETLoader":
                        self.assertEqual(node["inputs"]["unet_name"], "demo-unet.safetensors")
                    if node["class_type"] == "CLIPLoader":
                        self.assertEqual(node["inputs"]["clip_name"], "demo-clip.safetensors")
                    if node["class_type"] == "VAELoader":
                        self.assertEqual(node["inputs"]["vae_name"], "demo-vae.safetensors")

    def test_bundled_files_exist_in_source_tree_without_private_paths(self):
        for wf in EXPECTED:
            spec_path = ROOT / "workflows" / "_builtin" / f"{wf}.json"
            api_path = ROOT / "workflows" / "_builtin" / f"{wf}.api.json"
            self.assertTrue(spec_path.is_file())
            self.assertTrue(api_path.is_file())
            for path in (spec_path, api_path):
                text = path.read_text(encoding="utf-8")
                json.loads(text)
                self.assertIsNone(re.search(r"(?i)(?:[a-z]:[/\\]|\\\\[^\\]|/(?:home|users|tmp|root|mnt)/|source_path)", text),
                                  path.name)

    def test_official_default_settings_match_comfyui_templates(self):
        # Baseline copied from ComfyUI's official MOSS-Image text-to-image template and
        # Anima / Krea-2 Turbo blueprints; live schema validation was done against 0.42.0.
        expected = {
            "moss": {
                "unet": "moss_image_sft_int8_convrot.safetensors",
                "clip": "qwen3.5_9b_w4a8_gptq.safetensors",
                "vae": "flux2-vae_small.safetensors",
                "steps": 25, "cfg": 2.5, "sampler": "er_sde", "scheduler": "simple",
                "width": 1024, "height": 1024, "batch": 1,
            },
            "anima": {
                "unet": "anima-base-v1.0.safetensors",
                "clip": "qwen_3_06b_base.safetensors",
                "vae": "qwen_image_vae.safetensors",
                "steps": 30, "cfg": 4, "sampler": "er_sde", "scheduler": "simple",
                "width": 1024, "height": 1024, "batch": 1,
            },
            "krea2": {
                "unet": "krea2_turbo_fp8_scaled.safetensors",
                "clip": "qwen3vl_4b_fp8_scaled.safetensors",
                "vae": "qwen_image_vae.safetensors",
                "steps": 8, "cfg": 1, "sampler": "euler", "scheduler": "simple",
                "width": 1024, "height": 1024, "batch": 1,
            },
        }
        for wf, want in expected.items():
            with self.subTest(wf=wf):
                defaults = registry.get(wf)["defaults"]
                for key, value in want.items():
                    self.assertEqual(defaults[key], value)
                graph = registry.load_graph(registry.get(wf))
                sampler = next(n["inputs"] for n in graph.values() if n["class_type"] == "KSampler")
                self.assertEqual((sampler["steps"], sampler["cfg"], sampler["sampler_name"], sampler["scheduler"]),
                                 (want["steps"], want["cfg"], want["sampler"], want["scheduler"]))
                self.assertEqual(sampler["denoise"], 1)
        moss = registry.load_graph(registry.get("moss"))
        slg = next(n["inputs"] for n in moss.values() if n["class_type"] == "SkipLayerGuidanceDiTSimple")
        self.assertEqual((slg["double_layers"], slg["single_layers"], slg["start_percent"], slg["end_percent"]),
                         ("", "22", 0, 0.5))
        clip_types = {n["inputs"]["type"] for n in registry.load_graph(registry.get("moss")).values()
                      if n["class_type"] == "CLIPLoader"}
        self.assertEqual(clip_types, {"moss_image"})
        self.assertEqual({n["inputs"]["type"] for n in registry.load_graph(registry.get("anima")).values()
                          if n["class_type"] == "CLIPLoader"}, {"stable_diffusion"})
        self.assertEqual({n["inputs"]["type"] for n in registry.load_graph(registry.get("krea2")).values()
                          if n["class_type"] == "CLIPLoader"}, {"krea2"})


if __name__ == "__main__":
    unittest.main()
