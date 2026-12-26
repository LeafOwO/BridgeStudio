"""Isolated plugin routes with synthetic config, TCP/HTTP, clock and process handles."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path, PureWindowsPath
import socket
import subprocess
import sys
import threading
from types import ModuleType
import unittest
from unittest.mock import MagicMock, Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "py"))

from agentbridge.output import CliError

# Never import the live config (even its module initialization probes the data root).
STUBS = {"agentbridge.config": ModuleType("agentbridge.config"), "agentbridge.comfy": Mock()}
with patch.dict(sys.modules, STUBS):
    from agentbridge import plugins
    from agentbridge.services import status as service

ROUTE = "/api/status/launcher"
START = {"action": "start"}
BASE = PureWindowsPath(ROOT) if ROOT.drive else PureWindowsPath("X:", "/synthetic")
SCRIPT = BASE / "synthetic only" / "Start Comfy.bat"


class LauncherTests(unittest.TestCase):
    def replace(self, obj, name, value):
        p = patch.object(obj, name, value)
        self.addCleanup(p.stop)
        return p.start()

    def setUp(self):
        for obj, name in [(socket, "socket"), (socket, "getaddrinfo"), (subprocess, "Popen")]:
            guard = self.replace(obj, name, Mock(side_effect=AssertionError("real I/O: " + name)))
            self.addCleanup(guard.assert_not_called)
        with patch.object(plugins, "PluginStore"):
            ctx, entry = plugins._prepare(ROOT / "plugins" / "status")
        self.cfg = {"comfy_url": "http://127.0.0.1:8188", "comfy_start_bat": str(SCRIPT)}
        ctx.config = self.load = Mock(return_value=self.cfg)
        # Use the actual package loader and role/remote context, without discovery or a server.
        with patch.dict(sys.modules, {**STUBS, "agentbridge.services.status": service}):
            plugins._setup_local(ctx, entry)
            self.mod = sys.modules[ctx._package + ".launcher"]
        self.ctx = ctx
        self.handlers = {(method, path): handler for method, path, handler in ctx._routes}
        m = self.mod
        self.replace(m, "_WINDOWS", True)
        self.exists = self.replace(m, "isfile", Mock(return_value=True))
        self.real_port, self.real_online, self.real_spawn = m._port_free, m._online, m._spawn
        self.free = self.replace(m, "_port_free", Mock(return_value=True))
        self.online = self.replace(m, "_online", Mock(return_value=False))
        self.spawn = self.replace(m, "_spawn", Mock())
        self.spawn.return_value.poll.return_value = None
        self.thread = self.replace(m, "Thread", Mock())
        self.now = 0.0
        self.replace(m, "time", Mock(monotonic=lambda: self.now, sleep=self.advance))

    def advance(self, seconds):
        self.now += seconds

    def call(self, method="GET", body=None, *, role="admin", remote="127.0.0.1", query=None):
        with plugins.request_context(role, remote):
            result = plugins.call_route(self.handlers[method, ROUTE], query or {}, body)
        self.assertEqual({k: type(v) for k, v in result.items()},
                         dict(configured=bool, online=bool, starting=bool, script=str, message=str))
        self.assertNotIn(str(SCRIPT.parent), str(result))
        return result

    def start(self):
        return self.call("POST", START)

    def work(self):
        kwargs = self.thread.call_args.kwargs
        self.assertTrue(kwargs["daemon"])
        kwargs["target"](*kwargs["args"])

    def test_routes_and_existing_cli(self):
        self.assertEqual(set(self.handlers), {("GET", ROUTE), ("POST", ROUTE), ("POST", "/api/status/comfy-log"), ("GET", "/api/status/metrics"), ("POST", "/api/status/renderer")})
        self.assertEqual(self.ctx._commands, [service.register])
        parser = argparse.ArgumentParser()
        self.ctx._commands[0](parser.add_subparsers(), parser)
        args = parser.parse_args(["up", "--wait", "12"])
        self.assertIs(args.handler, service.run_up)
        self.assertEqual(args.wait, 12)
        self.assertEqual(self.ctx._capabilities[0]["name"], "system.status")

    def test_roles_and_sources_fail_before_config(self):
        for role, remote in [(None, None), ("viewer", "127.0.0.1"), ("admin", None),
                             ("admin", "203.0.113.5"), (None, "::1"), ("guest", "::1")]:
            for method in ("GET", "POST"):
                with self.subTest(role=role, remote=remote, method=method), self.assertRaises(CliError) as e:
                    self.call(method, START, role=role, remote=remote)
                self.assertEqual(e.exception.code, "forbidden")
        self.load.assert_not_called()
        self.assertTrue(self.call(remote="::1", query={"t": ["synthetic"]})["configured"])

    def test_strict_body_and_query(self):
        for body in [None, [], "start", {"action": "stop"}, {"action": "START"},
                     *({**START, key: "unused"} for key in ("path", "args", "cmd", "comfy_start_bat", "wait"))]:
            with self.assertRaises(CliError) as e:
                self.call("POST", body)
            self.assertEqual(e.exception.code, "bad_param")
        for method in ("GET", "POST"):
            with self.assertRaises(CliError):
                self.call(method, START, query={"path": ["unused"]})
        self.load.assert_not_called()
        self.thread.assert_not_called()

    def test_unconfigured_and_invalid_scripts(self):
        for value in ("", None, 12, "relative.bat", "//host/share/run.bat", str(SCRIPT.with_suffix(".exe")),
                      str(SCRIPT) + '" /c "other.bat', str(BASE / "%var%.bat"), str(BASE / "a&b.bat")):
            self.cfg["comfy_start_bat"] = value
            self.assertFalse(self.start()["configured"])
        self.exists.assert_not_called()
        self.cfg["comfy_start_bat"] = str(SCRIPT)
        self.exists.return_value = False
        self.assertEqual(self.call()["script"], "")
        self.assertIn("comfy_start_bat", self.start()["message"])
        self.thread.assert_not_called()

    def test_non_windows_and_nonlocal_never_probe(self):
        self.mod._WINDOWS = False
        self.assertFalse(self.start()["configured"])
        self.load.assert_not_called()
        self.mod._WINDOWS = True
        for url in (None, "http://0.0.0.0", "http://203.0.113.7", "http://localhost.invalid", "file://localhost",
                    "http://localhost:0", "http://localhost:99999", "http://name@127.0.0.1", "http://[::1",
                    "http://localhost/other", "http://127.0.0.1?foo", "http://[::1%25x]"):
            self.cfg["comfy_url"] = url
            self.assertFalse(self.start()["configured"])
        self.free.assert_not_called()
        self.online.assert_not_called()
        self.exists.assert_not_called()
        self.thread.assert_not_called()
        self.assertEqual(self.mod._target("http://[::1]:8188/").hosts, ("::1",))
        self.assertEqual(self.mod._target("http://localhost:8188").hosts[0], "127.0.0.1")

    def test_online_or_occupied_is_not_a_start(self):
        self.free.return_value = False
        self.assertIn("占用", self.start()["message"])
        self.online.return_value = True
        self.assertTrue(self.start()["online"])
        self.cfg["comfy_start_bat"] = ""
        state = self.call()
        self.assertTrue(state["online"])
        self.assertFalse(state["configured"])
        self.thread.assert_not_called()
        self.spawn.assert_not_called()

    def test_async_success_and_repeated_requests(self):
        self.assertEqual(self.call()["script"], SCRIPT.name)
        self.thread.assert_not_called()
        self.assertTrue(self.start()["starting"])
        self.assertTrue(self.start()["starting"])
        self.assertTrue(self.call()["starting"])
        self.thread.return_value.start.assert_called_once_with()
        self.spawn.assert_not_called()
        self.online.side_effect = [False, False, True, True]
        self.work()
        self.spawn.assert_called_once_with(SCRIPT)
        self.free.return_value = False
        result = self.start()
        self.assertTrue(result["online"])
        self.assertFalse(result["starting"])
        self.thread.assert_called_once()

    def test_port_taken_while_waiting_for_worker(self):
        self.start()
        self.free.return_value = False
        self.work()
        self.assertFalse(self.call()["starting"])
        self.spawn.assert_not_called()

    def test_upstream_online_when_worker_runs(self):
        self.start()
        self.online.return_value = True
        self.work()
        self.spawn.assert_not_called()

    def test_concurrent_posts_reserve_only_one_worker(self):
        gate = threading.Barrier(12, timeout=5)

        def submit(_):
            gate.wait()
            return self.start()["starting"]

        with ThreadPoolExecutor(max_workers=12) as pool:
            self.assertTrue(all(pool.map(submit, range(12))))
        self.thread.assert_called_once()
        self.online.side_effect = [False, True]
        self.work()
        self.spawn.assert_called_once_with(SCRIPT)

    def test_config_and_thread_errors(self):
        self.load.side_effect = OSError(str(SCRIPT))
        self.assertFalse(self.start()["configured"])
        self.load.side_effect = None
        self.thread.return_value.start.side_effect = RuntimeError(str(SCRIPT))
        self.assertFalse(self.start()["starting"])
        self.assertIn("冷却", self.start()["message"])
        self.spawn.assert_not_called()

    def test_spawn_failure_cools_down_and_recovers(self):
        self.spawn.side_effect = OSError(str(SCRIPT))
        self.start()
        self.work()
        self.assertIn("失败", self.call()["message"])
        self.assertFalse(self.start()["starting"])
        self.thread.assert_called_once()
        self.advance(self.mod._COOLDOWN)
        self.assertTrue(self.start()["starting"])
        self.assertEqual(self.thread.call_count, 2)

    def test_timeout_does_not_kill_or_duplicate_live_process(self):
        self.start()
        self.work()
        self.assertEqual(self.now, self.mod._WAIT)
        self.assertIn("超时", self.call()["message"])
        self.advance(self.mod._COOLDOWN)
        self.assertFalse(self.start()["starting"])
        process = self.spawn.return_value
        process.terminate.assert_not_called()
        process.kill.assert_not_called()
        process.poll.return_value = 0
        self.assertTrue(self.start()["starting"])

    def test_early_process_failure(self):
        self.spawn.return_value.poll.return_value = 1
        self.start()
        self.work()
        self.assertEqual(self.now, 0)
        self.assertIn("失败", self.call()["message"])

    def test_exclusive_bind_and_http_are_synthetic(self):
        target = self.mod._target(self.cfg["comfy_url"])
        tcp = self.replace(self.mod, "socket", MagicMock())
        sock = tcp.socket.return_value.__enter__.return_value
        self.assertTrue(self.real_port(target))
        sock.bind.assert_called_once_with(("127.0.0.1", 8188))
        sock.bind.side_effect = OSError("busy")
        self.assertFalse(self.real_port(target))
        client = self.replace(self.mod.http.client, "HTTPConnection", MagicMock()).return_value
        reply = client.getresponse.return_value.__enter__.return_value
        for code, data, expected in [(302, b"", False), (200, b"other", False), (200, b"{}", False),
                                     (200, b'{"system":{},"devices":[]}', True)]:
            reply.status = code
            reply.read.return_value = data
            self.assertEqual(self.real_online(target), expected)
        client.request.assert_called_with("GET", "/system_stats")
        self.assertEqual(client.close.call_count, 4)

    def test_fixed_windows_command_no_shell_or_request_args(self):
        from agentbridge.services import comfy_log
        with patch.object(comfy_log, "start", return_value=("handle", None)) as start:
            self.assertEqual(self.real_spawn(SCRIPT), "handle")
            start.assert_called_once_with(SCRIPT)
        line = comfy_log.redact('Error at ' + str(BASE / 'User' / 'work' / 'file.py') + ' Authorization: bearer credential')
        self.assertNotIn("credential", line)
        self.assertNotIn("User", line)
        self.assertIn("Error", line)


if __name__ == "__main__":
    unittest.main()
