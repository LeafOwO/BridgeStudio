"""Offline prompt preview tests. All fixtures and HTTP responses are synthetic."""
import argparse
import json
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "py"), str(ROOT)]
from agentbridge.output import CliError
from agentbridge.services import prompt_sources as sources, prompt
from plugins.prompt import plugin


class Preview(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.cfg = {"_root": tmp.name, "comfy_url": "https://example.org", "allow_remote_comfy": True}
        cfg = patch.object(sources.config, "load", return_value=self.cfg)
        cfg.start()
        self.addCleanup(cfg.stop)

    def test_pool_and_cli_without_comfy(self):
        pools = self.root / "pools"
        pools.mkdir()
        data = pools / "items.json"
        data.write_text('[{"caption":"{{sky}} [CHARACTER]", "sky":"blue"}]')
        (pools / "registry.json").write_text(json.dumps({"demo": {"file": str(data)}}))
        parser = argparse.ArgumentParser()
        prompt.register(parser.add_subparsers(), parser)
        args = parser.parse_args("prompt preview --source pool --pool demo --seed 0".split())
        args.human = False
        with patch.object(sources, "emit_ok") as emit, patch.object(sources, "ComfyClient") as client:
            self.assertEqual(args.handler(args), 0)
            result = emit.call_args.args[0]
            self.assertEqual(result["text"], "blue [CHARACTER]")
            self.assertEqual(result["seed"], 0)
            self.assertNotIn(str(data), str(sources.catalog()))
            client.assert_not_called()
        data.write_text("[]")
        with self.assertRaises(CliError) as err:
            sources.preview({"source": "pool", "pool": "demo"})
        self.assertNotIn(str(data), str(err.exception))

    def test_validation_before_network(self):
        with patch.object(sources, "ComfyClient") as client:
            for body in [None, {}, {"source": []}, {"source": "missing"}, {"source": "pool"},
                         {"source": "wardrobe", "url": "anything"},
                         {"source": "wardrobe", "pool": "demo"}, {"source": "wardrobe"},
                         *[{"source": "wardrobe", "seed": s}
                           for s in (True, -1, 1.5, "2", 2**53)]]:
                with self.subTest(body=body), self.assertRaises(CliError):
                    sources.preview(body)
            client.assert_not_called()

    def test_browser_guard(self):
        ctx = Mock()
        plugin.setup(ctx)
        self.assertEqual(ctx.register_route.call_count, 2)
        for call in ctx.register_route.call_args_list:
            method, path, handler = call.args
            self.assertEqual(method, "POST")
            self.assertTrue(handler.local_browser_only and handler.no_store)
            for role, local in (("viewer", True), ("admin", False)):
                ctx.current_role.return_value = role
                ctx.is_loopback.return_value = local
                with self.assertRaises(CliError) as err:
                    handler({}, {})
                self.assertEqual(err.exception.code, "forbidden")

    def start_server(self):
        calls, replies = [], {}
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                raw = self.rfile.read(int(self.headers.get("Content-Length", "0")))
                calls.append((self.command, self.path, json.loads(raw) if raw else None))
                code, data = replies[self.path.rsplit("/", 1)[-1]]
                self.send_response(code)
                self.send_header("Location", "/unexpected")
                self.end_headers()
                self.wfile.write(data if isinstance(data, bytes) else json.dumps(data).encode())

            do_POST = do_GET

        server = HTTPServer(("127.0.0.1", 0), Handler)
        self.addCleanup(server.server_close)
        thread = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        self.cfg["comfy_url"] = "http://127.0.0.1:" + str(server.server_port)
        replies["health"] = (200, {"ok": True, "version": "6.1.0", "levels": ["sfw"]})
        return calls, replies

    def test_http_preview_and_repeat(self):
        calls, replies = self.start_server()
        replies["roll"] = (200, {"text": "clouds", "report": {"real_level": 0},
                                 "cn_summary": "云", "state": {"private": "not returned"}})
        result = sources.preview({"source": "wardrobe"})
        self.assertEqual(calls, [
            ("GET", "/anima-wardrobe-v6/health", None),
            ("POST", "/anima-wardrobe-v6/roll", {"nsfw_level": "sfw", "section": "all",
                                                "role_pick": False, "scene_pick": False, "seed": result["seed"]})])
        self.assertNotIn("state", result)
        self.assertEqual(result["summary"], "云")
        self.assertEqual(result, sources.preview({"source": "wardrobe", "seed": result["seed"]}))

    def test_health_failures_never_roll(self):
        calls, replies = self.start_server()
        for response in [(404, {}), (302, {}), (500, {"traceback": "private data"}),
                         (200, b"invalid"), (200, b"x" * 524289),
                         (200, {"ok": True, "version": "7.0.0", "levels": ["sfw"]})]:
            replies["health"] = response
            with self.assertRaises(CliError) as err:
                sources.preview({"source": "wardrobe"})
            self.assertNotIn("private data", str(err.exception))
        self.assertEqual([x[0] for x in calls], ["GET"] * 6)

    def test_invalid_results_rejected(self):
        calls, replies = self.start_server()
        for text, level in [(" ", 0), ("x" * 32001, 0), ("a\0b", 0), ("x", 1),
                            ("x", False), ("x", None), ([], 0)]:
            replies["roll"] = (200, {"text": text, "report": {"real_level": level}})
            with self.assertRaises(CliError):
                sources.preview({"source": "wardrobe"})


if __name__ == "__main__":
    unittest.main()
