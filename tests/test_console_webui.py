"""文件与终端（K-20）、ComfyUI 原生入口（K-14）与远端状态路由（K-17）。"""
from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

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

from agentbridge import comfy, config, plugin_settings, plugins  # noqa: E402
from agentbridge.output import CliError  # noqa: E402
import server  # noqa: E402

COMFY = WORK / "comfy"
COMFY.mkdir()
(COMFY / "notes.txt").write_text("hello", encoding="utf-8")
(COMFY / "sub").mkdir()
(COMFY / "sub" / "a.txt").write_text("nested", encoding="utf-8")
(COMFY / "bin.dat").write_bytes(b"\x00\x01\x02binary")


def _route(ctx, method, path):
    for m, p, fn in ctx._routes:
        if m == method and p == path:
            return fn
    raise AssertionError(f"missing route {method} {path}")


def _data(result):
    status, _headers, payload = result
    return status, json.loads(payload.decode("utf-8"))["data"]


class ConsoleWebuiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with contextlib.redirect_stderr(io.StringIO()):
            plugins.discover(refresh=True)
        assert not plugins.errors(), plugins.errors()
        cls.console = next(c for c in plugins.discover() if c.plugin_id == "console")
        cls.webui = next(c for c in plugins.discover() if c.plugin_id == "webui")
        config.update(lambda c: c.__setitem__("comfy_dir", str(COMFY)))

    def _set_instance(self, url, remote):
        config.update(lambda c: (
            c.__setitem__("comfy_dir", str(COMFY)),
            c.__setitem__("instances", [{"id": "default", "name": "默认实例",
                                          "comfy_url": url, "comfy_dir": str(COMFY),
                                          "remote": remote}]),
            c.__setitem__("active_instance", "default"),
            c.__setitem__("comfy_url", url),
            c.__setitem__("remote", remote),
            c.__setitem__("allow_remote_comfy", False),
        ))

    def setUp(self):
        self._set_instance("http://127.0.0.1:8188", False)

    def _admin(self):
        return plugins.request_context("admin", "127.0.0.1")

    def test_console_roots_list_read_save_and_locks(self):
        roots = _route(self.console, "GET", "/api/console/roots")
        list_dir = _route(self.console, "POST", "/api/console/list")
        read_file = _route(self.console, "POST", "/api/console/read")
        save_file = _route(self.console, "POST", "/api/console/save")
        with self._admin():
            data = plugins.call_route(roots, {})
            ids = [r["id"] for r in data["roots"]]
            self.assertEqual(ids, ["comfy", "state"])
            listed = plugins.call_route(list_dir, {}, {"root_id": "comfy", "path": ""})
            names = [e["name"] for e in listed["entries"]]
            self.assertIn("notes.txt", names)
            self.assertIn("sub", names)
            with self.assertRaises(CliError) as ex:
                plugins.call_route(list_dir, {}, {"root_id": "comfy", "path": "../"})
            self.assertEqual(ex.exception.code, "path_denied")

            opened = plugins.call_route(read_file, {}, {"root_id": "comfy", "path": "notes.txt"})
            self.assertEqual(opened["content"], "hello")
            sha = opened["sha256"]
            # 保存需要 confirm、乐观锁匹配
            with self.assertRaises(CliError):
                plugins.call_route(save_file, {}, {"root_id": "comfy", "path": "notes.txt", "content": "x", "expected_sha256": sha})
            saved = plugins.call_route(save_file, {}, {"root_id": "comfy", "path": "notes.txt", "content": "x", "expected_sha256": sha, "confirm": True})
            self.assertTrue(saved["saved"])
            self.assertEqual((COMFY / "notes.txt").read_text(encoding="utf-8"), "x")
            with self.assertRaises(CliError) as ex:
                plugins.call_route(save_file, {}, {"root_id": "comfy", "path": "notes.txt", "content": "y", "expected_sha256": sha, "confirm": True})
            self.assertEqual(ex.exception.code, "stale_file")
            backups = list(config.state_dir("console_backups").glob("*/*"))
            self.assertTrue(backups)
            new_file = plugins.call_route(save_file, {}, {"root_id": "comfy", "path": "sub/new.txt", "content": "new", "confirm": True})
            self.assertTrue(new_file["saved"])
            self.assertEqual((COMFY / "sub" / "new.txt").read_text(encoding="utf-8"), "new")
            # GBK 文本可读取，保存后统一按 UTF-8 写盘
            gbk_file = COMFY / "gbk.txt"
            gbk_file.write_bytes("中文 GBK".encode("gbk"))
            opened_gbk = plugins.call_route(read_file, {}, {"root_id": "comfy", "path": "gbk.txt"})
            self.assertEqual(opened_gbk["content"], "中文 GBK")
            saved_gbk = plugins.call_route(save_file, {}, {
                "root_id": "comfy", "path": "gbk.txt", "content": opened_gbk["content"] + "，已编辑",
                "expected_sha256": opened_gbk["sha256"], "confirm": True,
            })
            self.assertTrue(saved_gbk["saved"])
            self.assertEqual(gbk_file.read_text(encoding="utf-8"), "中文 GBK，已编辑")
            with self.assertRaises(CliError):
                plugins.call_route(save_file, {}, {"root_id": "comfy", "path": "nodir/new.txt", "content": "x", "confirm": True})
            with self.assertRaises(CliError) as ex:
                plugins.call_route(read_file, {}, {"root_id": "comfy", "path": "bin.dat"})
            self.assertEqual(ex.exception.code, "bad_param")
            # 大小上限：设置项生效
            schema = plugins.settings_schema("console")
            plugin_settings.set_values("console", schema, {"max_kb": 64})
            try:
                big = COMFY / "big.txt"
                big.write_text("a" * (65 * 1024), encoding="utf-8")
                with self.assertRaises(CliError) as ex:
                    plugins.call_route(read_file, {}, {"root_id": "comfy", "path": "big.txt"})
                self.assertEqual(ex.exception.code, "too_large")
            finally:
                plugin_settings.reset("console", schema)

    def test_console_terminal_and_roles(self):
        terminal = _route(self.console, "POST", "/api/console/terminal")
        fake = Mock(return_value={"opened": True, "pid": 99})
        with patch.object(self.console.facade, "open_terminal", fake):
            with self._admin():
                res = plugins.call_route(terminal, {}, {"root_id": "comfy", "path": "", "confirm": True})
                self.assertTrue(res["opened"])
                self.assertEqual(fake.call_count, 1)
                with self.assertRaises(CliError):
                    plugins.call_route(terminal, {}, {"root_id": "comfy", "path": ""})
                with self.assertRaises(CliError):
                    plugins.call_route(terminal, {}, {"root_id": "comfy", "path": "../", "confirm": True})
        with plugins.request_context("viewer", "127.0.0.1"):
            with self.assertRaises(CliError) as ex:
                plugins.call_route(_route(self.console, "GET", "/api/console/roots"), {})
            self.assertEqual(ex.exception.code, "forbidden")

    def test_webui_status_log_and_remote_policy(self):
        status = _route(self.webui, "GET", "/api/webui/status")
        log_route = _route(self.webui, "GET", "/api/webui/log")
        stats = {"system": {"comfyui_version": "0.test"}, "devices": [{"name": "GPU0", "vram_total": 100, "vram_free": 50}]}
        with patch("agentbridge.remote.probe", return_value={"ok": True, "error_code": "", "message": "", "stats": stats}):
            with self._admin():
                data = plugins.call_route(status, {})
                self.assertTrue(data["up"])
                self.assertEqual(data["version"], "0.test")
                self.assertEqual(data["devices"][0]["name"], "GPU0")
                log_data = plugins.call_route(log_route, {})
                self.assertIn("batches", log_data)
        config.update(lambda c: c.__setitem__("comfy_url", "http://gpu.example.invalid:8188"))
        with self._admin():
            denied = plugins.call_route(status, {})
            self.assertFalse(denied["up"])
            self.assertEqual(denied["error_code"], "remote_not_allowed")
        config.update(lambda c: c.__setitem__("allow_remote_comfy", True))
        with patch("agentbridge.remote.probe", return_value={"ok": True, "error_code": "", "message": "", "stats": stats}):
            with self._admin():
                allowed = plugins.call_route(status, {})
                self.assertTrue(allowed["up"])
        with plugins.request_context("viewer", "127.0.0.1"):
            with self.assertRaises(CliError) as ex:
                plugins.call_route(status, {})
            self.assertEqual(ex.exception.code, "forbidden")
            with self.assertRaises(CliError):
                plugins.call_route(log_route, {})

    def test_native_tab_only_returns_ready_local_target(self):
        route = _route(self.webui, "GET", "/api/webui/desktop")
        status = _route(self.webui, "GET", "/api/webui/status")
        self.assertTrue(route.local_browser_only)
        with plugins.request_context("viewer", "127.0.0.1"), self.assertRaises(CliError):
            plugins.call_route(route, {})
        with plugins.request_context("admin", "192.0.2.1"), self.assertRaises(CliError):
            plugins.call_route(route, {})
        with self._admin(), patch("agentbridge.remote.probe") as probe:
            probe.return_value = {"ok": False, "error_code": "unreachable"}
            self.assertEqual(plugins.call_route(route, {})[0], 503)
            for stats in ({}, {"system": {}, "devices": "GPU"}, {"devices": []}):
                probe.return_value = {"ok": True, "stats": stats}
                self.assertEqual(plugins.call_route(status, {})["error_code"], "not_comfy")
                self.assertEqual(plugins.call_route(route, {})[0], 409)
            probe.return_value = {"ok": True, "stats": {"system": {"os": "nt"}, "devices": []}}
            for port in (8188, 18188):
                url = f"http://127.0.0.1:{port}"
                self._set_instance(url, False)
                code, headers, body = plugins.call_route(route, {"url": "https://example.invalid"})
                self.assertEqual((code, body), (200, url.encode()))
                self.assertIn("no-store", headers["Cache-Control"])
            self._set_instance("http://gpu.example.invalid:8188", True)
            probe.reset_mock()
            self.assertEqual(plugins.call_route(route, {})[0], 403)
            probe.assert_not_called()

    def test_webui_log_reads_selected_batch(self):
        route = _route(self.webui, "POST", "/api/webui/log")
        logs = config.state_dir("logs")
        with self._admin():
            for index in range(2):
                name = f"comfy_run_20260101_123456_00000{index}.log"
                (logs / name).write_text(f"batch {index}", encoding="utf-8")
            for index in range(2):
                name = f"comfy_run_20260101_123456_00000{index}.log"
                result = plugins.call_route(route, {}, {"name": name})
                self.assertEqual(result["name"], name)
                self.assertIn(f"batch {index}", result["text"])

    def test_remote_status_route_reports_policy(self):
        config.update(lambda c: c.__setitem__("comfy_url", "http://gpu.example.invalid:8188"))
        config.update(lambda c: c.__setitem__("allow_remote_comfy", False))
        with self._admin():
            status, data = _data(server.api_remote_status({}))
            self.assertEqual(status, 200)
            self.assertFalse(data["allowed"])
            self.assertEqual(data["probe"]["error_code"], "remote_not_allowed")
            self.assertFalse(data["tunnel"]["configured"])

    def test_remote_gate_covers_active_instance_and_comfy_client(self):
        url = "http://gpu.example.invalid:8188"
        stats = {"system": {"comfyui_version": "0.test"}, "devices": []}
        status = _route(self.webui, "GET", "/api/webui/status")
        # 实例 remote:true + 全局 false：webui/status 与 ComfyClient 均放行
        self._set_instance(url, True)
        with patch("agentbridge.remote.probe", return_value={"ok": True, "error_code": "", "message": "", "stats": stats}):
            with self._admin():
                allowed = plugins.call_route(status, {})
                self.assertTrue(allowed["up"])
        client = comfy.ComfyClient(timeout=0.01)
        self.assertEqual(client.base_url, url)
        client.close()
        # 实例 remote:false + 全局 false：webui/status 拒绝，ComfyClient 抛 remote_not_allowed
        self._set_instance(url, False)
        with self._admin():
            denied = plugins.call_route(status, {})
            self.assertEqual(denied["error_code"], "remote_not_allowed")
        with self.assertRaises(CliError) as ex:
            comfy.ComfyClient(timeout=0.01)
        self.assertEqual(ex.exception.code, "remote_not_allowed")
        # 回环地址不受门禁影响
        self._set_instance("http://127.0.0.1:8188", False)
        local = comfy.ComfyClient(timeout=0.01)
        self.assertEqual(local.base_url, "http://127.0.0.1:8188")
        local.close()


if __name__ == "__main__":
    unittest.main()
