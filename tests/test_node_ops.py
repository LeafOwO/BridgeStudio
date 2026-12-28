"""Offline tests for custom node management (K-03 / K-04)."""
from __future__ import annotations

import contextlib
import importlib.util
import json
import os
import re
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
PY = ROOT / "py"
if str(PY) not in sys.path:
    sys.path.insert(0, str(PY))

from agentbridge import config, node_ops, permissions, plugin_settings, plugins  # noqa: E402
from agentbridge.output import CliError  # noqa: E402
from agentbridge.permissions import PluginPermissionDenied  # noqa: E402

REPO = "https://github.com/owner/Tools"
REPO2 = "https://github.com/owner/Other"


def git_result(rc=0, stdout="", stderr=""):
    return {"rc": rc, "stdout": stdout, "stderr": stderr}


class FakeFacade:
    def __init__(self, *, git=True, python=True):
        self._git = git
        self._python = python

    def has(self, name, mode=None):
        if name == "git":
            return self._git
        if name == "python":
            return self._python
        if name == "fs":
            return mode in ("read", "write")
        return True

    def deny(self, permission, message, target=""):
        raise PluginPermissionDenied(message, permission=permission, target=target)

    def git(self, args, *, cwd=None, timeout=60.0, handle=None):
        if not self._git:
            self.deny("git", "未声明 git 权限")
        return git_result(rc=1, stderr="fake facade git not configured")


class FakeSettings:
    def __init__(self, values):
        self.values = dict(values)

    def get(self, key, default=None):
        return self.values.get(key, default)


class FakeEnvOps:
    def __init__(self, *, detect=None, install=None, packages=None):
        self.calls = []
        self.detect_result = detect if detect is not None else {
            "path": "python.exe", "ok": True, "error": ""}
        self.install_result = install if install is not None else {"ok": True, "log": ""}
        self.packages_result = packages if packages is not None else {
            "ok": True, "packages": {}, "error": ""}

    def detect_python(self, facade, cfg=None):
        self.calls.append(("detect_python", cfg is not None))
        return dict(self.detect_result)

    def install_requirements(self, facade, python, req_path, *, handle=None, allow_downgrade=False):
        self.calls.append(("install_requirements", str(python), str(req_path), allow_downgrade))
        return dict(self.install_result)

    def package_versions(self, facade, python, handle=None):
        self.calls.append(("package_versions", str(python)))
        return dict(self.packages_result)


class FakeSnapshot:
    def __init__(self):
        self.calls = []

    def snapshot_for_auto(self, facade, note, handle=None):
        self.calls.append(note)
        return {"id": "snap-1", "note": note}


class NodeOpsTestBase(unittest.TestCase):
    def setUp(self):
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        base = Path(self.stack.enter_context(tempfile.TemporaryDirectory(prefix="node-ops-test-")))
        self.base = base
        self.home = base / "home"
        self.home.mkdir()
        self.app = base / "app"
        self.app.mkdir()
        self.comfy = base / "ComfyUI"
        self.custom = self.comfy / "custom_nodes"
        self.custom.mkdir(parents=True)
        env = {"AGENT_BRIDGE_ROOT": str(self.app), "AGENT_BRIDGE_HOME": str(self.home)}
        self.stack.enter_context(patch.dict(os.environ, env))
        self.cfg_path = self.home / "config.json"
        self.cfg_path.write_text(json.dumps({
            "comfy_dir": str(self.comfy),
            "comfy_url": "http://127.0.0.1:9",
        }), encoding="utf-8")
        for target, attr, value in (
            (config, "ROOT", self.app),
            (config, "_data_root", None),
            (config, "_cache", None),
            (config, "_active_path", None),
            (config, "CONFIG_PATH", self.cfg_path),
        ):
            self.stack.enter_context(patch.object(target, attr, value))
        config._cache = None
        self.facade = FakeFacade()
        self.installed_path = config.state_dir("node_ops") / "installed.json"

    def make_node(self, name, *, disabled=False, git=True, requirements=None, filename="init.py"):
        dirname = name + (".disabled" if disabled else "")
        path = self.custom / dirname
        path.mkdir(parents=True, exist_ok=True)
        if git:
            (path / ".git").mkdir(exist_ok=True)
        if filename:
            (path / filename).write_text("# node\n", encoding="utf-8")
        if requirements is not None:
            (path / "requirements.txt").write_text(requirements, encoding="utf-8")
        return path

    def write_installed(self, entries):
        node_ops._save_installed(entries)

    def read_installed(self):
        return json.loads(self.installed_path.read_text(encoding="utf-8"))


class ScanAndLogTests(NodeOpsTestBase):
    def test_scan_nodes_git_fields_disabled_and_hidden(self):
        self.make_node("git_node", requirements="numpy==1.0\n")
        self.make_node("disabled_node", disabled=True, git=False, requirements="requests\n")
        self.make_node("git_noremote")
        self.make_node("plain_node", git=False)
        (self.custom / ".hidden").mkdir()
        (self.custom / "not_a_dir.txt").write_text("x", encoding="utf-8")

        def fake_git(repo, args, **_kwargs):
            name = Path(repo).name
            args = list(args)
            if args == ["rev-parse", "HEAD"]:
                return git_result(stdout="abc123\n")
            if args == ["rev-parse", "--abbrev-ref", "HEAD"]:
                return git_result(stdout="main\n")
            if args == ["rev-parse", "--is-shallow-repository"]:
                return git_result(stdout="false\n")
            if args == ["remote", "get-url", "origin"]:
                if name == "git_noremote":
                    return git_result(rc=1, stderr="no remote")
                return git_result(stdout=REPO + ".git\n")
            if args == ["status", "--porcelain"]:
                if name == "git_node":
                    return git_result(stdout=" M file.py\n")
                return git_result(stdout="")
            return git_result(rc=1, stderr="unexpected")

        with patch.object(node_ops, "_git", side_effect=fake_git):
            result = node_ops.scan_nodes(facade=self.facade)
        self.assertTrue(result["exists"])
        self.assertEqual(result["custom_nodes_dir"], str(self.custom))
        names = [n["name"] for n in result["nodes"]]
        self.assertEqual(names, ["disabled_node", "git_node", "git_noremote", "plain_node"])
        by_name = {n["name"]: n for n in result["nodes"]}
        self.assertFalse(by_name["disabled_node"]["enabled"])
        self.assertTrue(by_name["disabled_node"]["has_requirements"])
        self.assertFalse(by_name["disabled_node"]["is_git"])
        self.assertIsNone(by_name["disabled_node"]["commit"])
        plain = by_name["plain_node"]
        self.assertFalse(plain["is_git"])
        self.assertIsNone(plain["commit"])
        self.assertIsNone(plain["remote"])
        self.assertFalse(plain["dirty"])
        self.assertEqual(plain["dirty_count"], 0)
        git_node = by_name["git_node"]
        self.assertTrue(git_node["is_git"])
        self.assertTrue(git_node["enabled"])
        self.assertEqual(git_node["commit"], "abc123")
        self.assertEqual(git_node["branch"], "main")
        self.assertEqual(git_node["remote"], REPO + ".git")
        self.assertTrue(git_node["dirty"])
        self.assertEqual(git_node["dirty_count"], 1)
        self.assertTrue(git_node["has_requirements"])
        self.assertIsNone(by_name["git_noremote"]["remote"])
        self.assertNotIn("error", git_node)

    def test_scan_nodes_missing_comfy_and_permission_error(self):
        missing = self.base / "not-there"
        result = node_ops.scan_nodes(comfy_dir=str(missing), facade=self.facade)
        self.assertFalse(result["exists"])
        self.assertIn("不存在", result["reason"])
        self.assertEqual(result["nodes"], [])

        self.make_node("locked_node")
        denied = FakeFacade(git=False)
        with patch.object(node_ops, "_git", side_effect=lambda repo, args, **kw: denied.git(args)):
            result = node_ops.scan_nodes(facade=denied)
        self.assertTrue(result["exists"])
        self.assertEqual(len(result["nodes"]), 1)
        self.assertTrue(result["nodes"][0]["is_git"])
        self.assertTrue(result["nodes"][0].get("error"))

    def test_parse_startup_log(self):
        text = "\n".join([
            "Starting ComfyUI",
            "IMPORT FAILED: ComfyUI-Broken",
            "IMPORT FAILED: ComfyUI-Broken",
            "Cannot import /tmp/custom_nodes/ComfyUI-Foo module for custom nodes: No module named 'numpy'",
            "ModuleNotFoundError: No module named 'requests'",
            "ModuleNotFoundError: No module named 'requests'",
            "Ready at http://127.0.0.1:8188",
            "IMPORT FAILED: /tmp/custom_nodes/Bar/__init__.py",
        ])
        parsed = node_ops.parse_startup_log(text)
        self.assertEqual(parsed["line_count"], 8)
        names = [item["name"] for item in parsed["failed"]]
        self.assertEqual(names.count("ComfyUI-Broken"), 1)
        self.assertIn("ComfyUI-Foo", names)
        self.assertIn("Bar", names)
        foo = next(item for item in parsed["failed"] if item["name"] == "ComfyUI-Foo")
        self.assertIn("/tmp/custom_nodes/ComfyUI-Foo", foo["path"])
        mods = [m["module"] for m in parsed["missing_modules"]]
        self.assertEqual(mods, ["numpy", "requests"])
        for item in parsed["failed"]:
            self.assertNotIn("http", str(item.get("name", "")).lower())
        # 输入上限与条数上限
        many = "\n".join(f"IMPORT FAILED: Node{i}" for i in range(150))
        capped = node_ops.parse_startup_log(many)
        self.assertEqual(len(capped["failed"]), 100)
        huge = "x" * (node_ops.MAX_LOG_BYTES + 5000)
        self.assertLessEqual(node_ops.parse_startup_log(huge)["line_count"], 1)


class CatalogTests(NodeOpsTestBase):
    def test_catalog_import_validation_and_exact_mapping(self):
        self.assertEqual(node_ops.load_node_catalog()["count"], 0)
        catalog_file = config.state_dir("node_ops") / "catalog.json"

        bad_payloads = [
            "{broken",
            json.dumps({"node_classes": {"A": {
                "repo": "https://" + "user" + ":" + "pass@" + "github.com/a/b"}}}),
            json.dumps({"https://github.com/a/b": {"nodes": ["bad class!"]}}),
            json.dumps({"https://github.com/a/b": {"title": "no nodes"}}),
            json.dumps({"node_classes": {f"C{i}": {"repo": "https://github.com/a/b"} for i in range(5001)}}),
        ]
        for payload in bad_payloads:
            with self.assertRaises(CliError):
                node_ops.import_node_catalog(payload)
            self.assertFalse(catalog_file.exists())

        raw = json.dumps({
            REPO: {"title": "Tools", "nodes": ["ClassA", "ClassB"]},
            REPO2: [["ClassC"], {"title": "Other"}],
            "ClassD": "https://github.com/owner/D.git",
        })
        result = node_ops.import_node_catalog(raw)
        self.assertTrue(result["ok"])
        self.assertEqual(result["count"], 4)
        self.assertTrue(catalog_file.exists())

        loaded = node_ops.load_node_catalog()
        self.assertEqual(loaded["count"], 4)
        self.assertEqual(loaded["node_classes"]["ClassA"]["repo"], REPO)
        self.assertEqual(loaded["node_classes"]["ClassD"]["repo"], "https://github.com/owner/D.git")

        mapped = node_ops.map_missing_nodes(["ClassA", "Unknown", "ClassA", "Class"], catalog=loaded)
        self.assertEqual([m["class_name"] for m in mapped], ["ClassA", "Unknown", "Class"])
        self.assertEqual(mapped[0]["confidence"], "catalog_exact")
        self.assertEqual(mapped[0]["repo"], REPO)
        self.assertIsNone(mapped[1]["repo"])
        self.assertEqual(mapped[1]["confidence"], "unknown")
        self.assertIsNone(mapped[2]["repo"])
        self.assertEqual(mapped[2]["confidence"], "unknown")

    def test_catalog_explicit_schema_and_package(self):
        raw = json.dumps({"node_classes": {
            "FooNode": {"repo": REPO, "package": "pkg-name"},
            "BarNode": REPO2,
        }})
        node_ops.import_node_catalog(raw)
        mapped = node_ops.map_missing_nodes(["FooNode", "BarNode"])
        self.assertEqual(mapped[0]["suggested"], "pkg-name")
        self.assertEqual(mapped[1]["confidence"], "catalog_exact")


class InstallTests(NodeOpsTestBase):
    def _patch_clone(self, *, requirements=None, create=True, fail=False):
        calls = []

        def fake_clone(url, dest, *, branch=None, tag=None, depth=None, handle=None, **kwargs):
            calls.append({"url": url, "dest": Path(dest), "branch": branch, "tag": tag,
                          "depth": depth, "handle": handle})
            dest = Path(dest)
            if create:
                dest.mkdir(parents=True, exist_ok=False)
                (dest / ".git").mkdir()
                if requirements is not None:
                    (dest / "requirements.txt").write_text(requirements, encoding="utf-8")
            if fail:
                raise CliError("git_failed", "clone failed")
            return {"ok": True, "dest": str(dest)}

        return calls, patch.object(node_ops.gitmirror, "git_clone", side_effect=fake_clone)

    def test_install_rejects_existing_bad_name_and_missing_custom_nodes(self):
        self.make_node("existing", git=False)
        with self.assertRaises(CliError) as ctx:
            node_ops.install_node(REPO, name="existing", facade=self.facade)
        self.assertEqual(ctx.exception.code, "already_exists")
        for bad in ("../evil", "CON", "x.disabled", "a/b", ".hidden", "bad:name"):
            with self.assertRaises(CliError):
                node_ops.install_node(REPO, name=bad, facade=self.facade)

        other = self.base / "OtherComfy"
        other.mkdir()
        with self.assertRaises(CliError) as ctx:
            node_ops.install_node(REPO, facade=self.facade, comfy_dir=str(other))
        self.assertIn("custom_nodes", ctx.exception.message)

        denied = FakeFacade(git=False)
        with self.assertRaises(PluginPermissionDenied):
            node_ops.install_node(REPO, facade=denied)

    def test_install_success_with_failed_deps_keeps_source(self):
        calls, clone_patch = self._patch_clone(requirements="numpy==1.0\n")
        env = FakeEnvOps(install={"ok": False, "error": "wheel build failed"})
        snap = FakeSnapshot()
        env_mod = types.ModuleType("agentbridge.env_ops")
        for attr in ("detect_python", "install_requirements", "package_versions"):
            setattr(env_mod, attr, getattr(env, attr))
        snap_mod = types.ModuleType("agentbridge.env_snapshot")
        snap_mod.snapshot_for_auto = snap.snapshot_for_auto
        with clone_patch, \
                patch.object(node_ops, "_git", return_value=git_result(stdout="deadbeef\n")), \
                patch.dict(sys.modules, {"agentbridge.env_ops": env_mod,
                                         "agentbridge.env_snapshot": snap_mod}):
            result = node_ops.install_node(REPO, name="Tools", facade=self.facade, depth=2)
        self.assertTrue(result["ok"])
        self.assertEqual(result["name"], "Tools")
        self.assertEqual(result["commit"], "deadbeef")
        self.assertEqual(result["deps_status"], "failed")
        self.assertIn("wheel build failed", result["deps_error"])
        self.assertTrue((self.custom / "Tools").is_dir())
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["depth"], 2)
        self.assertTrue(snap.calls and "安装节点 Tools" in snap.calls[0])
        state = self.read_installed()["Tools"]
        self.assertEqual(state["deps_status"], "failed")
        self.assertEqual(state["commit"], "deadbeef")
        self.assertIn("wheel build failed", state["deps_error"])

    def test_install_success_deps_ok_and_no_requirements_and_name_derived(self):
        env = FakeEnvOps(install={"ok": True})
        env_mod = types.ModuleType("agentbridge.env_ops")
        for attr in ("detect_python", "install_requirements", "package_versions"):
            setattr(env_mod, attr, getattr(env, attr))
        snap_mod = types.ModuleType("agentbridge.env_snapshot")
        snap_mod.snapshot_for_auto = lambda facade, note, handle=None: None
        calls, clone_patch = self._patch_clone(requirements="numpy==1.0\n")
        with clone_patch, \
                patch.object(node_ops, "_git", return_value=git_result(stdout="c0ffee\n")), \
                patch.dict(sys.modules, {"agentbridge.env_ops": env_mod,
                                         "agentbridge.env_snapshot": snap_mod}):
            result = node_ops.install_node("https://github.com/owner/MyNode.git",
                                           branch="dev", facade=self.facade)
        self.assertEqual(result["name"], "MyNode")
        self.assertEqual(calls[0]["dest"].name, "MyNode")
        self.assertEqual(calls[0]["branch"], "dev")
        self.assertEqual(result["deps_status"], "ok")
        self.assertEqual(self.read_installed()["MyNode"]["deps_status"], "ok")

        calls2, clone_patch2 = self._patch_clone(requirements=None)
        with clone_patch2, \
                patch.object(node_ops, "_git", return_value=git_result(stdout="aaa\n")), \
                patch.dict(sys.modules, {"agentbridge.env_snapshot": snap_mod}):
            result2 = node_ops.install_node(REPO, name="NoReq", ref="v1.2.3",
                                            depth=0, facade=self.facade, auto_snapshot=False)
        self.assertEqual(result2["deps_status"], "absent")
        self.assertIsNone(calls2[0]["depth"])
        self.assertEqual(calls2[0]["branch"], "v1.2.3")
        self.assertEqual(self.read_installed()["NoReq"]["ref"], "v1.2.3")

    def test_install_clone_failure_cleans_partial_dir(self):
        calls, clone_patch = self._patch_clone(requirements="numpy\n", fail=True)
        snap_mod = types.ModuleType("agentbridge.env_snapshot")
        snap_mod.snapshot_for_auto = lambda facade, note, handle=None: None
        with clone_patch, patch.dict(sys.modules, {"agentbridge.env_snapshot": snap_mod}):
            with self.assertRaises(CliError) as ctx:
                node_ops.install_node(REPO, name="Broken", facade=self.facade)
        self.assertEqual(ctx.exception.code, "git_failed")
        self.assertFalse((self.custom / "Broken").exists())
        self.assertNotIn("Broken", self.read_installed() if self.installed_path.exists() else {})
        self.assertTrue(calls)


class DependencyAndLifecycleTests(NodeOpsTestBase):
    def test_retry_node_deps_updates_state(self):
        self.make_node("dep_node", git=False, requirements="numpy==1.0\n")
        self.write_installed({"dep_node": {
            "repo_url": REPO, "installed_at": "t0", "commit": "abc",
            "branch": None, "ref": None, "deps_status": "failed", "deps_error": "old"}})
        snap_mod = types.ModuleType("agentbridge.env_snapshot")
        snap_mod.snapshot_for_auto = lambda facade, note, handle=None: None
        ok_env = FakeEnvOps(install={"ok": True})
        env_mod = types.ModuleType("agentbridge.env_ops")
        for attr in ("detect_python", "install_requirements", "package_versions"):
            setattr(env_mod, attr, getattr(ok_env, attr))
        with patch.dict(sys.modules, {"agentbridge.env_ops": env_mod,
                                      "agentbridge.env_snapshot": snap_mod}):
            result = node_ops.retry_node_deps("dep_node", facade=self.facade)
        self.assertEqual(result["deps_status"], "ok")
        self.assertEqual(self.read_installed()["dep_node"]["deps_status"], "ok")
        self.assertEqual(self.read_installed()["dep_node"]["deps_error"], "")

        bad_env = FakeEnvOps(install={"ok": False, "error": "network down"})
        env_mod2 = types.ModuleType("agentbridge.env_ops")
        for attr in ("detect_python", "install_requirements", "package_versions"):
            setattr(env_mod2, attr, getattr(bad_env, attr))
        with patch.dict(sys.modules, {"agentbridge.env_ops": env_mod2,
                                      "agentbridge.env_snapshot": snap_mod}):
            result2 = node_ops.retry_node_deps("dep_node", facade=self.facade)
        self.assertEqual(result2["deps_status"], "failed")
        self.assertIn("network down", result2["deps_error"])
        self.assertEqual(self.read_installed()["dep_node"]["deps_status"], "failed")

    def test_remove_archives_instead_of_deleting_and_requires_confirm(self):
        path = self.make_node("keep_node", git=False, filename="precious.txt")
        self.write_installed({"keep_node": {"repo_url": REPO, "deps_status": "ok"}})
        with self.assertRaises(CliError):
            node_ops.remove_node("keep_node", confirm=False, facade=self.facade)
        result = node_ops.remove_node("keep_node", confirm=True, facade=self.facade)
        self.assertTrue(result["ok"])
        self.assertFalse(path.exists())
        archive = Path(result["archive"])
        self.assertTrue(archive.is_dir())
        self.assertEqual((archive / "precious.txt").read_text(encoding="utf-8"), "# node\n")
        self.assertIn("node_ops_archive", archive.parent.name)
        self.assertNotIn("keep_node", self.read_installed())
        with self.assertRaises(CliError):
            node_ops.remove_node("keep_node", confirm=True, facade=self.facade)
        with self.assertRaises(CliError):
            node_ops.remove_node("../escape", confirm=True, facade=self.facade)

        self.make_node("off_node", disabled=True, git=False)
        result2 = node_ops.remove_node("off_node", confirm=True, facade=self.facade)
        self.assertFalse((self.custom / "off_node.disabled").exists())
        self.assertTrue(Path(result2["archive"]).is_dir())

    def test_toggle_renames_directory_only(self):
        path = self.make_node("toggle_node", git=False, filename="a.txt")
        with self.assertRaises(CliError):
            node_ops.set_node_enabled("toggle_node", False, confirm=False, facade=self.facade)
        off = node_ops.set_node_enabled("toggle_node", False, confirm=True, facade=self.facade)
        self.assertTrue(off["ok"])
        self.assertFalse(off["enabled"])
        self.assertEqual(off["name"], "toggle_node")
        self.assertEqual(off["name_on_disk"], "toggle_node.disabled")
        self.assertFalse(path.exists())
        disabled_path = self.custom / "toggle_node.disabled"
        self.assertTrue(disabled_path.is_dir())
        self.assertEqual((disabled_path / "a.txt").read_text(encoding="utf-8"), "# node\n")
        noop = node_ops.set_node_enabled("toggle_node", False, confirm=True, facade=self.facade)
        self.assertFalse(noop["changed"])
        on = node_ops.set_node_enabled("toggle_node", True, confirm=True, facade=self.facade)
        self.assertTrue(on["enabled"])
        self.assertEqual(on["name_on_disk"], "toggle_node")
        self.assertTrue((self.custom / "toggle_node" / "a.txt").exists())

        self.make_node("dup", git=False)
        self.make_node("dup", disabled=True, git=False)
        with self.assertRaises(CliError) as ctx:
            node_ops.set_node_enabled("dup", True, confirm=True, facade=self.facade)
        self.assertEqual(ctx.exception.code, "conflict")


class UpdateRollbackTests(NodeOpsTestBase):
    def test_check_updates_reports_behind_and_errors_per_node(self):
        self.make_node("ga")
        self.make_node("gb")

        def fake_git(repo, args, **_kwargs):
            name = Path(repo).name
            args = list(args)
            if args == ["rev-parse", "HEAD"]:
                return git_result(stdout="head-" + name + "\n")
            if args == ["rev-parse", "--abbrev-ref", "HEAD"]:
                return git_result(stdout="main\n")
            if args == ["rev-parse", "--is-shallow-repository"]:
                return git_result(stdout="false\n")
            if args == ["remote", "get-url", "origin"]:
                return git_result(stdout=REPO + ".git\n")
            if args == ["status", "--porcelain"]:
                return git_result(stdout="")
            if args == ["rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}"]:
                if name == "gb":
                    return git_result(rc=1, stderr="no upstream")
                return git_result(stdout="origin/main\n")
            if args[:2] == ["rev-list", "--count"]:
                if name == "gb":
                    return git_result(rc=128, stderr="fatal: ambiguous argument 'HEAD..@{u}'")
                return git_result(stdout="2\n")
            if args[:2] == ["log", "--oneline"]:
                return git_result(stdout="aaa fix\nbbb feat\n")
            return git_result(rc=1, stderr="unexpected")

        fetches = []
        with patch.object(node_ops, "_git", side_effect=fake_git), \
                patch.object(node_ops.gitmirror, "git_fetch",
                             side_effect=lambda repo, **kw: fetches.append(Path(repo).name) or {"ok": True}):
            result = node_ops.check_updates(facade=self.facade)
        by_name = {item["name"]: item for item in result["items"]}
        self.assertEqual(by_name["ga"]["behind"], 2)
        self.assertEqual(by_name["ga"]["commits"], ["aaa fix", "bbb feat"])
        self.assertFalse(by_name["ga"]["dirty"])
        self.assertIn("未设置上游分支", by_name["gb"]["error"])
        self.assertEqual(set(fetches), {"ga", "gb"})

        missing = node_ops.check_updates(["nope"], facade=self.facade)
        self.assertIn("error", missing["items"][0])

    def test_update_node_guards_dirty_and_success(self):
        self.make_node("un")
        self.write_installed({"un": {"repo_url": REPO, "commit": "old111",
                                     "deps_status": "ok"}})
        with self.assertRaises(CliError) as ctx:
            node_ops.update_node("un", confirm=False, facade=self.facade)
        self.assertEqual(ctx.exception.code, "bad_param")

        with patch.object(node_ops, "check_comfy_running", return_value=True):
            with self.assertRaises(CliError) as ctx:
                node_ops.update_node("un", confirm=True, facade=self.facade)
        self.assertEqual(ctx.exception.code, "comfy_running")
        self.assertIn("请先停止 ComfyUI", ctx.exception.message)

        def dirty_git(repo, args, **_kwargs):
            args = list(args)
            if args == ["status", "--porcelain"]:
                return git_result(stdout=" M local.py\n")
            return git_result(stdout="x\n")

        with patch.object(node_ops, "check_comfy_running", return_value=False), \
                patch.object(node_ops, "_git", side_effect=dirty_git):
            with self.assertRaises(CliError) as ctx:
                node_ops.update_node("un", confirm=True, facade=self.facade)
        self.assertEqual(ctx.exception.code, "dirty_worktree")
        self.assertEqual(ctx.exception.data["files"], ["M local.py"])

        merged = {"done": False}
        snap = FakeSnapshot()
        snap_mod = types.ModuleType("agentbridge.env_snapshot")
        snap_mod.snapshot_for_auto = snap.snapshot_for_auto

        def ok_git(repo, args, **_kwargs):
            args = list(args)
            if args == ["status", "--porcelain"]:
                return git_result(stdout="")
            if args == ["rev-parse", "HEAD"]:
                return git_result(stdout=("new222\n" if merged["done"] else "old111\n"))
            if args == ["rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}"]:
                return git_result(stdout="origin/main\n")
            if args == ["merge", "--ff-only", "@{u}"]:
                merged["done"] = True
                return git_result(stdout="Fast-forward\n")
            return git_result(rc=1, stderr="unexpected")

        fetches = []
        with patch.object(node_ops, "check_comfy_running", return_value=False), \
                patch.object(node_ops, "_git", side_effect=ok_git), \
                patch.object(node_ops.gitmirror, "git_fetch",
                             side_effect=lambda repo, **kw: fetches.append(str(repo)) or {"ok": True}), \
                patch.dict(sys.modules, {"agentbridge.env_snapshot": snap_mod}):
            result = node_ops.update_node("un", confirm=True, facade=self.facade)
        self.assertTrue(result["ok"])
        self.assertEqual(result["from"], "old111")
        self.assertEqual(result["to"], "new222")
        state = self.read_installed()["un"]
        self.assertEqual(state["commit"], "new222")
        self.assertEqual(state["previous_commit"], "old111")
        self.assertTrue(fetches)
        self.assertTrue(snap.calls and "更新节点 un" in snap.calls[0])

    def test_update_stops_before_fetch_on_snapshot_failure(self):
        self.make_node("unchanged")
        with patch.object(node_ops, "check_comfy_running", return_value=False),                 patch.object(node_ops, "_dirty_files", return_value=[]),                 patch("agentbridge.env_snapshot.snapshot_for_auto", return_value=None),                 patch.object(node_ops.gitmirror, "git_fetch") as fetch:
            with self.assertRaises(CliError) as ctx:
                node_ops.update_node("unchanged", confirm=True, facade=self.facade)
        self.assertEqual(ctx.exception.code, "safety_snapshot_failed")
        fetch.assert_not_called()
        self.assertFalse(self.installed_path.exists())

    def test_update_node_failure_keeps_commit(self):
        self.make_node("uf")
        self.write_installed({"uf": {"repo_url": REPO, "commit": "old111"}})

        def fail_git(repo, args, **_kwargs):
            args = list(args)
            if args == ["status", "--porcelain"]:
                return git_result(stdout="")
            if args == ["rev-parse", "HEAD"]:
                return git_result(stdout="old111\n")
            if args == ["rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}"]:
                return git_result(stdout="origin/main\n")
            if args == ["merge", "--ff-only", "@{u}"]:
                return git_result(rc=1, stderr="Not possible to fast-forward")
            return git_result(rc=1, stderr="unexpected")

        with patch.object(node_ops, "check_comfy_running", return_value=False), \
                patch.object(node_ops, "_git", side_effect=fail_git), \
                patch.object(node_ops.gitmirror, "git_fetch", return_value={"ok": True}):
            with self.assertRaises(CliError) as ctx:
                node_ops.update_node("uf", confirm=True, facade=self.facade)
        self.assertEqual(ctx.exception.code, "update_failed")
        state = self.read_installed()["uf"]
        self.assertEqual(state["commit"], "old111")
        self.assertEqual(state["previous_commit"], "old111")

    def test_rollback_default_commit_dirty_guard_and_checkout(self):
        self.make_node("rb")
        self.write_installed({"rb": {"repo_url": REPO, "commit": "new222",
                                     "previous_commit": "old111"}})
        with self.assertRaises(CliError):
            node_ops.rollback_node("rb", confirm=False, facade=self.facade)
        with patch.object(node_ops, "check_comfy_running", return_value=True):
            with self.assertRaises(CliError) as ctx:
                node_ops.rollback_node("rb", confirm=True, facade=self.facade)
        self.assertIn("请先停止 ComfyUI", ctx.exception.message)

        current = {"commit": "new222"}
        checkouts = []

        def rollback_git(repo, args, **_kwargs):
            args = list(args)
            if args == ["status", "--porcelain"]:
                return git_result(stdout=" M dirty.py\n")
            if args == ["rev-parse", "HEAD"]:
                return git_result(stdout=current["commit"] + "\n")
            if args[:2] == ["checkout", "--force"]:
                checkouts.append(args[2])
                current["commit"] = "old111"
                return git_result(stdout="")
            return git_result(rc=1, stderr="unexpected")

        with patch.object(node_ops, "check_comfy_running", return_value=False), \
                patch.object(node_ops, "_git", side_effect=rollback_git):
            with self.assertRaises(CliError) as ctx:
                node_ops.rollback_node("rb", confirm=True, facade=self.facade)
        self.assertEqual(ctx.exception.code, "dirty_worktree")

        snap = FakeSnapshot()
        snap_mod = types.ModuleType("agentbridge.env_snapshot")
        snap_mod.snapshot_for_auto = snap.snapshot_for_auto
        with patch.object(node_ops, "check_comfy_running", return_value=False), \
                patch.object(node_ops, "_git", side_effect=rollback_git), \
                patch.dict(sys.modules, {"agentbridge.env_snapshot": snap_mod}):
            result = node_ops.rollback_node("rb", confirm=True, allow_overwrite_local=True,
                                            facade=self.facade)
        self.assertTrue(result["ok"])
        self.assertEqual(result["from"], "new222")
        self.assertEqual(result["to"], "old111")
        self.assertEqual(checkouts[-1], "old111")
        state = self.read_installed()["rb"]
        self.assertEqual(state["commit"], "old111")
        self.assertEqual(state["previous_commit"], "new222")
        self.assertTrue(snap.calls)

        with patch.object(node_ops, "check_comfy_running", return_value=False), \
                patch.object(node_ops, "_git", side_effect=rollback_git):
            with self.assertRaises(CliError):
                node_ops.rollback_node("rb", commit="--force", confirm=True, facade=self.facade)


class DependencyScanAndDiagnosticsTests(NodeOpsTestBase):
    def test_dependency_scan_conflicts_missing_and_env_degradation(self):
        self.make_node("alpha", git=False, requirements="numpy==1.26.4\nrequests>=2.0\ntorch>=2.0\n")
        self.make_node("beta", git=False, requirements="numpy==2.0.0\nrequests>=2.0\nnotreal\n")
        self.make_node("gamma", disabled=True, git=False, requirements="numpy==9.9.9\n")
        env = FakeEnvOps(packages={
            "ok": True, "packages": {"numpy": "1.26.4", "requests": "2.31.0", "torch": "2.2.0"},
            "error": ""})
        env_mod = types.ModuleType("agentbridge.env_ops")
        for attr in ("detect_python", "install_requirements", "package_versions"):
            setattr(env_mod, attr, getattr(env, attr))
        with patch.dict(sys.modules, {"agentbridge.env_ops": env_mod}):
            result = node_ops.dependency_scan(facade=self.facade)
        self.assertTrue(result["installed"])
        by_name = {n["name"]: n for n in result["nodes"]}
        self.assertEqual(sorted(by_name), ["alpha", "beta"])
        self.assertEqual(by_name["alpha"]["missing"], [])
        self.assertEqual(by_name["beta"]["missing"], ["notreal"])
        alpha_reqs = {r["name"]: r for r in by_name["alpha"]["requirements"]}
        beta_reqs = {r["name"]: r for r in by_name["beta"]["requirements"]}
        self.assertTrue(alpha_reqs["numpy"].get("ok"))
        self.assertFalse(beta_reqs["numpy"].get("ok"))
        self.assertTrue(beta_reqs["requests"].get("ok"))
        conflicts = {c["package"]: c for c in result["conflicts"]}
        self.assertIn("numpy", conflicts)
        nodes_in_conflict = {v["node"] for v in conflicts["numpy"]["versions"]}
        self.assertEqual(nodes_in_conflict, {"alpha", "beta"})
        self.assertIn("numpy", conflicts["numpy"]["message"])

        with patch.object(node_ops, "_env_ops_module", return_value=(None, "env ops missing")):
            degraded = node_ops.dependency_scan(facade=self.facade)
        self.assertFalse(degraded["installed"])
        self.assertIn("env ops missing", degraded["environment_error"])
        self.assertTrue(degraded["conflicts"])

    def test_dependency_scan_incompatible_ranges(self):
        self.make_node("c1", git=False, requirements="foo>=2.0\nbar~=1.4\n")
        self.make_node("c2", git=False, requirements="foo<1.5\nbar<1.4\n")
        with patch.object(node_ops, "_env_ops_module", return_value=(None, "no env")):
            result = node_ops.dependency_scan(facade=self.facade)
        packages = {c["package"] for c in result["conflicts"]}
        self.assertIn("foo", packages)
        self.assertIn("bar", packages)

    def test_startup_diagnostics_matches_nodes_and_reads_log(self):
        path = self.make_node("bad_node", disabled=True, git=False)
        text = "\n".join([
            "IMPORT FAILED: bad_node",
            "Cannot import " + str(path) + " module for custom nodes: No module named 'safetensors'",
        ])
        diag = node_ops.startup_diagnostics(text=text, facade=self.facade)
        self.assertEqual(len(diag["failed"]), 2)
        matched = [item for item in diag["nodes_with_errors"] if item["node"] == "bad_node"]
        self.assertTrue(matched)
        self.assertFalse(matched[0]["enabled"])
        self.assertEqual([m["module"] for m in diag["missing_modules"]], ["safetensors"])

        logs = config.state_dir("logs")
        log_file = logs / "comfy_run_20260101_000000_000000.log"
        log_file.write_text("IMPORT FAILED: logged_node\n", encoding="utf-8")
        diag2 = node_ops.startup_diagnostics(facade=self.facade)
        self.assertEqual(diag2["log_name"], log_file.name)
        self.assertTrue(any(f["name"] == "logged_node" for f in diag2["failed"]))


class PluginRegistrationTests(NodeOpsTestBase):
    class FakeHandle:
        pass

    class FakeCtx:
        def __init__(self):
            self.routes = {}
            self.capabilities = {}
            self.statics = []
            self.panels = []
            self.services = {}
            self.emitted = []
            self.tasks = []
            self.role = None
            self.loopback = True
            self.settings = FakeSettings({"auto_snapshot": True, "default_depth": 1})
            self.facade = FakeFacade()

        def register_route(self, method, path, handler):
            self.routes[(method, path)] = handler

        def register_static(self, prefix, subdir="static"):
            self.statics.append((prefix, subdir))

        def register_panel(self, panel):
            self.panels.append(panel)

        def register_capability(self, name, handler, **kwargs):
            self.capabilities[name] = dict(handler=handler, **kwargs)

        def provide_service(self, name, provider):
            self.services[name] = provider

        def emit(self, event, payload=None):
            self.emitted.append((event, payload))
            return 1

        def run_task(self, title, fn, **kwargs):
            self.tasks.append((title, fn, kwargs))
            return {"id": "task-1", "title": title, "status": "queued",
                    "cancellable": True, "progress": 0, "detail": "",
                    "meta": kwargs.get("meta") or {}}

        def current_role(self):
            return self.role

        def is_loopback(self):
            return self.loopback

        def current_remote(self):
            return "127.0.0.1" if self.role else None

    def _load_plugin(self, ctx):
        path = ROOT / "plugins" / "node_manager" / "plugin.py"
        spec = importlib.util.spec_from_file_location("node_manager_plugin_under_test", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        module.setup(ctx)
        return module

    def test_manifest_route_capability_registration(self):
        manifest = json.loads((ROOT / "plugins" / "node_manager" / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["id"], "node_manager")
        self.assertEqual(manifest["api"], 2)
        self.assertEqual(manifest["min_framework_version"], "0.21.8")
        perms = permissions.validate_permissions(manifest["permissions"])
        self.assertEqual(set(perms["fs"]), {"read", "write"})
        self.assertTrue(perms["git"])
        self.assertTrue(perms["python"])
        self.assertTrue(perms["storage"])
        self.assertEqual(set(perms["http"]), {"https://raw.githubusercontent.com", "https://github.com"})
        schema = plugin_settings.validate_schema(manifest["settings"])
        self.assertGreaterEqual(len(schema), 2)
        self.assertEqual({s["id"] for s in schema}, {"default_depth", "auto_snapshot"})

        prepared, entry = plugins._prepare(ROOT / "plugins" / "node_manager")
        self.assertEqual(prepared.plugin_id, "node_manager")
        self.assertEqual(entry.name, "plugin.py")
        self.assertEqual(prepared.permissions, perms)
        self.assertEqual({s["id"] for s in prepared.settings_schema}, {"default_depth", "auto_snapshot"})

        ctx = self.FakeCtx()
        self._load_plugin(ctx)
        self.assertEqual(ctx.panels, [{"id": "node_manager", "title": "节点管理", "icon": "🧩", "order": 36}])
        self.assertEqual(ctx.statics, [("/plugin/node_manager", "static")])
        expected_routes = {
            ("GET", "/api/node_manager/status"),
            ("GET", "/api/node_manager/catalog"),
            ("POST", "/api/node_manager/catalog/import"),
            ("POST", "/api/node_manager/missing/map"),
            ("POST", "/api/node_manager/missing/check"),
            ("POST", "/api/node_manager/updates"),
            ("POST", "/api/node_manager/install"),
            ("POST", "/api/node_manager/retry-deps"),
            ("POST", "/api/node_manager/toggle"),
            ("POST", "/api/node_manager/remove"),
            ("POST", "/api/node_manager/update"),
            ("POST", "/api/node_manager/rollback"),
            ("POST", "/api/node_manager/deps/scan"),
        }
        self.assertEqual(set(ctx.routes), expected_routes)
        for (_method, path), handler in ctx.routes.items():
            self.assertTrue(getattr(handler, "local_browser_only", False), path)
        self.assertIn("node.manager", ctx.services)
        for name in ("nodes.scan", "nodes.startup_report", "nodes.map",
                     "nodes.install", "nodes.update", "nodes.rollback"):
            self.assertIn(name, ctx.capabilities)
            cap = ctx.capabilities[name]
            self.assertTrue(cap["admin_only"], name)
            self.assertEqual(cap["scope"], "local", name)
        for name in ("nodes.scan", "nodes.startup_report", "nodes.map"):
            self.assertEqual(ctx.capabilities[name]["kind"], "inventory")
        for name in ("nodes.install", "nodes.update", "nodes.rollback"):
            self.assertEqual(ctx.capabilities[name]["kind"], "action")

        status = ctx.routes[("GET", "/api/node_manager/status")]
        for role, loopback in ((None, True), ("viewer", True), ("admin", False)):
            ctx.role, ctx.loopback = role, loopback
            with self.assertRaises(CliError) as error:
                status({}, None)
            self.assertEqual(error.exception.code, "forbidden")
        ctx.role, ctx.loopback = "admin", True
        with self.assertRaises(CliError):
            status({"bogus": ["1"]}, None)
        with patch.object(node_ops, "scan_nodes", return_value={"exists": True, "nodes": []}), \
                patch.object(node_ops, "startup_diagnostics",
                             return_value={"failed": [], "missing_modules": []}), \
                patch.object(node_ops, "check_comfy_running", return_value=False):
            data = status({}, None)
        self.assertTrue(data["scan"]["exists"])
        self.assertFalse(data["comfy_running"])
        self.assertEqual(data["settings"]["auto_snapshot"], True)

    def test_write_routes_and_capabilities_require_confirm(self):
        ctx = self.FakeCtx()
        ctx.role = "admin"
        ctx.loopback = True
        self._load_plugin(ctx)
        install_route = ctx.routes[("POST", "/api/node_manager/install")]
        with self.assertRaises(CliError) as error:
            install_route({}, {"repo_url": REPO, "confirm": False})
        self.assertEqual(error.exception.code, "bad_param")
        with self.assertRaises(CliError):
            install_route({}, {"repo_url": REPO, "confirm": True, "unknown": 1})
        self.assertEqual(ctx.tasks, [])

        task = install_route({}, {"repo_url": REPO, "name": "X", "confirm": True})
        self.assertEqual(task["id"], "task-1")
        self.assertEqual(len(ctx.tasks), 1)
        title, work, kwargs = ctx.tasks[0]
        self.assertIn("安装节点", title)
        self.assertEqual(kwargs["meta"]["action"], "install")
        self.assertEqual(kwargs["meta"]["name"], "X")

        # capability 同样不能绕过 confirm，且只入队不阻塞
        cap_install = ctx.capabilities["nodes.install"]["handler"]
        with self.assertRaises(CliError):
            cap_install({"repo_url": REPO})
        with self.assertRaises(CliError):
            cap_install({"repo_url": REPO, "confirm": True, "extra": "x"})
        self.assertEqual(ctx.capabilities["nodes.install"]["handler"](
            {"repo_url": REPO, "confirm": True})["id"], "task-1")

        update_route = ctx.routes[("POST", "/api/node_manager/update")]
        with patch.object(node_ops, "check_comfy_running", return_value=True):
            with self.assertRaises(CliError) as error:
                update_route({}, {"name": "X", "confirm": True})
        self.assertEqual(error.exception.code, "comfy_running")
        with patch.object(node_ops, "check_comfy_running", return_value=False):
            task2 = update_route({}, {"name": "X", "confirm": True})
        self.assertEqual(task2["id"], "task-1")
        cap_update = ctx.capabilities["nodes.update"]["handler"]
        with self.assertRaises(CliError):
            cap_update({"name": "X"})
        with patch.object(node_ops, "check_comfy_running", return_value=False):
            self.assertEqual(cap_update({"name": "X", "confirm": True})["id"], "task-1")

        toggle_route = ctx.routes[("POST", "/api/node_manager/toggle")]
        with self.assertRaises(CliError):
            toggle_route({}, {"name": "X", "enabled": False, "confirm": False})
        with patch.object(node_ops, "set_node_enabled",
                           return_value={"ok": True, "name": "X", "enabled": False}) as mock_toggle:
            res = toggle_route({}, {"name": "X", "enabled": False, "confirm": True})
        self.assertTrue(res["ok"])
        self.assertTrue(mock_toggle.called)
        self.assertTrue(any(e[0] == "node_manager:changed" for e in ctx.emitted))

    def test_live_check_catalog_and_restart(self):
        from http.server import BaseHTTPRequestHandler, HTTPServer
        from threading import Thread
        from urllib.parse import unquote

        registered = {"Already"}
        requests = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                requests.append(self.path)
                name = unquote(self.path.removeprefix("/object_info/"))
                info = {name: {"input": {}}} if name in registered else {}
                self.send_response(200)
                self.end_headers()
                self.wfile.write(json.dumps(info).encode())

        ctx = self.FakeCtx()
        self._load_plugin(ctx)
        check = ctx.routes[("POST", "/api/node_manager/missing/check")]
        body = {"class_names": ["Already", "Example Node (v2)", "Unknown", "Already"]}
        with self.assertRaises(CliError):
            check({}, body)
        ctx.role = "admin"
        for invalid in ([], ["x"] * 129, [".."], [None]):
            with self.assertRaises(CliError):
                check({}, {"class_names": invalid})
        node_ops.import_node_catalog(json.dumps({REPO: {"nodes": ["Example Node (v2)"]}}))
        with HTTPServer(("127.0.0.1", 0), Handler) as server:
            worker = Thread(target=server.serve_forever, daemon=True)
            worker.start()
            try:
                url = "http://127.0.0.1:%d" % server.server_port
                with patch.object(config, "load", return_value={"comfy_url": url}):
                    first = check({}, body)
                    self.assertEqual((first["checked"], first["count"]), (3, 2))
                    self.assertEqual([row["repo"] for row in first["items"]], [REPO, None])
                    registered.update(body["class_names"])
                    self.assertEqual(check({}, body)["items"], [])
                    self.assertEqual(requests.count("/object_info/Example%20Node%20%28v2%29"), 2)
                    self.assertEqual(len(requests), 6)
            finally:
                server.shutdown()
                worker.join()
        with patch.object(config, "load", return_value={"comfy_url": url}):
            with self.assertRaises(CliError):
                check({}, body)
        self.assertEqual(ctx.tasks, [])

    def test_static_page_csp_and_safety(self):
        static = ROOT / "plugins" / "node_manager" / "static"
        html = (static / "index.html").read_text(encoding="utf-8")
        self.assertIn("Content-Security-Policy", html)
        self.assertIn("default-src 'none'", html)
        self.assertIsNone(re.search(r"<script(?![^>]*\bsrc=)[^>]*>", html, re.I))
        self.assertIn("./app.css", html)
        self.assertIn("./app.js", html)
        js = (static / "app.js").read_text(encoding="utf-8")
        self.assertNotIn("innerHTML", js)
        self.assertNotIn("parent.document", js)
        self.assertTrue((static / "app.css").is_file())


if __name__ == "__main__":
    unittest.main()
