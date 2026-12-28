"""Git 镜像规则、解析、回退与克隆/拉取参数（K-04）。"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "py")]
TEMP = tempfile.TemporaryDirectory(dir=ROOT / "tests")
unittest.addModuleCleanup(TEMP.cleanup)
HOME = Path(TEMP.name)
for _key in list(os.environ):
    if _key.startswith(("AGENT_BRIDGE_",)):
        del os.environ[_key]
os.environ.update(AGENT_BRIDGE_HOME=str(HOME), AGENT_BRIDGE_ROOT=str(ROOT))
(HOME / "config.json").write_text("{}", encoding="utf-8")

from agentbridge import config, gitmirror  # noqa: E402
from agentbridge.output import CliError  # noqa: E402


class GitMirrorTests(unittest.TestCase):
    def setUp(self):
        config.reset_cache()
        (HOME / "config.json").write_text("{}", encoding="utf-8")
        config.reset_cache()

    def test_disabled_returns_upstream(self):
        res = gitmirror.resolve_git_url("https://github.com/org/repo.git")
        self.assertFalse(res["mirror"])
        self.assertEqual(res["url"], "https://github.com/org/repo.git")
        self.assertEqual(res["source"], "upstream")

    def test_exact_prefix_github_and_raw(self):
        cfg = {"git_mirror": {
            "enabled": True,
            "github_prefix": "https://ghfast.example.invalid",
            "raw_prefix": "https://rawfast.example.invalid",
            "fallback_to_origin": True,
            "rules": [
                {"label": "comfy", "kind": "exact", "match": "https://github.com/Comfy-Org/ComfyUI",
                 "target": "https://mirror.example.invalid/ComfyUI", "enabled": True},
                {"label": "org", "kind": "prefix", "match": "https://github.com/myorg",
                 "target": "https://orgmirror.example.invalid/myorg", "enabled": True},
                {"label": "dup", "kind": "prefix", "match": "https://github.com/disabled",
                 "target": "https://never.example.invalid", "enabled": False},
            ],
        }}
        exact = gitmirror.resolve_git_url("https://github.com/Comfy-Org/ComfyUI.git", cfg)
        self.assertTrue(exact["mirror"])
        self.assertEqual(exact["source"], "exact")
        self.assertEqual(exact["url"], "https://mirror.example.invalid/ComfyUI.git")
        self.assertEqual(exact["canonical_url"], "https://github.com/Comfy-Org/ComfyUI.git")

        prefix = gitmirror.resolve_git_url("https://github.com/myorg/tool", cfg)
        self.assertEqual(prefix["url"], "https://orgmirror.example.invalid/myorg/tool")
        self.assertEqual(prefix["source"], "prefix")

        other = gitmirror.resolve_git_url("https://github.com/other/repo", cfg)
        self.assertEqual(other["source"], "github")
        self.assertEqual(other["url"], "https://ghfast.example.invalid/https://github.com/other/repo")

        disabled = gitmirror.resolve_git_url("https://github.com/disabled/repo", cfg)
        self.assertEqual(disabled["source"], "github")
        self.assertNotEqual(disabled["url"], "https://never.example.invalid/repo")

        raw = gitmirror.resolve_raw_url("https://raw.githubusercontent.com/o/r/main/a.txt", cfg)
        self.assertTrue(raw["mirror"])
        self.assertEqual(raw["url"], "https://rawfast.example.invalid/https://raw.githubusercontent.com/o/r/main/a.txt")

    def test_validation_rejects_bad_rules_and_credentials(self):
        bad = [
            {"enabled": True, "rules": [{"kind": "exact", "match": "ftp://x/y", "target": "https://m/x"}]},
            {"enabled": True, "rules": [{"kind": "weird", "match": "https://a/b", "target": "https://c/d"}]},
            {"enabled": True, "github_prefix": ("https://" + "user" + ":" + "pw" + "@proxy.invalid")},
            {"enabled": True, "github_prefix": "not a url"},
            {"enabled": True, "unknown": 1},
        ]
        for raw in bad:
            with self.subTest(raw=raw), self.assertRaises(CliError):
                gitmirror.normalize_config(raw)
        with self.assertRaises(CliError):
            gitmirror.resolve_git_url(("https://" + "user" + ":" + "pw" + "@github.com/a/b"))
        with self.assertRaises(CliError):
            gitmirror.resolve_git_url("file:///tmp/repo")

    def test_save_and_broken_config_fallback(self):
        saved = gitmirror.set_config({"enabled": True, "github_prefix": "https://mirror.example.invalid"})
        self.assertTrue(saved["enabled"])
        config.update(lambda c: c.__setitem__("git_mirror", "broken"))
        self.assertFalse(gitmirror.get_config()["enabled"])

    def test_test_connectivity_success_and_error(self):
        class Resp:
            status = 200
            def __enter__(self):
                return self
            def __exit__(self, *a):
                return False
            def read(self, n=0):
                return b""
        with patch.object(gitmirror.urllib.request, "urlopen", return_value=Resp()) as opened:
            res = gitmirror.test_connectivity("https://mirror.example.invalid")
            self.assertTrue(res["ok"])
            self.assertEqual(res["status"], 200)
            self.assertGreaterEqual(res["latency_ms"], 0)
        with patch.object(gitmirror.urllib.request, "urlopen", side_effect=OSError("down")):
            res = gitmirror.test_connectivity("https://mirror.example.invalid")
            self.assertFalse(res["ok"])
            self.assertEqual(res["error"], "OSError")

    def test_clone_uses_insteadof_then_falls_back(self):
        cfg = {"git_mirror": {"enabled": True, "github_prefix": "https://mirror.example.invalid",
                              "fallback_to_origin": True, "rules": []}}
        calls = []

        def fake_run(argv, **kwargs):
            calls.append(argv)
            if any("insteadof" in part.lower() for part in argv):
                return {"rc": 128, "stdout": "", "stderr": "mirror down"}
            return {"rc": 0, "stdout": "", "stderr": ""}

        dest = HOME / "clone-target"
        with patch.object(gitmirror, "_run", side_effect=fake_run):
            res = gitmirror.git_clone("https://github.com/org/repo", dest, cfg=cfg)
        self.assertTrue(res["ok"])
        self.assertFalse(res["used_mirror"])
        self.assertEqual(len(calls), 2)
        self.assertTrue(any(part.startswith("url.https://mirror.example.invalid/https://github.com/org/repo.insteadOf=")
                            for part in calls[0]))
        self.assertEqual(calls[0][-2], "https://github.com/org/repo")
        self.assertFalse(any("insteadOf" in part for part in calls[1]))
        self.assertEqual([a["rc"] for a in res["attempts"]], [128, 0])

    def test_clone_mirror_success_keeps_upstream_origin(self):
        cfg = {"git_mirror": {"enabled": True, "github_prefix": "https://mirror.example.invalid",
                              "fallback_to_origin": True, "rules": []}}
        calls = []

        def fake_run(argv, **kwargs):
            calls.append(argv)
            return {"rc": 0, "stdout": "", "stderr": ""}

        dest = HOME / "clone-mirror-ok"
        with patch.object(gitmirror, "_run", side_effect=fake_run):
            res = gitmirror.git_clone("https://github.com/org/repo", dest, cfg=cfg, depth=1)
        self.assertTrue(res["used_mirror"])
        self.assertEqual(calls[0][0], "git")
        self.assertIn("--depth", calls[0])
        self.assertEqual(calls[0][-2], "https://github.com/org/repo")
        self.assertEqual(calls[-1][-4:], ["remote", "set-url", "origin", "https://github.com/org/repo"])

    def test_clone_existing_target_and_fetch_fallback(self):
        cfg = {"git_mirror": {"enabled": True, "github_prefix": "https://mirror.example.invalid",
                              "fallback_to_origin": True, "rules": []}}
        existing = HOME / "exists"
        existing.mkdir()
        with self.assertRaises(CliError):
            gitmirror.git_clone("https://github.com/org/repo", existing, cfg=cfg)

        calls = []

        def fake_run(argv, **kwargs):
            calls.append(argv)
            if argv[:4] == ["git", "-C", str(HOME), "remote"]:
                return {"rc": 0, "stdout": "https://github.com/org/repo\n", "stderr": ""}
            if any("insteadof" in part.lower() for part in argv):
                return {"rc": 1, "stdout": "", "stderr": "mirror failed"}
            return {"rc": 0, "stdout": "", "stderr": ""}

        with patch.object(gitmirror, "_run", side_effect=fake_run):
            res = gitmirror.git_fetch(HOME, cfg=cfg)
        self.assertTrue(res["ok"])
        self.assertFalse(res["used_mirror"])
        self.assertEqual(len(calls), 3)
        self.assertTrue(any("insteadOf" in part for part in calls[1]))
        self.assertFalse(any("insteadOf" in part for part in calls[2]))


if __name__ == "__main__":
    unittest.main()
