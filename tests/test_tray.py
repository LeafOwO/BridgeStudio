"""Windows tray helper and background-server integration (no real tray icon needed)."""
from __future__ import annotations

import os
import sys
import tempfile
import threading
import types
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "py"), str(ROOT / "web"), str(ROOT / "tools")]

from agentbridge import tray  # noqa: E402


class TrayUnitTests(unittest.TestCase):
    def test_panel_url_uses_loopback_for_wildcard_hosts(self):
        self.assertEqual(tray.panel_url(None, 8196), "http://127.0.0.1:8196/")
        self.assertEqual(tray.panel_url("127.0.0.1", 8196), "http://127.0.0.1:8196/")
        self.assertEqual(tray.panel_url("localhost", 9000), "http://127.0.0.1:9000/")
        self.assertEqual(tray.panel_url("0.0.0.0", 8196), "http://127.0.0.1:8196/")
        self.assertEqual(tray.panel_url("::", 8196), "http://127.0.0.1:8196/")
        self.assertEqual(tray.panel_url("::1", 8196), "http://[::1]:8196/")
        self.assertEqual(tray.panel_url("203.0.113.20", 8197), "http://203.0.113.20:8197/")
        self.assertEqual(tray.panel_url("fe80::1", 8197), "http://[fe80::1]:8197/")

    def test_wanted_reads_flag_or_environment(self):
        self.assertFalse(tray.wanted(False, {}))
        self.assertTrue(tray.wanted(True, {}))
        self.assertTrue(tray.wanted(False, {"AGENT_BRIDGE_TRAY": "1"}))
        self.assertTrue(tray.wanted(False, {"AGENT_BRIDGE_TRAY": " 1 "}))
        self.assertFalse(tray.wanted(False, {"AGENT_BRIDGE_TRAY": "0"}))
        self.assertFalse(tray.wanted(False, {"AGENT_BRIDGE_TRAY": ""}))

    def test_unsupported_platform_and_command_routing(self):
        with patch.object(tray, "IS_WINDOWS", False):
            self.assertFalse(tray.supported())
            icon = tray.TrayIcon("http://127.0.0.1:8196/")
            self.assertFalse(icon.start())
            icon.stop()

        calls, opened, exited = [], threading.Event(), threading.Event()
        icon = tray.TrayIcon(
            "http://127.0.0.1:8196/", root_dir=ROOT,
            opener=lambda target: (calls.append(target), opened.set()),
            on_exit=lambda: (exited.set(), calls.append("exit")),
        )
        self.assertEqual(icon.MENU_OPEN, "打开 Bridge Studio 面板")
        self.assertIn("退出后台服务", icon.MENU_EXIT)
        self.assertFalse(icon._handle_command(999))
        self.assertTrue(icon._handle_command(tray.ID_OPEN_PANEL))
        self.assertTrue(opened.wait(2))
        opened.clear()
        self.assertTrue(icon._handle_command(tray.ID_OPEN_FOLDER))
        self.assertTrue(opened.wait(2))
        self.assertTrue(icon._handle_command(tray.ID_EXIT))
        self.assertTrue(exited.wait(2))
        self.assertEqual(calls[:2], ["http://127.0.0.1:8196/", str(ROOT)])
        self.assertIn("exit", calls)

    def test_windows_struct_layout_loads(self):
        if not tray.IS_WINDOWS:
            return
        api = tray._load_windows_api()
        nid = api["NOTIFYICONDATAW"]()
        self.assertEqual(nid.uID, 0)
        self.assertGreaterEqual(api["ctypes"].sizeof(api["NOTIFYICONDATAW"]), 900)

    def test_retry_and_explorer_restart_are_silent(self):
        class FakeNid:
            pass

        class FakeShell:
            def __init__(self):
                self.ops = []

            def Shell_NotifyIconW(self, op, _ptr):
                self.ops.append(op)
                self.flags = getattr(self, "flags", []) + [_ptr.uFlags]
                self.last = vars(_ptr)
                return self.ops[0] != tray.NIM_ADD or len(self.ops) > 1

        shell = FakeShell()
        icon = tray.TrayIcon("http://127.0.0.1:8196/")
        icon._api = {"NOTIFYICONDATAW": FakeNid, "shell32": shell,
                     "ctypes": types.SimpleNamespace(sizeof=lambda _cls: 1, byref=lambda x: x)}
        icon._hwnd = 1
        self.assertFalse(icon._notify(1))
        self.assertFalse(icon._icon_added)
        self.assertTrue(icon._notify(1))
        self.assertTrue(icon._notify(1))
        icon._icon_added = False  # Explorer restarted
        self.assertTrue(icon._notify(1))
        self.assertEqual(shell.ops, [tray.NIM_ADD, tray.NIM_ADD, tray.NIM_MODIFY, tray.NIM_ADD])
        self.assertEqual(shell.flags, [tray.NIF_MESSAGE | tray.NIF_ICON] * 4)
        for key in ('szInfo', 'szInfoTitle', 'szTip'):
            self.assertNotIn(key, shell.last)

    def test_background_host_and_launcher_request_tray(self):
        host_src = (ROOT / "companions" / "desktop" / "desktop_host.py").read_text(encoding="utf-8")
        self.assertIn("os.environ['AGENT_BRIDGE_TRAY'] = '1'", host_src)
        self.assertIn("os.environ.pop('AGENT_BRIDGE_TRAY', None)", host_src)
        import launch
        with tempfile.TemporaryDirectory() as tmp:
            log_dir = Path(tmp)
            with patch.object(launch.config, "state_dir", return_value=log_dir), \
                 patch.object(launch.subprocess, "Popen") as popen:
                log_path = launch.start_server(8197)
            self.assertTrue(log_path.is_file())
            args, kwargs = popen.call_args
            self.assertIn("web", args[0])
            self.assertEqual(args[0][args[0].index("--port") + 1], "8197")
            self.assertEqual(kwargs["env"]["AGENT_BRIDGE_TRAY"], "1")
            self.assertTrue(kwargs["creationflags"])


class TrayServerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import server
        cls.server = server

    def _run(self, *, tray_flag, env_value):
        server = self.server
        created = []

        class FakeServer:
            server_address = ("127.0.0.1", 48123)

            def __init__(self):
                self.shutdown_called = False

            def serve_forever(self):
                raise KeyboardInterrupt

            def shutdown(self):
                self.shutdown_called = True

        fake_http = FakeServer()

        class FakeTray:
            def __init__(self, url, **kwargs):
                self.url, self.kwargs, self.stopped = url, kwargs, False
                created.append(self)

            def start(self):
                return True

            def stop(self):
                self.stopped = True

        env = {"AGENT_BRIDGE_TRAY": env_value if env_value is not None else ""}
        with patch.dict(os.environ, env, clear=False):
            with patch.object(server.config, "load",
                              return_value={"_root": str(ROOT), "local_auto_login": True}), \
                 patch.object(server.plugins, "discover", return_value=[]), \
                 patch.object(server.plugins, "all_routes", return_value=[]), \
                 patch.object(server, "ensure_auth", return_value={"fixture": "admin"}), \
                 patch.object(server, "BoundedThreadingHTTPServer", return_value=fake_http), \
                 patch.object(server, "lan_ip", return_value="127.0.0.1"), \
                 patch.object(server.update, "start_check"), \
                 patch.object(server.tray_mod, "supported", return_value=True), \
                 patch.object(server.tray_mod, "TrayIcon", FakeTray):
                rc = server.main(tray=tray_flag)
        return rc, created, fake_http

    def test_background_flag_creates_and_stops_tray(self):
        rc, created, fake_http = self._run(tray_flag=True, env_value=None)
        self.assertEqual(rc, 0)
        self.assertEqual(len(created), 1)
        icon = created[0]
        self.assertEqual(icon.url, "http://127.0.0.1:48123/")
        self.assertEqual(icon.kwargs["root_dir"], ROOT)
        self.assertNotIn("tooltip", icon.kwargs)
        self.assertTrue(callable(icon.kwargs["on_exit"]))
        icon.kwargs["on_exit"]()
        self.assertTrue(fake_http.shutdown_called)
        self.assertTrue(icon.stopped)

    def test_environment_flag_creates_tray(self):
        rc, created, _ = self._run(tray_flag=False, env_value="1")
        self.assertEqual(rc, 0)
        self.assertEqual(len(created), 1)

    def test_tray_is_absent_when_not_requested(self):
        for env in (None, "0"):
            with self.subTest(env=env):
                rc, created, _ = self._run(tray_flag=False, env_value=env)
                self.assertEqual(rc, 0)
                self.assertEqual(created, [])


if __name__ == "__main__":
    unittest.main()
