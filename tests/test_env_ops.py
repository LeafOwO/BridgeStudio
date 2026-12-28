"""Offline tests for env_ops, env_snapshot, recipe and env_manager plugin loading."""
from __future__ import annotations

import contextlib
import copy
import hashlib
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "py"))

from agentbridge import config, env_ops, env_snapshot, plugin_settings, plugins, recipe
from agentbridge.output import CliError
from agentbridge.permissions import PluginPermissionDenied


def _ok(stdout="", stderr="", rc=0):
    return {"rc": rc, "stdout": stdout, "stderr": stderr}


class FakeFacade:
    """模拟 hosts 门面：不启动真实 pip/git，只记录调用并返回预设结果。"""

    def __init__(self, *, python_version="3.11.9", packages=None, torch=None,
                 deny_python=False, http_declared=None, manifest=None,
                 read_texts=None, install_rc=0, install_stderr="", freeze_error=False):
        self.python_version = python_version
        self.packages = dict(packages or {})
        self.torch = torch
        self.deny_python = deny_python
        self.http_declared = list(http_declared or [])
        self.manifest = manifest
        self.read_texts = dict(read_texts or {})
        self.install_rc = install_rc
        self.install_stderr = install_stderr
        self.freeze_error = freeze_error
        self.python_calls = []
        self.http_calls = []
        self.git_calls = []
        self.git_handler = None

    def declared(self):
        return {"http": self.http_declared}

    def http_get_json(self, url, *, headers=None, timeout=10.0, max_bytes=2 * 1024 * 1024):
        self.http_calls.append(url)
        if self.manifest is None:
            raise CliError("http_failed", "模拟网络失败")
        return copy.deepcopy(self.manifest)

    def fs_read_text(self, raw, *, max_bytes=1024 * 1024, encoding="utf-8"):
        key = str(raw)
        if key in self.read_texts:
            return self.read_texts[key]
        path = Path(raw)
        if not path.is_file():
            raise CliError("not_found", "文件不存在")
        return path.read_text(encoding=encoding)

    def git(self, args, *, cwd=None, timeout=60.0, handle=None):
        self.git_calls.append((list(args), str(cwd)))
        if self.git_handler is not None:
            return self.git_handler(list(args), str(cwd), timeout)
        return _ok(stderr="fatal: not a git repository", rc=128)

    def python_run(self, argv, *, cwd=None, timeout=120.0, env=None, handle=None):
        argv = list(argv)
        self.python_calls.append(argv)
        if self.deny_python:
            raise PluginPermissionDenied("插件未声明 python 权限", permission="python")
        if len(argv) >= 3 and argv[1] == "-c":
            code = argv[2]
            if "torch" in code:
                if self.torch is None:
                    return _ok(stderr="ModuleNotFoundError: No module named 'torch'", rc=1)
                return _ok(stdout=json.dumps(self.torch) + "\n")
            return _ok(stdout=self.python_version + "\n")
        if len(argv) >= 4 and argv[1:4] == ["-m", "pip", "list"]:
            rows = [{"name": name, "version": version} for name, version in sorted(self.packages.items())]
            return _ok(stdout=json.dumps(rows))
        if len(argv) >= 4 and argv[1:4] == ["-m", "pip", "freeze"]:
            if self.freeze_error:
                return _ok(stderr="freeze failed", rc=1)
            lines = [f"{name}=={version}" for name, version in sorted(self.packages.items())]
            return _ok(stdout="\n".join(lines) + ("\n" if lines else ""))
        if len(argv) >= 4 and argv[1:4] == ["-m", "pip", "install"]:
            if self.install_rc != 0:
                return _ok(stderr=self.install_stderr, rc=self.install_rc)
            specs = self._install_specs(argv)
            for item in specs:
                try:
                    parsed = env_ops.parse_package_spec(item)
                except CliError:
                    continue
                if parsed.get("pinned"):
                    self.packages[parsed["name"]] = parsed["constraints"][0]["version"]
                elif parsed["name"] not in self.packages:
                    self.packages[parsed["name"]] = "1.0.0"
            return _ok(stdout="Successfully installed")
        if len(argv) >= 4 and argv[1:4] == ["-m", "pip", "uninstall"]:
            for item in argv[4:]:
                if item.startswith("-"):
                    continue
                self.packages.pop(item, None)
            return _ok(stdout="Successfully uninstalled")
        return _ok(stderr="unsupported command", rc=1)

    @staticmethod
    def _install_specs(argv):
        out = []
        index = 4
        while index < len(argv):
            item = argv[index]
            if item in ("--index-url", "--proxy", "--extra-index-url"):
                index += 2
                continue
            if item.startswith("-"):
                index += 1
                continue
            out.append(item)
            index += 1
        return out

    def install_calls(self):
        return [call for call in self.python_calls
                if len(call) >= 4 and call[1:4] == ["-m", "pip", "install"]]

    def uninstall_calls(self):
        return [call for call in self.python_calls
                if len(call) >= 4 and call[1:4] == ["-m", "pip", "uninstall"]]


class FakeGit:
    def __init__(self):
        self.repos = {}

    def add_repo(self, path, *, commit="", remote="", branch="main",
                 dirty=False, is_git=True, shallow=False):
        self.repos[str(Path(path).resolve())] = {
            "commit": commit, "remote": remote, "branch": branch,
            "dirty": dirty, "is_git": is_git, "shallow": shallow,
        }

    def mark_git(self, path):
        path = Path(path)
        path.mkdir(parents=True, exist_ok=True)
        (path / ".git").mkdir(exist_ok=True)

    def __call__(self, args, cwd, timeout=60.0):
        info = self.repos.get(str(Path(cwd).resolve()))
        if not info or not info.get("is_git"):
            return _ok(stderr="fatal: not a git repository", rc=128)
        if not args:
            return _ok(stderr="empty args", rc=1)
        first = args[0]
        if first == "rev-parse":
            if "--is-inside-work-tree" in args:
                return _ok(stdout="true\n")
            if "--is-shallow-repository" in args:
                return _ok(stdout=("true\n" if info.get("shallow") else "false\n"))
            if len(args) > 1 and args[1] == "HEAD":
                if not info.get("commit"):
                    return _ok(stderr="unknown revision", rc=128)
                return _ok(stdout=str(info.get("commit")) + "\n")
            if len(args) > 1 and args[1] == "--abbrev-ref":
                return _ok(stdout=str(info.get("branch") or "main") + "\n")
        if first == "remote":
            if info.get("remote"):
                return _ok(stdout=str(info["remote"]) + "\n")
            return _ok(stderr="no such remote", rc=2)
        if first == "status":
            return _ok(stdout=(" M file\n" if info.get("dirty") else ""))
        if first == "checkout":
            if len(args) > 1 and info.get("dirty"):
                return _ok(stderr="error: Your local changes would be overwritten", rc=1)
            if len(args) > 1:
                info["commit"] = args[1]
            return _ok(stdout="")
        if first == "fetch":
            return _ok(stdout="")
        if first == "clone":
            return _ok(stdout="")
        return _ok(stderr="unsupported git command", rc=1)


class EnvTestBase(unittest.TestCase):
    def setUp(self):
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        tmp = self.stack.enter_context(tempfile.TemporaryDirectory(prefix="env-ops-"))
        self.base = Path(tmp)
        self.home = self.base / "home"
        self.home.mkdir()
        self.comfy = self.base / "ComfyUI"
        self.comfy.mkdir()
        self.stack.enter_context(patch.dict(os.environ, {
            "AGENT_BRIDGE_HOME": str(self.home),
            "AGENT_BRIDGE_ROOT": str(self.base),
        }))
        self.stack.enter_context(patch.object(config, "CONFIG_PATH", self.home / "config.json"))
        self.stack.enter_context(patch.object(config, "_data_root", None))
        self.stack.enter_context(patch.object(config, "_cache", None))
        self.stack.enter_context(patch.object(config, "_active_path", None))
        self.write_config({})

    def write_config(self, data: dict):
        path = self.home / "config.json"
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        config._cache = None

    def make_python(self, rel="pybin/python.exe", version="3.11.9", dev=False) -> Path:
        exe = self.base / rel
        exe.parent.mkdir(parents=True, exist_ok=True)
        exe.write_text("# fake python\n", encoding="utf-8")
        if dev:
            root = exe.parent.parent
            (root / "include").mkdir(exist_ok=True)
            (root / "include" / "Python.h").write_text("// header\n", encoding="utf-8")
            (root / "libs").mkdir(exist_ok=True)
            (root / "libs" / "python311.lib").write_text("lib\n", encoding="utf-8")
        return exe

    def make_git_dir(self, path: Path, git: FakeGit, **kwargs):
        path.mkdir(parents=True, exist_ok=True)
        (path / ".git").mkdir(exist_ok=True)
        git.add_repo(path, **kwargs)


class InspectTests(EnvTestBase):
    def test_requirements_parsing_missing_and_version_compare(self):
        py = self.make_python(dev=True)
        self.write_config({"comfy_dir": str(self.comfy), "comfy_python": str(py)})
        (self.comfy / "requirements.txt").write_text(
            "# comment\n"
            "numpy==1.26.4\n"
            "torch >= 2.1.0\n"
            "requests\n"
            'optional-pkg==2.0 ; sys_platform == "win32"\n'
            "-r other.txt\n"
            "https://example.invalid/pkg.whl\n",
            encoding="utf-8",
        )
        facade = FakeFacade(
            packages={"numpy": "1.26.4", "torch": "1.9.0"},
            torch={"version": "1.9.0", "cuda": False, "cuda_version": None},
        )
        with patch.object(env_ops.hostinfo, "system_metrics",
                          return_value={"gpus": [], "cores": 4, "memory": None, "disk": None}):
            result = env_ops.inspect_environment(facade)
        self.assertTrue(result["python"]["ok"])
        self.assertEqual(result["python"]["version"], "3.11.9")
        self.assertEqual(result["requirements"]["count"], 3)
        self.assertEqual(result["requirements"]["skipped"], 3)
        self.assertEqual([item["name"] for item in result["missing_packages"]], ["requests"])
        self.assertEqual([item["name"] for item in result["mismatched_packages"]], ["torch"])
        self.assertEqual(result["mismatched_packages"][0]["installed"], "1.9.0")
        self.assertTrue(result["python_dev"]["ok"])
        self.assertFalse(result["gpu"]["available"])
        codes = {issue["code"] for issue in result["issues"]}
        self.assertIn("package_missing", codes)
        self.assertIn("package_version_mismatch", codes)
        self.assertIn("gpu_unavailable", codes)
        for issue in result["issues"]:
            self.assertEqual(set(issue) >= {"severity", "code", "message", "suggestion"}, True)
            self.assertTrue(issue["message"])
            self.assertTrue(issue["suggestion"])
            self.assertNotIn("accelerator", issue["code"])
        self.assertFalse(result["ok"])

    def test_version_compare_and_specs(self):
        self.assertLess(env_ops.compare_versions("1.26.4", "1.26.10"), 0)
        self.assertGreater(env_ops.compare_versions("2.0.0", "1.99.99"), 0)
        self.assertEqual(env_ops.compare_versions("1.2.0", "1.2"), 0)
        self.assertLess(env_ops.compare_versions("2.0.0rc1", "2.0.0"), 0)
        self.assertTrue(env_ops.satisfies_spec("2.1.0", ">=2.1.0,<3"))
        self.assertFalse(env_ops.satisfies_spec("1.9.0", ">=2.1.0"))
        self.assertTrue(env_ops.satisfies_spec("1.4.5", "~=1.4.2"))
        self.assertFalse(env_ops.satisfies_spec("1.5.0", "~=1.4.2"))

    def test_accelerator_candidates_cpu_env_no_false_errors(self):
        py = self.make_python(dev=True)
        self.write_config({"comfy_dir": str(self.comfy), "comfy_python": str(py)})
        facade = FakeFacade(
            packages={"torch": "2.1.0"},
            torch={"version": "2.1.0", "cuda": False, "cuda_version": None},
        )
        with patch.object(env_ops.hostinfo, "system_metrics",
                          return_value={"gpus": [], "cores": 4, "memory": None, "disk": None}):
            env = env_ops.inspect_environment(facade)
        self.assertTrue(env["ok"])
        candidates = env_ops.accelerator_candidates(env)
        self.assertEqual([item["id"] for item in candidates], [
            "triton", "sageattention", "flash_attn", "xformers", "insightface", "onnxruntime_gpu",
        ])
        for item in candidates:
            self.assertFalse(item["compatible"])
            self.assertFalse(item["installed"])
            self.assertIn("GPU", item["reason"] + "或未检测到")
            self.assertIsInstance(item["suggested_args"], list)
            self.assertIsInstance(item["install_args"], list)
        errors = [issue for issue in env["issues"] if issue["severity"] == "error"]
        self.assertEqual(errors, [])

    def test_accelerator_compatible_with_gpu_and_manifest_fallback(self):
        env = {
            "platform": {"system": "Windows"},
            "python": {"version": "3.11.9"},
            "torch": {"installed": True, "version": "2.5.1", "cuda": True, "cuda_version": "12.4"},
            "gpu": {"available": True, "count": 1, "gpus": [{"name": "RTX 4090"}]},
            "packages": {"items": [{"name": "triton-windows", "version": "3.1.0"}], "count": 1},
        }
        candidates = env_ops.accelerator_candidates(env)
        by_id = {item["id"]: item for item in candidates}
        self.assertTrue(by_id["sageattention"]["compatible"])
        self.assertTrue(by_id["triton"]["installed"])
        self.assertEqual(by_id["triton"]["package"], "triton-windows")
        self.assertEqual(by_id["sageattention"]["suggested_args"], ["--use-sage-attention"])
        self.assertIn("Python", by_id["sageattention"]["reason"])

        facade = FakeFacade(http_declared=["https://raw.githubusercontent.com"])
        manifest = {
            "schema": 1,
            "components": [{
                "id": "custom_accel", "label": "自定义加速", "package": "custom-accel",
                "suggested_args": ["--use-flash-attention"],
            }],
        }
        facade.manifest = manifest
        url = "https://raw.githubusercontent.com/example/repo/main/accel.json"
        custom = env_ops.accelerator_candidates(env, manifest_url=url, facade=facade)
        self.assertEqual(len(custom), 1)
        self.assertEqual(custom[0]["id"], "custom_accel")
        self.assertTrue(custom[0]["compatible"])
        self.assertEqual(facade.http_calls, [url])

        no_perm = FakeFacade(http_declared=[])
        fallback = env_ops.accelerator_candidates(env, manifest_url=url, facade=no_perm)
        self.assertEqual(fallback[0]["id"], "triton")
        self.assertEqual(no_perm.http_calls, [])


class PackageOpTests(EnvTestBase):
    def test_install_refuses_downgrade_by_default_and_allows(self):
        py = self.make_python()
        self.write_config({"comfy_dir": str(self.comfy), "comfy_python": str(py)})
        facade = FakeFacade(packages={"numpy": "2.0.0"})
        with self.assertRaises(CliError) as ctx:
            env_ops.install_packages(facade, str(py), ["numpy==1.26.4"])
        self.assertEqual(ctx.exception.code, "downgrade_refused")
        self.assertIn("numpy", ctx.exception.message)
        self.assertIn("2.0.0", ctx.exception.message)
        self.assertIn("1.26.4", ctx.exception.message)
        self.assertEqual(facade.install_calls(), [])

        result = env_ops.install_packages(
            facade, str(py), ["numpy==1.26.4"], allow_downgrade=True, upgrade=True,
        )
        self.assertTrue(result["ok"])
        self.assertEqual(result["downgraded"],
                         [{"name": "numpy", "from": "2.0.0", "to": "1.26.4"}])
        self.assertEqual(facade.packages["numpy"], "1.26.4")
        self.assertEqual(len(facade.install_calls()), 1)

    def test_install_rechecks_same_interpreter_and_build(self):
        py = str(self.make_python())
        facade = FakeFacade(packages={"torch": "2.6+cpu"})
        self.assertTrue(env_ops.satisfies_spec("2.6+cpu", "torch==2.6"))
        self.assertFalse(env_ops.satisfies_spec("2.6+cpu", "torch==2.6+cu124"))
        with patch.object(facade, "_install_specs", return_value=[]):
            with self.assertRaises(CliError) as error:
                env_ops.install_packages(facade, py, ["torch==2.6+cu124", "missing>=2,<3"])
        self.assertEqual(error.exception.code, "pip_verify_failed")
        self.assertIn("missing", error.exception.message)
        self.assertIn("2.6+cpu", error.exception.message)
        self.assertEqual([args[3] for args in facade.python_calls], ["list", "install", "list"])
        self.assertTrue(all(args[0] == py for args in facade.python_calls))
        self.assertEqual(env_ops.install_packages(facade, py, ["torch==2.6+cu124"])["verified_count"], 1)

    def test_package_spec_validation_rejects_injection(self):
        py = self.make_python()
        self.write_config({"comfy_dir": str(self.comfy), "comfy_python": str(py)})
        facade = FakeFacade(packages={})
        bad_inputs = [
            ["-r", "requirements.txt"],
            ["--index-url=https://example.invalid/simple"],
            ["numpy; rm -rf /"],
            ["numpy == 1.0"],
            ["https://example.invalid/pkg.whl"],
            ["pkg@https://example.invalid/pkg.whl"],
            ["pkg\nother"],
            [""],
        ]
        for item in bad_inputs:
            with self.subTest(item=item):
                with self.assertRaises(CliError) as ctx:
                    env_ops.install_packages(facade, str(py), item)
                self.assertEqual(ctx.exception.code, "bad_param")
        self.assertEqual(facade.install_calls(), [])

    def test_facade_permission_denied_is_propagated(self):
        py = self.make_python()
        self.write_config({"comfy_dir": str(self.comfy), "comfy_python": str(py)})
        facade = FakeFacade(deny_python=True)
        with self.assertRaises(PluginPermissionDenied) as ctx:
            env_ops.install_packages(facade, str(py), ["requests"])
        self.assertEqual(ctx.exception.code, "permission_denied")
        self.assertEqual(facade.install_calls(), [])

    def test_index_proxy_validation_and_credential_scrubbing(self):
        py = self.make_python()
        self.write_config({"comfy_dir": str(self.comfy), "comfy_python": str(py)})
        facade = FakeFacade(packages={}, install_rc=1, install_stderr="ERROR: [WinError 5] Access is denied")
        proxy_with_creds = "http://" + "alice" + ":" + "topsecret" + "@127.0.0.1:8080"
        with self.assertRaises(CliError) as ctx:
            env_ops.install_packages(
                facade, str(py), ["requests==2.31.0"], proxy=proxy_with_creds,
            )
        self.assertEqual(ctx.exception.code, "pip_failed")
        self.assertIn("权限不足", ctx.exception.message)
        self.assertIn("环境目录不可写", ctx.exception.hint)
        text = ctx.exception.message + " " + ctx.exception.hint + " " + json.dumps(
            ctx.exception.data, ensure_ascii=False)
        self.assertNotIn("topsecret", text)
        self.assertIn("<代理已隐藏>", text)

        with self.assertRaises(CliError) as ctx2:
            env_ops.install_packages(facade, str(py), ["requests"], index_url="ftp://example.invalid/simple")
        self.assertEqual(ctx2.exception.code, "bad_param")
        bad_index = "https://" + "u" + ":" + "p" + "@example.invalid/simple"
        with self.assertRaises(CliError) as ctx3:
            env_ops.install_packages(facade, str(py), ["requests"], index_url=bad_index)
        self.assertEqual(ctx3.exception.code, "bad_param")
        # 查询串里的 token 不再允许出现在 index_url，并被脱敏
        query_index = "https://example.invalid/simple?token=QUERYSECRET123"
        with self.assertRaises(CliError) as ctx4:
            env_ops.install_packages(facade, str(py), ["requests"], index_url=query_index)
        self.assertEqual(ctx4.exception.code, "bad_param")
        self.assertNotIn("QUERYSECRET123", ctx4.exception.message + " " + str(ctx4.exception.hint))
        argv = env_ops._display_argv(
            ["python", "-m", "pip", "install", "--index-url",
             "https://example.invalid/simple?token=ARGSSECRET456&x=1"], None)
        self.assertNotIn("ARGSSECRET456", " ".join(argv))
        argv_proxy = env_ops._display_argv(["pip", "--proxy", proxy_with_creds], proxy_with_creds)
        self.assertIn("<代理已隐藏>", argv_proxy)
        self.assertNotIn("topsecret", " ".join(argv_proxy))

    def test_uninstall_export_and_requirements_install(self):
        py = self.make_python()
        self.write_config({"comfy_dir": str(self.comfy), "comfy_python": str(py)})
        facade = FakeFacade(packages={"numpy": "1.26.4", "requests": "2.31.0"})
        exported = env_ops.export_requirements(facade, str(py))
        self.assertEqual(exported["count"], 2)
        self.assertIn("numpy==1.26.4", exported["requirements"])

        req_file = self.comfy / "requirements.txt"
        req_file.write_text("numpy==1.26.4\nrequests\n", encoding="utf-8")
        installed = env_ops.install_requirements(facade, str(py), str(req_file))
        self.assertTrue(installed["ok"])
        self.assertEqual(installed["packages"], ["numpy==1.26.4", "requests"])

        removed = env_ops.uninstall_packages(facade, str(py), ["requests"])
        self.assertTrue(removed["ok"])
        self.assertNotIn("requests", facade.packages)
        with self.assertRaises(CliError) as ctx:
            env_ops.uninstall_packages(facade, str(py), ["--all"])
        self.assertEqual(ctx.exception.code, "bad_param")

        with self.assertRaises(CliError) as ctx2:
            env_ops.install_requirements(facade, str(py), str(self.comfy / "missing-requirements.txt"))
        self.assertEqual(ctx2.exception.code, "not_found")
        self.assertIn("missing-requirements.txt", ctx2.exception.message)

    def test_record_start_args_whitelist_and_config_save(self):
        saved = env_ops.record_start_args(["--use-sage-attention", "--use-triton-backend"])
        self.assertEqual(saved["args"], ["--use-sage-attention", "--use-triton-backend"])
        self.assertIn("main.py --use-sage-attention --use-triton-backend", saved["bat_example"])
        self.assertEqual(config.load().get("comfy_extra_args"),
                         ["--use-sage-attention", "--use-triton-backend"])
        with self.assertRaises(CliError) as ctx:
            env_ops.record_start_args(["--allow-code-execution"])
        self.assertEqual(ctx.exception.code, "bad_param")


class HealthTests(EnvTestBase):
    def test_health_check_empty_config_read_only_with_next_steps(self):
        self.write_config({})
        facade = FakeFacade(packages={})
        with patch.object(env_ops.shutil, "which", return_value=None), \
             patch.object(env_ops.hostinfo, "system_metrics",
                          return_value={"gpus": [], "cores": 2, "memory": None, "disk": None}), \
             patch("agentbridge.registry.load_all", return_value={}), \
             patch("agentbridge.services.update.status",
                   return_value={"current_version": "0.0.1", "status": "ok", "has_update": False}), \
             patch.object(env_ops, "probe_comfy",
                          side_effect=AssertionError("default health_check must not probe network")):
            before = {str(path) for path in self.home.rglob("*")}
            result = env_ops.health_check(facade)
            after = {str(path) for path in self.home.rglob("*")}
        self.assertEqual(before, after)
        self.assertFalse(result["ok"])
        by_id = {item["id"]: item for item in result["items"]}
        for required in ("config", "comfy_dir", "python", "disk", "gpu", "workflows", "loras", "update", "environment"):
            self.assertIn(required, by_id)
        self.assertTrue(by_id["config"]["action"])
        self.assertTrue(by_id["comfy_dir"]["action"])
        self.assertTrue(by_id["python"]["action"])
        self.assertIn("action_type", by_id["config"])
        self.assertIn("issues", result["env"])

    def test_health_check_network_flag_only_probes_when_enabled(self):
        self.write_config({"comfy_dir": str(self.comfy)})
        facade = FakeFacade(packages={})
        with patch.object(env_ops.hostinfo, "system_metrics",
                          return_value={"gpus": [], "cores": 2, "memory": None, "disk": None}), \
             patch("agentbridge.registry.load_all", return_value={"demo": {}}), \
             patch("agentbridge.services.update.status",
                   return_value={"current_version": "0.0.1", "status": "unreachable", "has_update": False}), \
             patch.object(env_ops, "probe_comfy",
                          return_value={"online": True, "url": "http://127.0.0.1:8188", "error": ""}) as probe:
            result = env_ops.health_check(facade, include_network=True)
        self.assertEqual(probe.call_count, 1)
        by_id = {item["id"]: item for item in result["items"]}
        self.assertEqual(by_id["comfy"]["status"], "ok")


class SnapshotTests(EnvTestBase):
    def _setup_snapshot_env(self):
        py = self.make_python()
        self.write_config({"comfy_dir": str(self.comfy), "comfy_python": str(py)})
        git = FakeGit()
        self.make_git_dir(self.comfy, git, commit="aaaa1111", remote="https://github.com/example/comfy.git",
                          branch="master")
        nodes = self.comfy / "custom_nodes"
        nodes.mkdir()
        self.make_git_dir(nodes / "node_a", git, commit="bbbb2222",
                          remote="https://github.com/example/a.git", branch="main")
        self.make_git_dir(nodes / "node_b", git, commit="cccc3333",
                          remote="https://github.com/example/b.git", branch="main")
        (nodes / "node_plain").mkdir()
        facade = FakeFacade(packages={"numpy": "1.26.4", "requests": "2.31.0"}, torch=None)
        facade.git_handler = git
        return py, git, facade

    def test_create_list_compare_restore_delete(self):
        py, git, facade = self._setup_snapshot_env()
        snap = env_snapshot.create_snapshot(facade=facade, note="初始环境")
        self.assertTrue(snap["id"])
        snap_path = self.home / ".state" / "env_snapshots" / f"{snap['id']}.json"
        self.assertTrue(snap_path.is_file())
        self.assertEqual(snap["comfy_commit"], "aaaa1111")
        self.assertEqual(snap["node_count"], 3)
        self.assertEqual(snap["package_count"], 2)
        nodes = {item["name"]: item for item in snap["custom_nodes"]}
        self.assertTrue(nodes["node_a"]["is_git"])
        self.assertEqual(nodes["node_a"]["commit"], "bbbb2222")
        self.assertFalse(nodes["node_plain"]["is_git"])
        listed = env_snapshot.list_snapshots()
        self.assertEqual([row["id"] for row in listed], [snap["id"]])
        self.assertEqual(listed[0]["note"], "初始环境")
        self.assertEqual(listed[0]["node_count"], 3)
        self.assertEqual(env_snapshot.get_snapshot(snap["id"])["id"], snap["id"])

        # 改变当前环境：核心提交、节点增删改、包版本
        git.repos[str(self.comfy.resolve())]["commit"] = "aaaa9999"
        git.repos[str((self.comfy / "custom_nodes" / "node_a").resolve())]["commit"] = "bbbb9999"
        shutil.rmtree(self.comfy / "custom_nodes" / "node_b")
        self.make_git_dir(self.comfy / "custom_nodes" / "node_extra", git, commit="eeee0000",
                          remote="https://github.com/example/extra.git", branch="main")
        facade.packages = {"numpy": "1.27.0", "six": "1.16.0"}
        diff = env_snapshot.compare_snapshot(snap["id"], facade=facade)
        self.assertTrue(diff["comfy"]["changed"])
        self.assertIn("node_extra", diff["nodes"]["added"])
        self.assertIn("node_b", diff["nodes"]["removed"])
        self.assertEqual(diff["nodes"]["changed"],
                         [{"name": "node_a", "from": "bbbb2222", "to": "bbbb9999"}])
        self.assertIn("six", diff["packages"]["added"])
        self.assertIn("requests", diff["packages"]["removed"])
        self.assertIn({"name": "numpy", "from": "1.26.4", "to": "1.27.0"},
                      diff["packages"]["changed"])

        # confirm 必填
        with self.assertRaises(CliError) as ctx:
            env_snapshot.restore_snapshot(snap["id"], confirm=False, facade=facade)
        self.assertEqual(ctx.exception.code, "bad_param")

        # ComfyUI 在线时拒绝
        with patch.object(env_ops, "probe_comfy",
                          return_value={"online": True, "status": 200, "error": "", "url": ""}):
            with self.assertRaises(CliError) as online_ctx:
                env_snapshot.restore_snapshot(snap["id"], confirm=True, facade=facade)
        self.assertEqual(online_ctx.exception.code, "comfy_running")
        self.assertIn("请先停止 ComfyUI 再恢复环境", online_ctx.exception.message)

        # 恢复
        extra_dir = self.comfy / "custom_nodes" / "node_extra"
        with patch.object(env_ops, "probe_comfy",
                          return_value={"online": False, "status": None, "error": "offline", "url": ""}):
            result = env_snapshot.restore_snapshot(snap["id"], confirm=True, facade=facade)
        self.assertTrue(result["ok"])
        self.assertNotEqual(result["safety_snapshot"]["id"], snap["id"])
        self.assertEqual(len(env_snapshot.list_snapshots()), 2)
        self.assertEqual(git.repos[str(self.comfy.resolve())]["commit"], "aaaa1111")
        self.assertEqual(git.repos[str((self.comfy / "custom_nodes" / "node_a").resolve())]["commit"],
                         "bbbb2222")
        self.assertEqual([item["name"] for item in result["missing_nodes"]], ["node_b"])
        self.assertNotIn("node_b", [p.name for p in (self.comfy / "custom_nodes").iterdir()])
        self.assertEqual([item["name"] for item in result["nodes"]["moved"]], ["node_extra"])
        self.assertFalse(extra_dir.exists())
        restore_dir = Path(result["restore_dir"])
        self.assertTrue((restore_dir / "node_extra").is_dir())
        self.assertEqual(str(restore_dir).startswith(str(self.home)), True)
        self.assertEqual(facade.packages["numpy"], "1.26.4")
        self.assertEqual(facade.packages["requests"], "2.31.0")
        self.assertTrue(result["packages"]["downgraded"])
        self.assertEqual(result["packages"]["downgraded"][0]["name"], "numpy")
        self.assertTrue(Path(result["log_path"]).is_file())
        self.assertTrue(any("节点" in item for item in result["warnings"]))

        # 删除进回收目录
        with self.assertRaises(CliError) as del_ctx:
            env_snapshot.delete_snapshot(snap["id"], confirm=False)
        self.assertEqual(del_ctx.exception.code, "bad_param")
        deleted = env_snapshot.delete_snapshot(snap["id"], confirm=True)
        self.assertTrue(deleted["trashed"])
        self.assertFalse(snap_path.exists())
        self.assertTrue((self.home / ".state" / "env_snapshots" / "trash" / f"{snap['id']}.json").is_file())
        self.assertEqual([row["id"] for row in env_snapshot.list_snapshots()], [result["safety_snapshot"]["id"]])

    def test_incomplete_inventory_never_moves_nodes(self):
        _, git, facade = self._setup_snapshot_env()
        snap = env_snapshot.create_snapshot(facade=facade)
        git.repos[str(self.comfy.resolve())]["commit"] = "eeee9999"
        for bad in (dict(custom_nodes=[], node_count=0, custom_nodes_error="scan failed"),
                    dict(custom_nodes=[]), dict(custom_nodes=[{}, {}, {}])):
            with patch.object(env_ops, "probe_comfy", return_value={"online": False}),                     patch.object(env_snapshot, "get_snapshot", return_value={**snap, **bad}):
                with self.assertRaises(CliError) as error:
                    env_snapshot.restore_snapshot(snap["id"], confirm=True, facade=facade)
                self.assertEqual(error.exception.code, "bad_snapshot")
                self.assertEqual(len(list((self.comfy / "custom_nodes").iterdir())), 3)
                self.assertEqual(git.repos[str(self.comfy.resolve())]["commit"], "eeee9999")
                if "custom_nodes_error" in bad:
                    diff = env_snapshot.compare_snapshot(snap["id"], facade=facade)
                    self.assertEqual(diff["nodes"]["added"], [])
                    self.assertEqual(diff["nodes"]["error"], "scan failed")

    def test_full_inventory_over_500_preserves_last_node(self):
        _, _, facade = self._setup_snapshot_env()
        snap = env_snapshot.create_snapshot(facade=facade)
        snap["custom_nodes"][:0] = [{"name": f"missing{i}"} for i in range(500)]
        snap["node_count"] = len(snap["custom_nodes"])
        with patch.object(env_snapshot, "get_snapshot", return_value=snap),                 patch.object(env_ops, "probe_comfy", return_value={"online": False}):
            result = env_snapshot.restore_snapshot(snap["id"], confirm=True, facade=facade)
        self.assertEqual(len(result["missing_nodes"]), 500)
        self.assertEqual(result["nodes"]["moved"], [])
        self.assertEqual(result["retry_scopes"], ["nodes"])
        self.assertTrue((self.comfy / "custom_nodes" / "node_plain").is_dir())

    def test_partial_restore_retries_only_failed_packages(self):
        _, git, facade = self._setup_snapshot_env()
        snap = env_snapshot.create_snapshot(facade=facade)
        facade.packages.clear()
        facade.install_rc = 1
        with patch.object(env_ops, "probe_comfy", return_value={"online": False}):
            first = env_snapshot.restore_snapshot(snap["id"], confirm=True, facade=facade)
            self.assertFalse(first["ok"])
            self.assertTrue(first["partial"])
            self.assertEqual(first["retry_scopes"], ["packages"])
            extra = self.comfy / "custom_nodes" / "new_node"
            extra.mkdir()
            git.repos[str(self.comfy.resolve())]["commit"] = "ffff0000"
            facade.install_rc = 0
            result = env_snapshot.restore_snapshot(snap["id"], confirm=True, facade=facade, scope="packages")
            self.assertTrue(result["ok"])
            self.assertFalse(result["partial"])
            self.assertNotEqual(first["safety_snapshot"]["id"], result["safety_snapshot"]["id"])
            self.assertEqual(facade.packages["requests"], "2.31.0")
            self.assertEqual(git.repos[str(self.comfy.resolve())]["commit"], "ffff0000")
            env_snapshot.restore_snapshot(snap["id"], confirm=True, facade=facade, scope="nodes")
            self.assertTrue(extra.is_dir())
            with self.assertRaises(CliError):
                env_snapshot.restore_snapshot(snap["id"], confirm=True, facade=facade, scope="typo")

    def test_snapshot_for_auto_failure_returns_none(self):
        with patch.object(env_snapshot, "create_snapshot", side_effect=RuntimeError("boom")):
            self.assertIsNone(env_snapshot.snapshot_for_auto(None, "自动"))


class RecipeTests(EnvTestBase):
    def _setup_recipe_env(self):
        py = self.make_python(dev=True)
        self.write_config({
            "comfy_dir": str(self.comfy),
            "comfy_python": str(py),
            "comfy_extra_args": ["--use-sage-attention", "--unknown-arg"],
            "token": "secret-token-should-not-export",
        })
        git = FakeGit()
        self.make_git_dir(self.comfy, git, commit="aaaa1111",
                          remote="https://github.com/example/comfy.git", branch="master")
        nodes = self.comfy / "custom_nodes"
        nodes.mkdir()
        self.make_git_dir(nodes / "node_a", git, commit="bbbb2222",
                          remote="https://github.com/example/a.git", branch="main")
        models = self.comfy / "models"
        (models / "checkpoints").mkdir(parents=True)
        (models / "loras").mkdir(parents=True)
        cp = models / "checkpoints" / "cp1.safetensors"
        cp.write_bytes(b"checkpoint-data")
        (models / "checkpoints" / "cp1.safetensors.json").write_text(
            json.dumps({"source": "https://civitai.example/models/1?modelVersionId=2"}),
            encoding="utf-8",
        )
        lora = models / "loras" / "lora1.safetensors"
        lora.write_bytes(b"lora-data")
        facade = FakeFacade(packages={"numpy": "1.26.4", "requests": "2.31.0"},
                            torch={"version": "2.1.0", "cuda": False, "cuda_version": None})
        facade.git_handler = git
        return py, git, facade, cp, lora

    def test_recipe_sync_batches_then_rechecks_and_is_idempotent(self):
        _, _, facade, _, _ = self._setup_recipe_env()
        requirements = [f"dep{i}==1.0" for i in range(101)] + ["torch==2.1+cu121"]
        facade.packages["torch"] = "2.1+cpu"
        data = {"packages": {"requirements": requirements}}
        step, warnings, _ = recipe._apply_packages(data, facade)
        self.assertEqual(step["status"], "done", warnings)
        self.assertEqual(facade.packages["torch"], "2.1+cu121")
        self.assertEqual([len(facade._install_specs(args)) for args in facade.install_calls()], [100, 2])
        self.assertEqual(recipe._apply_packages(data, facade)[0]["status"], "skipped")
        self.assertEqual(len(facade.install_calls()), 2)

    def test_export_strips_private_paths_and_credentials(self):
        py, git, facade, cp, lora = self._setup_recipe_env()
        exported = recipe.export_recipe(facade=facade, include_models=True, include_hashes=True)
        self.assertEqual(exported["schema"], 1)
        self.assertEqual(exported["kind"], "bridge-studio-env-recipe")
        self.assertEqual(exported["comfy"]["commit"], "aaaa1111")
        self.assertEqual(exported["comfy"]["remote"], "https://github.com/example/comfy.git")
        self.assertEqual(exported["custom_nodes"][0]["name"], "node_a")
        self.assertIn("numpy==1.26.4", exported["packages"]["requirements"])
        self.assertEqual(exported["launch"]["comfy_extra_args"], ["--use-sage-attention"])
        models = {item["filename"]: item for item in exported["models"]}
        self.assertIn("cp1.safetensors", models)
        self.assertIn("lora1.safetensors", models)
        self.assertEqual(models["cp1.safetensors"]["kind"], "checkpoints")
        self.assertEqual(models["cp1.safetensors"]["size"], len(b"checkpoint-data"))
        self.assertEqual(models["cp1.safetensors"]["sha256"],
                         hashlib.sha256(b"checkpoint-data").hexdigest())
        self.assertEqual(models["cp1.safetensors"]["source"], "https://civitai.example/models/1")
        blob = json.dumps(exported, ensure_ascii=False)
        self.assertNotIn(str(self.base), blob)
        self.assertNotIn(str(self.comfy), blob)
        self.assertNotIn("secret-token-should-not-export", blob)
        self.assertEqual(recipe.validate_recipe(exported)["kind"], "bridge-studio-env-recipe")

        no_models = recipe.export_recipe(facade=facade, include_models=False)
        self.assertEqual(no_models["models"], [])

        with self.assertRaises(CliError) as ctx:
            recipe._assert_no_private_paths({"value": str(self.comfy)})
        self.assertEqual(ctx.exception.code, "private_path")
        drive_path = "C" + ":" + chr(92) + "models" + chr(92) + "x.ckpt"
        with self.assertRaises(CliError) as ctx2:
            recipe._assert_no_private_paths({"filename": drive_path})
        self.assertEqual(ctx2.exception.code, "private_path")
        with self.assertRaises(CliError) as ctx3:
            recipe._assert_no_private_paths({"token": "abc"})
        self.assertEqual(ctx3.exception.code, "private_path")

    def test_validate_recipe_rejects_bad_input(self):
        py, git, facade, _cp, _lora = self._setup_recipe_env()
        base = recipe.export_recipe(facade=facade, include_models=True)
        self.assertTrue(recipe.validate_recipe(base))

        def broken(mutator):
            data = copy.deepcopy(base)
            mutator(data)
            return data

        creds_url = "https://" + "u" + ":" + "p" + "@github.com/example/x.git"
        bad_cases = [
            broken(lambda d: d.update({"schema": 2})),
            broken(lambda d: d.update({"kind": "other"})),
            broken(lambda d: d.update({"unknown": 1})),
            broken(lambda d: d["custom_nodes"][0].update({"name": "../evil"})),
            broken(lambda d: d["custom_nodes"][0].update({"remote": creds_url})),
            broken(lambda d: d["packages"]["requirements"].append("-r other.txt")),
            broken(lambda d: d["packages"]["requirements"].append("numpy; rm -rf")),
            broken(lambda d: d["launch"]["comfy_extra_args"].append("--allow-code")),
            broken(lambda d: d["models"][0].update({"filename": "../escape.safetensors"})),
            broken(lambda d: d["models"][0].update({"filename": "C" + ":" + "/abs.ckpt"})),
            broken(lambda d: d["models"][0].update({"source": creds_url})),
            broken(lambda d: d["models"][0].update({"size": "big"})),
            broken(lambda d: d["packages"].update({"python_version": "3.x"})),
        ]
        for index, data in enumerate(bad_cases):
            with self.subTest(index=index):
                with self.assertRaises(CliError) as ctx:
                    recipe.validate_recipe(data)
                self.assertEqual(ctx.exception.code, "bad_param")
                self.assertIn("配方不合法", ctx.exception.message)

    def test_apply_recipe_confirm_and_idempotent_steps(self):
        py, git, facade, _cp, _lora = self._setup_recipe_env()
        recipe_data = {
            "schema": 1,
            "kind": "bridge-studio-env-recipe",
            "exported_at": "2026-12-28T00:00:00Z",
            "bridge_version": "0.21.8",
            "comfy": {
                "remote": "https://github.com/example/comfy.git",
                "commit": "aaaa1111",
                "branch": "master",
            },
            "custom_nodes": [
                {"name": "node_a", "remote": "https://github.com/example/a.git", "commit": "bbbb2222"},
                {"name": "node_new", "remote": "https://github.com/example/new.git", "commit": "dddd4444"},
            ],
            "packages": {
                "python_version": "3.11.9",
                "requirements": ["numpy==1.26.4", "requests==2.31.0"],
            },
            "launch": {"comfy_extra_args": ["--use-sage-attention"], "skip_dependency_prep": False},
            "models": [
                {"kind": "loras", "filename": "lora1.safetensors", "size": len(b"lora-data")},
                {"kind": "loras", "filename": "missing.safetensors", "size": 5,
                 "source": "https://civitai.example/models/3"},
            ],
        }
        with self.assertRaises(CliError) as ctx:
            recipe.apply_recipe(recipe_data, confirm=False, facade=facade)
        self.assertEqual(ctx.exception.code, "bad_param")

        clone_calls = []

        def fake_clone(url, dest, **kwargs):
            dest = Path(dest)
            dest.mkdir(parents=True, exist_ok=False)
            (dest / ".git").mkdir()
            git.add_repo(dest, commit="", remote=url, branch="main")
            clone_calls.append((url, str(dest)))
            return {"ok": True, "dest": str(dest)}

        with patch.object(recipe.gitmirror, "git_clone", side_effect=fake_clone):
            result = recipe.apply_recipe(recipe_data, confirm=True, facade=facade)
        self.assertTrue(result["ok"])
        steps = {step["id"]: step for step in result["steps"]}
        self.assertEqual(steps["comfy"]["status"], "skipped")
        self.assertEqual(steps["launch"]["status"], "done")
        self.assertEqual(config.load().get("comfy_extra_args"), ["--use-sage-attention"])
        self.assertEqual(config.load().get("skip_dependency_prep"), False)
        self.assertEqual(steps["custom_nodes"]["status"], "done")
        self.assertEqual(steps["packages"]["status"], "skipped")
        self.assertEqual(steps["models"]["status"], "warning")
        self.assertEqual(len(clone_calls), 1)
        self.assertEqual(clone_calls[0][0], "https://github.com/example/new.git")
        new_node = self.comfy / "custom_nodes" / "node_new"
        self.assertTrue(new_node.is_dir())
        self.assertEqual(git.repos[str(new_node.resolve())]["commit"], "dddd4444")
        self.assertEqual(result["custom_nodes"]["created"][0]["name"], "node_new")
        self.assertEqual(result["custom_nodes"]["skipped"][0]["name"], "node_a")
        self.assertEqual([item["filename"] for item in result["missing_models"]],
                         ["missing.safetensors"])
        self.assertEqual(result["missing_models"][0]["source"],
                         "https://civitai.example/models/3")
        self.assertEqual(facade.http_calls, [])
        self.assertEqual(facade.install_calls(), [])

        # 第二次应用应幂等：不再克隆/安装/切换
        with patch.object(recipe.gitmirror, "git_clone", side_effect=fake_clone):
            again = recipe.apply_recipe(recipe_data, confirm=True, facade=facade)
        self.assertTrue(again["ok"])
        again_steps = {step["id"]: step for step in again["steps"]}
        self.assertEqual(again_steps["launch"]["status"], "skipped")
        self.assertEqual(len(clone_calls), 1)
        self.assertEqual(again["custom_nodes"]["created"], [])
        self.assertEqual(facade.install_calls(), [])
        self.assertEqual([item["filename"] for item in again["missing_models"]],
                         ["missing.safetensors"])

    def test_apply_recipe_downgrade_guard_and_remote_mismatch(self):
        py = self.make_python()
        self.write_config({"comfy_dir": str(self.comfy), "comfy_python": str(py)})
        git = FakeGit()
        self.make_git_dir(self.comfy, git, commit="aaaa1111",
                          remote="https://github.com/other/comfy.git", branch="master")
        facade = FakeFacade(packages={"numpy": "2.0.0"})
        facade.git_handler = git
        recipe_data = {
            "schema": 1,
            "kind": "bridge-studio-env-recipe",
            "comfy": {
                "remote": "https://github.com/example/comfy.git",
                "commit": "bbbb2222",
                "branch": "master",
            },
            "custom_nodes": [],
            "packages": {"python_version": "3.11.9", "requirements": ["numpy==1.26.4"]},
            "launch": {"comfy_extra_args": [], "skip_dependency_prep": False},
            "models": [],
        }
        blocked = recipe.apply_recipe(recipe_data, confirm=True, facade=facade)
        self.assertTrue(blocked["ok"])
        steps = {step["id"]: step for step in blocked["steps"]}
        self.assertEqual(steps["comfy"]["status"], "warning")
        self.assertIn("远端", steps["comfy"]["message"])
        self.assertEqual(git.repos[str(self.comfy.resolve())]["commit"], "aaaa1111")
        self.assertEqual(steps["packages"]["status"], "warning")
        self.assertTrue(any("降级" in item for item in blocked["warnings"]))
        self.assertEqual(facade.install_calls(), [])

        allowed = recipe.apply_recipe(recipe_data, confirm=True, facade=facade,
                                      allow_downgrade=True)
        self.assertTrue(allowed["ok"])
        self.assertEqual(facade.packages["numpy"], "1.26.4")
        self.assertTrue(allowed["packages"]["downgraded"])
        self.assertEqual(allowed["packages"]["downgraded"][0]["name"], "numpy")

    def test_apply_recipe_writes_launch_config_and_warns_non_git_comfy(self):
        py = self.make_python()
        self.write_config({"comfy_dir": str(self.comfy), "comfy_python": str(py),
                           "comfy_extra_args": [], "skip_dependency_prep": False})
        self.comfy.mkdir(exist_ok=True)  # 不是 git 仓库
        facade = FakeFacade(packages={})
        data = {
            "schema": 1,
            "kind": "bridge-studio-env-recipe",
            "comfy": {"remote": "https://github.com/example/comfy.git", "commit": "bbbb2222", "branch": "master"},
            "custom_nodes": [],
            "packages": {"python_version": "3.11.9", "requirements": []},
            "launch": {"comfy_extra_args": ["--use-triton-backend"], "skip_dependency_prep": True},
            "models": [],
        }
        result = recipe.apply_recipe(data, confirm=True, facade=facade)
        self.assertTrue(result["ok"])
        steps = {step["id"]: step for step in result["steps"]}
        self.assertEqual(steps["comfy"]["status"], "skipped")
        self.assertTrue(any("不是 git 仓库" in w for w in result["warnings"]))
        self.assertEqual(config.load().get("comfy_extra_args"), ["--use-triton-backend"])
        self.assertEqual(config.load().get("skip_dependency_prep"), True)
        self.assertEqual(steps["launch"]["status"], "done")


class PluginDiscoverTests(unittest.TestCase):
    def test_env_manager_plugin_discovers_and_registers(self):
        with tempfile.TemporaryDirectory(prefix="env-plugin-") as tmp:
            base = Path(tmp)
            root = base / "app"
            home = base / "home"
            home.mkdir()
            src = ROOT / "plugins" / "env_manager"
            dest = root / "plugins" / "env_manager"
            dest.parent.mkdir(parents=True)
            shutil.copytree(src, dest, ignore=shutil.ignore_patterns("__pycache__"))
            stack = contextlib.ExitStack()
            self.addCleanup(stack.close)
            stack.enter_context(patch.dict(os.environ, {
                "AGENT_BRIDGE_HOME": str(home),
                "AGENT_BRIDGE_ROOT": str(root),
            }))
            stack.enter_context(patch.object(config, "ROOT", root))
            stack.enter_context(patch.object(config, "CONFIG_PATH", home / "config.json"))
            stack.enter_context(patch.object(config, "_data_root", None))
            stack.enter_context(patch.object(config, "_cache", None))
            stack.enter_context(patch.object(config, "_active_path", None))
            stack.enter_context(patch.object(plugins, "_loaded", None, create=True))
            stack.enter_context(patch.object(plugins, "_errors", [], create=True))
            stack.enter_context(patch.object(plugins, "_loading", False, create=True))
            stack.enter_context(patch.object(plugins, "_retiring_failed", set(), create=True))
            stack.enter_context(patch.object(plugins, "_services", {}, create=True))
            stack.enter_context(patch.object(plugins, "_event_subs", {}, create=True))
            (home / "config.json").write_text("{}", encoding="utf-8")
            with contextlib.redirect_stderr(io.StringIO()):
                loaded = plugins.discover(refresh=True)
            errors = plugins.errors()
            self.assertEqual(errors, [])
            ctx = next(item for item in loaded if item.plugin_id == "env_manager")
            self.assertEqual(ctx.manifest["name"], "环境管理")
            self.assertEqual(ctx.manifest["version"], "1.0.0")
            self.assertEqual(ctx.manifest["group"], "core")
            self.assertTrue(ctx.permissions["python"])
            self.assertIn("write", ctx.permissions["fs"])
            self.assertIn("https://raw.githubusercontent.com", ctx.permissions["http"])
            self.assertGreaterEqual(len(ctx.settings_schema or []), 3)
            routes = {(method, path) for method, path, _fn in ctx._routes}
            expected_routes = {
                ("GET", "/api/env_manager/inspect"),
                ("GET", "/api/env_manager/health"),
                ("GET", "/api/env_manager/snapshots"),
                ("POST", "/api/env_manager/packages/install"),
                ("POST", "/api/env_manager/packages/uninstall"),
                ("POST", "/api/env_manager/export-requirements"),
                ("POST", "/api/env_manager/snapshots/create"),
                ("GET", "/api/env_manager/snapshots/compare"),
                ("POST", "/api/env_manager/snapshots/compare"),
                ("POST", "/api/env_manager/snapshots/restore"),
                ("POST", "/api/env_manager/snapshots/delete"),
                ("POST", "/api/env_manager/start-args"),
                ("POST", "/api/env_manager/recipe/export"),
                ("GET", "/api/env_manager/recipe/export"),
                ("POST", "/api/env_manager/recipe/import"),
            }
            self.assertTrue(expected_routes <= routes)
            install_handler = next(fn for m, p, fn in ctx._routes
                                   if (m, p) == ("POST", "/api/env_manager/packages/install"))
            self.assertTrue(getattr(install_handler, "local_browser_only", False))
            self.assertTrue(any(panel["id"] == "env_manager" for panel in ctx._panels))
            self.assertTrue(any(prefix == "/plugin/env_manager" for prefix, _d in ctx._statics))
            caps = {cap["name"]: cap for cap in ctx._capabilities}
            for name in ("env.inspect", "env.health", "env.snapshot_create", "env.package_install"):
                self.assertIn(name, caps)
                self.assertTrue(caps[name]["admin_only"])
                self.assertEqual(caps[name]["scope"], "local")
            self.assertEqual(caps["env.inspect"]["kind"], "inventory")
            self.assertEqual(caps["env.health"]["kind"], "inventory")
            self.assertEqual(caps["env.snapshot_create"]["kind"], "action")
            self.assertEqual(caps["env.package_install"]["kind"], "action")
            service = ctx.consume_service("env.manager", provider_plugin="env_manager")
            self.assertIsInstance(service, dict)
            self.assertIn("inspect", service)
            self.assertIn("install_packages", service)

            # skip_dependency_prep 设置会在健康卡片中给出明确提示
            health_handler = next(fn for m, p, fn in ctx._routes
                                  if (m, p) == ("GET", "/api/env_manager/health"))
            schema = ctx.settings_schema or []
            plugin_settings.set_values("env_manager", schema, {"skip_dependency_prep": True})
            try:
                with patch.object(env_ops, "health_check",
                                  return_value={"ok": True, "items": [], "env": {}}) as hc:
                    with plugins.request_context("admin", "127.0.0.1"):
                        health = health_handler({"include_network": ["1"]})
                hc.assert_called_once()
                self.assertEqual(hc.call_args.kwargs.get("include_network"), True)
                self.assertTrue(health["skip_dependency_prep"])
                self.assertTrue(any(item["id"] == "skip_dependency_prep" for item in health["items"]))
            finally:
                plugin_settings.reset("env_manager", schema, ["skip_dependency_prep"])

            # 路由权限：非管理员 / 非回环拒绝
            with plugins.request_context("viewer", "127.0.0.1"):
                inspect_handler = next(fn for m, p, fn in ctx._routes
                                       if (m, p) == ("GET", "/api/env_manager/inspect"))
                with self.assertRaises(CliError) as denied:
                    inspect_handler({})
            self.assertEqual(denied.exception.code, "forbidden")
            # 写操作 confirm 必填（通过真实路由处理器，替换 env_ops 依赖前先校验）
            with plugins.request_context("admin", "127.0.0.1"):
                with self.assertRaises(CliError) as confirm_ctx:
                    install_handler({}, {})
            self.assertEqual(confirm_ctx.exception.code, "bad_param")
            restore = next(fn for _, p, fn in ctx._routes if p.endswith("/snapshots/restore"))
            with plugins.request_context("admin", "127.0.0.1"),                     patch.object(env_ops, "probe_comfy", return_value={"online": False}),                     patch.object(env_snapshot, "get_snapshot", return_value={}),                     patch.object(env_snapshot, "restore_snapshot", return_value={}) as worker,                     patch.object(ctx, "run_task", side_effect=lambda title, fn, **kw: fn(None)):
                for body in ({"id": "old123", "scope": "nodes"},
                             {"id": "old123", "confirm": True, "scope": "typo"}):
                    with self.assertRaises(CliError):
                        restore({}, body)
                worker.assert_not_called()
                restore({}, {"id": "old123", "confirm": True, "scope": "nodes"})
                self.assertEqual(worker.call_args.kwargs["scope"], "nodes")
            plugins._retire(ctx)
            sys.modules.pop("agentbridge_plugin_env_manager", None)


if __name__ == "__main__":
    unittest.main()
