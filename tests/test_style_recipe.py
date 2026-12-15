"""Offline tests for one-click workflow recipe generation from a style archive."""
from __future__ import annotations

import importlib.util
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "py"))
from agentbridge import config  # noqa: E402
from agentbridge.output import CliError  # noqa: E402


def _load_service():
    path = ROOT / "plugins" / "style" / "service.py"
    spec = importlib.util.spec_from_file_location("style_service_under_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class StyleRecipeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        cfg = dict(config.DEFAULTS)
        cfg["default_workflow"] = "demo"
        (self.home / "config.json").write_text(json.dumps(cfg), encoding="utf-8")
        env = patch.dict(os.environ, {"AGENT_BRIDGE_HOME": str(self.home),
                                      "AGENT_BRIDGE_ROOT": str(ROOT), "TAG_LIBRARY_HOME": str(self.home)})
        env.start()
        self.addCleanup(env.stop)
        for ctx in (
            patch.object(config, "_data_root", None),
            patch.object(config, "_cache", None),
            patch.object(config, "_active_path", None),
            patch.object(config, "CONFIG_PATH", self.home / "config.json"),
        ):
            ctx.start()
            self.addCleanup(ctx.stop)
        self.service = _load_service()
        self.service._LOAD_CACHE.clear()
        self.addCleanup(self.service._LOAD_CACHE.clear)
        spec = {
            "id": "demo", "prompt_slot": "positive",
            "fields": [{"key": "positive"}, {"key": "negative"}, {"key": "steps"},
                       {"key": "cfg"}, {"key": "sampler_name"}],
        }
        patcher = patch.object(self.service.registry, "get", return_value=spec)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_recipe_from_archive_creates_recipe_and_preserves_weights(self):
        res = self.service.recipe_from_archive({
            "title": "纸纹画风", "file": "paper.md",
            "positive": "soft paper", "negative": "noise",
            "loras": [
                {"name": "ink.safetensors", "model_weight": 0.8, "clip_weight": 0.4, "active": True},
                {"name": "off.safetensors", "model_weight": 0.5, "clip_weight": 0.5, "active": False},
            ],
            "sampler": {"steps": 20, "cfg": 6.5, "sampler": "euler", "scheduler": "normal"},
        })
        self.assertEqual(res["name"], "纸纹画风")
        self.assertEqual(res["workflow"], "demo")
        self.assertEqual(res["lora_count"], 1)
        self.assertEqual(res["params"], ["cfg", "negative", "positive", "sampler_name", "steps"])
        self.service._LOAD_CACHE.clear()
        data = self.service._load()
        item = data["纸纹画风"]
        self.assertEqual(item["workflow"], "demo")
        self.assertEqual(item["lora"][0]["name"], "ink.safetensors")
        self.assertAlmostEqual(item["lora"][0]["clipStrength"], 0.4)
        self.assertEqual(item["params"]["positive"], "soft paper")
        self.assertEqual(item["params"]["sampler_name"], "euler")
        second = self.service.recipe_from_archive({"title": "纸纹画风", "positive": "x"})
        self.assertEqual(second["name"], "纸纹画风 2")

    def test_recipe_requires_default_workflow_when_unspecified(self):
        with patch.object(self.service.config, "load", return_value={}):
            with self.assertRaises(CliError) as err:
                self.service.recipe_from_archive({"title": "x"})
        self.assertEqual(err.exception.code, "bad_param")

    def test_recipe_rejects_unknown_workflow(self):
        with patch.object(self.service.registry, "get", side_effect=CliError("not_found", "missing")):
            with self.assertRaises(CliError):
                self.service.recipe_from_archive({"title": "x", "workflow": "missing"})

    def test_recipe_rejects_invalid_payloads_and_read_only_sessions(self):
        from agentbridge import plugins
        for payload in (
            {"title": "x", "loras": "not-a-list"},
            {"title": "x", "loras": [{"name": "a", "strength": {"a": 1}}]},
            {"title": "x", "loras": [{"name": "a", "strength": float("nan")}]},
            {"title": "x", "loras": [{"name": "a"}] * 129},
            {"title": "x", "sampler": "bad"},
            {"title": "x", "sampler": {"steps": [1]}},
            {"title": "x", "sampler": {"sampler_name": "bad\nname"}},
            {"title": "x", "positive": {"nested": True}},
            {"title": "x", "workflow": 123},
        ):
            with self.subTest(payload=payload):
                with self.assertRaises(CliError) as err:
                    self.service.recipe_from_archive(payload)
                self.assertEqual(err.exception.code, "bad_param")
        with plugins.request_context("viewer", "127.0.0.1"):
            with self.assertRaises(CliError) as err:
                self.service.recipe_from_archive({"title": "x", "positive": "p"})
        self.assertEqual(err.exception.code, "forbidden")
        self.assertEqual(self.service._load(), {})


if __name__ == "__main__":
    unittest.main()
