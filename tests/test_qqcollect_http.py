"""HTTP dispatch gate for qqcollect local_browser_only in a disposable full copy."""
from __future__ import annotations

from contextlib import ExitStack
import http.client
import json
import os
from pathlib import Path
import secrets
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import source_release


class QqcollectHttpGate(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        stack = ExitStack()
        cls.addClassCleanup(stack.close)
        app = Path(stack.enter_context(tempfile.TemporaryDirectory(dir=ROOT / "tests", prefix="qa-qqcollect-http-")))
        for name, data in source_release.collect().items():
            dest = app / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)
        home = app / "home"
        home.mkdir()
        (home / "config.json").write_text(json.dumps({
            "local_auto_login": False, "lora_manager": False,
            "output_dir": str(home / "output"), "input_dir": str(home / "input"),
        }), encoding="utf-8")
        stack.enter_context(patch.dict(os.environ))
        for key in list(os.environ):
            if key.upper().startswith(("AGENT_BRIDGE_", "COMFY", "INTAKE_", "EXTRACTOR_", "TAG_LIBRARY_", "PREVIZ_")) or key.endswith("_PROXY"):
                del os.environ[key]
        os.environ.update(
            AGENT_BRIDGE_ROOT=str(app), AGENT_BRIDGE_HOME=str(home),
            INTAKE_STATE=str(home / "intake"), INTAKE_VAULT=str(home / "vault"),
            INTAKE_REGISTRY=str(home / "intake/registry.json"), EXTRACTOR_HOME=str(home / "extractor"),
        )
        stack.enter_context(patch.object(sys, "path", [str(app / "py"), str(app / "web"), *sys.path]))
        stack.enter_context(patch.dict(sys.modules))
        for name in list(sys.modules):
            if name == "agentbridge" or name.startswith(("agentbridge.", "agentbridge_plugin_")) or name in ("server", "upgrade"):
                del sys.modules[name]
        from agentbridge import plugins
        import server
        cls.plugins, cls.server = plugins, server
        cls.key = secrets.token_hex(24)
        cls.viewer_key = secrets.token_hex(24)
        handler = type("LocalBrowser", (server.Handler,), {"tokens": {cls.key: "admin", cls.viewer_key: "viewer"}})
        httpd = server.BoundedThreadingHTTPServer(("127.0.0.1", 0), handler)
        stack.callback(httpd.server_close)
        cls.address = httpd.server_address
        cls.origin = "http://%s:%s" % cls.address
        cls.installed = {p.plugin_id: p for p in plugins.discover()}
        if plugins.errors():
            raise RuntimeError(plugins.errors())
        cls.assertIn_plugin = "qqcollect" in cls.installed
        thread = threading.Thread(target=httpd.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        stack.callback(thread.join, 3)
        stack.callback(httpd.shutdown)

    def request(self, path, body=None, *, headers=None):
        conn = http.client.HTTPConnection(*self.address, timeout=5)
        base = {"Authorization": "Bearer " + self.key, "Host": "%s:%s" % self.address}
        if body is not None:
            base.update({"Content-Type": "application/json", "Origin": self.origin})
        if headers:
            base.update(headers)
            for k in list(base):
                if base[k] is None:
                    del base[k]
        raw = None if body is None else json.dumps(body)
        try:
            conn.request("GET" if body is None else "POST", path, raw, base)
            with conn.getresponse() as reply:
                data = reply.read()
                return reply.status, reply.headers, data
        finally:
            conn.close()

    def test_plugin_loaded_and_static_page_served_with_csp(self):
        self.assertTrue(self.assertIn_plugin)
        status, headers, body = self.request("/plugin/qqcollect/")
        self.assertEqual(status, 200)
        self.assertIn("default-src 'none'", headers.get("Content-Security-Policy", ""))
        self.assertIn("群聊采集器".encode("utf-8"), body)

    def test_local_browser_only_dispatch(self):
        status, _, body = self.request("/api/qqcollect/status")
        self.assertEqual(status, 200)
        payload = json.loads(body)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["data"]["job"]["state"], "idle")
        bad_headers = [
            {"Sec-Fetch-Site": "cross-site"},
            {"Sec-Fetch-Site": "same-site"},
            {"Forwarded": "proto=https"},
            {"X-Forwarded-Host": "localhost"},
            {"X-Forwarded-For": "192.0.2.2"},
            {"Host": "example.invalid"},
        ]
        for extra in bad_headers:
            with self.subTest(headers=extra):
                status, _, _ = self.request("/api/qqcollect/status", headers=extra)
                self.assertEqual(status, 403)
        self.assertEqual(self.request("/api/qqcollect/cancel", {}, headers={"Origin": "https://example.invalid"})[0], 403)
        self.assertEqual(self.request("/api/qqcollect/cancel", {}, headers={"Origin": None})[0], 403)
        self.assertEqual(self.request("/api/qqcollect/cancel", {}, headers={"X-Forwarded-For": "192.0.2.2"})[0], 403)
        status, _, body = self.request("/api/qqcollect/cancel", {})
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["data"]["job"]["state"], "idle")

    def test_viewer_shell_ok_but_api_forbidden(self):
        headers = {"Authorization": "Bearer " + self.viewer_key}
        status, _, body = self.request("/plugin/qqcollect/", headers=headers)
        self.assertEqual(status, 200)
        self.assertIn("群聊采集器".encode("utf-8"), body)
        status, _, body = self.request("/api/qqcollect/status", headers=headers)
        self.assertEqual(status, 403)
        self.assertEqual(json.loads(body)["error"]["code"], "forbidden")


if __name__ == "__main__":
    unittest.main()
