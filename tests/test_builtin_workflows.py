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
    @classmethod
    def setUpClass(cls):
        registry.load_all(refresh=True)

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
