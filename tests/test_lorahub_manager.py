"""定向 LoRA Manager 契约测试；只使用临时回环 mock 与临时 HOME。"""
from __future__ import annotations

import hashlib
import http.server
import json
import os
import shutil
import sys
import tempfile
import threading
import unittest
import urllib.parse
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HOME = Path(tempfile.mkdtemp(prefix="ab-lorahub-home-"))
os.environ["AGENT_BRIDGE_HOME"] = str(HOME)
os.environ["TAG_LIBRARY_HOME"] = str(HOME)
os.environ["NO_PROXY"] = "*"
os.environ["HTTP_PROXY"] = "http://127.0.0.1:1"
os.environ["HTTPS_PROXY"] = "http://127.0.0.1:1"
sys.path.insert(0, str(ROOT / "plugins"))
sys.path.insert(0, str(ROOT / "py"))

from agentbridge.output import CliError  # noqa: E402
from lora_hub.manager import Manager  # noqa: E402


class MockState:
    def __init__(self, model: Path):
        self.model = model
        self.sha = hashlib.sha256(model.read_bytes()).hexdigest()
        self.mode = "ok"
        self.requests: list[tuple[str, str]] = []
        self.posts: list[tuple[str, dict]] = []
        self.lock = threading.Lock()

    def item(self):
        return {
            "file_name": self.model.stem,
            "folder": "styles",
            "file_path": str(self.model),
            "preview_url": "/api/lm/previews?" + urllib.parse.urlencode({"path": str(self.model)}),
            "notes": str(self.model),
            "file_size": self.model.stat().st_size,
            "sha256": self.sha,
            "model_name": "Demo Style",
            "base_model": "demo-base",
            "tags": ["demo", "style"],
            "favorite": False,
            "civitai": {"id": 22, "modelId": 11, "trainedWords": ["demo"]},
        }


class Handler(http.server.BaseHTTPRequestHandler):
    state: MockState

    def log_message(self, *_args):
        pass

    def _send(self, status, content_type, body, headers=None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, status, value, headers=None):
        self._send(status, "application/json; charset=utf-8",
                   json.dumps(value).encode("utf-8"), headers)

    def do_GET(self):  # noqa: N802
        parsed = urllib.parse.urlsplit(self.path)
        with self.state.lock:
            self.state.requests.append(("GET", self.path))
            mode = self.state.mode
        if parsed.path == '/api/lm/get-registry':
            node = dict(id=0 if mode == 'subgraph' else 7, type=0, graph_id='abc', graph_name='demo', title='Ink', mode=0,
                        capabilities={'supports_lora': True})
            nodes = {'abc:7': dict(node, mode=4 if mode == 'bypass' else 0), 'abc:8': dict(node, id=8, exclude_send=True),
                     'abc:9': dict(node, id=9, mode=2), 'abc:10': dict(node, id=10, capabilities={}),
                     'abc:11': dict(node, id=11, type=1, capabilities={'supports_lora': False})}
            tabs = {'second': {}} if mode == 'switched' else {'first': {}}
            data = dict(nodes=nodes, tabs=tabs, tab_count=2 if mode == 'multiple' else 1)
            self._json(200, {'success': True, 'data': data})
            return
        if parsed.path == "/loras":
            if mode == "ui_redirect":
                self._send(302, "text/plain", b"redirect", {"Location": "/login"})
            elif mode == "ui_auth":
                self._send(401, "text/plain", b"auth", {"WWW-Authenticate": "Bearer"})
            elif mode == "ui_frame":
                self._send(200, "text/html", b"<!doctype html><html></html>",
                           {"X-Frame-Options": "DENY"})
            else:
                self._send(200, "text/html",
                           b"<!doctype html><html><head><title>LoRA</title></head></html>")
            return
        if parsed.path == "/api/lm/loras/list":
            if mode == "list_404":
                self._send(404, "application/json", b"{}")
            elif mode == "malformed":
                self._json(200, {"items": {}, "page": 1, "page_size": 100,
                                 "total": 1, "total_pages": 1})
            elif mode == "oversize":
                # A bounded reader closes the connection as soon as it sees the length.
                try:
                    self._send(200, "application/json", b"{" + b"x" * (8 << 20))
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                    pass
            else:
                query = urllib.parse.parse_qs(parsed.query)
                page = int(query.get("page", ["1"])[0])
                size = int(query.get("page_size", ["100"])[0])
                self._json(200, {"items": [self.state.item()] if page == 1 else [],
                                 "page": page, "page_size": size, "total": 1,
                                 "total_pages": 1})
            return
        if parsed.path == "/api/lm/loras/scan":
            if mode == "scan_405":
                self._send(405, "application/json", b"{}")
            else:
                self._json(200, {"status": "success"})
            return
        self._send(404, "application/json", b"{}")

    def do_POST(self):  # noqa: N802
        parsed = urllib.parse.urlsplit(self.path)
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length)
        try:
            body = json.loads(raw.decode("utf-8"))
        except json.JSONDecodeError:
            body = None
        with self.state.lock:
            self.state.requests.append(("POST", self.path))
            mode = self.state.mode
            self.state.posts.append((parsed.path, body))
        if mode == "write_500":
            self._send(500, "application/json", b"{\"error\":\"unknown\"}")
        elif parsed.path == '/api/lm/update-lora-code':
            self._json(200, {'success': True, 'results': [dict(node_id=0 if mode == 'subgraph' else 7, graph_id='abc', success=mode != 'failed')]})
        elif parsed.path in ("/api/lm/loras/save-metadata", "/api/lm/loras/relink-civitai"):
            self._json(200, {"success": True})
        else:
            self._send(404, "application/json", b"{}")


class ManagerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="ab-lorahub-case-"))
        cls.model = cls.tmp / "models" / "styles" / "demo.safetensors"
        cls.model.parent.mkdir(parents=True)
        cls.model.write_bytes(b"synthetic safetensors bytes")
        cls.state = MockState(cls.model)
        Handler.state = cls.state
        cls.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=3)
        shutil.rmtree(cls.tmp, ignore_errors=True)
        shutil.rmtree(HOME, ignore_errors=True)

    def setUp(self):
        with self.state.lock:
            self.state.mode = "ok"
            self.state.requests.clear()
            self.state.posts.clear()

    def test_nodes_keep_inventory_recheck_targets_and_send_only_active_entries_once(self):
        manager = self.manager()
        _, listing = self.sync(manager)
        snapshot = listing['snapshot']
        check = lambda: None
        items = [dict(name='a/b.c.safetensors', strength=0.5, clipStrength=0.0, active=True),
                 dict(name='disabled.safetensors', active=False)]
        nodes = manager.nodes(check)['items']
        self.assertEqual([n['label'] for n in nodes], ['demo · Ink #7'])
        target = nodes[0]['target']
        self.assertTrue(manager.send(target, 'replace', lambda: items, check)['sent'])
        self.assertEqual(self.state.posts, [('/api/lm/update-lora-code', dict(mode='replace',
                         lora_code='<lora:a/b.c:0.5:0.0>', node_ids=[dict(node_id=7, graph_id='abc')]))])
        self.assertEqual(manager.status()['snapshot'], snapshot)
        with self.assertRaises(CliError):
            manager.send(target, 'append', lambda: items, check)
        target = manager.nodes(check)['items'][0]['target']
        self.state.mode = 'bypass'
        with self.assertRaises(CliError):
            manager.send(target, 'append', lambda: items, check)
        self.assertEqual(len(self.state.posts), 1)
        self.state.mode = 'ok'
        target = manager.nodes(check)['items'][0]['target']
        self.state.mode = 'switched'
        with self.assertRaises(CliError):
            manager.send(target, 'replace', lambda: items, check)
        target = manager.nodes(check)['items'][0]['target']
        self.state.mode = 'multiple'
        with self.assertRaises(CliError):
            manager.send(target, 'replace', lambda: items, check)
        with self.assertRaises(CliError):
            manager.nodes(check)
        self.assertEqual(len(self.state.posts), 1)
        self.state.mode = 'failed'
        target = manager.nodes(check)['items'][0]['target']
        with self.assertRaises(CliError):
            manager.send(target, 'append', lambda: items, check)
        self.assertEqual(len(self.state.posts), 2)
        self.state.mode = 'subgraph'
        target = manager.nodes(check)['items'][0]['target']
        items[0]['strength'] = 1e-5
        manager.send(target, 'append', lambda: items, check)
        self.assertEqual(self.state.posts[-1][1]['lora_code'], '<lora:a/b.c:0.00001:0.0>')

    def manager(self):
        return Manager(self.base, self.model.parents[1])

    def sync(self, manager=None):
        manager = manager or self.manager()
        result = manager.sync(lambda: None)
        self.assertTrue(result["ready"])
        self.assertEqual(result["total"], 1)
        return manager, result

    def test_disabled_and_invalid_base_are_safe(self):
        for base in ("", "https://127.0.0.1:8188", self.base + "/x",
                     self.base + "?q=x", "http://127.0.0.1:8196"):
            manager = Manager(base, self.model.parent)
            self.assertEqual(manager.status(), {"url": "", "ready": False,
                                                "embed": False, "total": 0, "snapshot": ""})
            self.assertEqual(manager.list(), {"items": [], "total": 0})

    def test_sync_projects_rows_and_embed_requires_verified_ui(self):
        manager, status = self.sync()
        self.assertEqual(status["url"], self.base + "/loras")
        self.assertTrue(status["embed"])
        data = manager.list(q="demo", limit=48)
        self.assertEqual(data["total"], 1)
        row = data["items"][0]
        self.assertEqual(row["id"], self.state.sha)
        self.assertEqual(row["rel"], "styles/demo.safetensors")
        self.assertEqual(row["tags"], ["demo", "style"])
        self.assertEqual(row["words"], ["demo"])
        self.assertNotIn("file_path", row)
        self.assertIsNotNone(manager.lookup(self.state.sha))
        self.assertIsNone(manager.lookup("0" * 64))
        self.assertEqual(self.state.requests, [
            ("GET", "/api/lm/loras/list?page=1&page_size=100"), ("GET", "/loras")])
        public = json.dumps([status, data, manager.lookup(self.state.sha)], ensure_ascii=False)
        for private in ("file_path", "preview_url", "notes", self.tmp.name):
            self.assertNotIn(private, public)

        for mode in ("ui_redirect", "ui_auth", "ui_frame"):
            self.state.mode = mode
            manager, status = self.sync()
            self.assertFalse(status["embed"], mode)

    def test_snapshot_identity_expiry_and_favorite_filter(self):
        from unittest.mock import patch
        manager, status = self.sync()
        page = manager.list(favorite=True)
        self.assertEqual((page['items'], page['total'], page['snapshot']), ([], 0, status['snapshot']))
        with patch('lora_hub.manager.time.monotonic', return_value=float('inf')):
            self.assertNotIn('snapshot', manager.list())
            self.assertIsNone(manager.lookup(self.state.sha))
            self.assertFalse(manager.status()['ready'])

    def test_retirement_consumes_snapshot_and_write_never_retries(self):
        manager, status = self.sync()
        retired = {"value": False}

        def check():
            if retired["value"]:
                raise CliError("stale", "retired")

        retired["value"] = True
        with self.assertRaises(CliError) as failure:
            manager.write("favorite", status["snapshot"], check, sha=self.state.sha, favorite=True)
        self.assertEqual(failure.exception.code, "stale")
        self.assertFalse(manager.status()["ready"])
        self.assertEqual(self.state.posts, [])

        manager, status = self.sync()
        self.state.mode = "write_500"
        before = len(self.state.requests)
        with self.assertRaises(CliError) as failure:
            manager.write("favorite", status["snapshot"], lambda: None,
                          sha=self.state.sha, favorite=True)
        self.assertEqual(failure.exception.code, "upstream")
        self.assertEqual(failure.exception.data, {"reason": "unknown"})
        self.assertEqual(len(self.state.requests), before + 2)
        self.assertEqual(self.state.requests[before:], [
            ("GET", "/api/lm/loras/list?page=1&page_size=100"),
            ("POST", "/api/lm/loras/save-metadata"),
        ])
        self.assertFalse(manager.status()["ready"])

    def test_favorite_relink_scan_payloads_and_refresh_requirement(self):
        manager, status = self.sync()
        result = manager.write("favorite", status["snapshot"], lambda: None,
                               sha=self.state.sha, favorite=True)
        self.assertEqual(result, {"action": "favorite", "success": True, "needs_sync": True})
        self.assertEqual(self.state.posts[-1][0], "/api/lm/loras/save-metadata")
        self.assertEqual(self.state.posts[-1][1],
                         {"file_path": str(self.model), "favorite": True})
        self.assertFalse(manager.status()["ready"])

        manager, status = self.sync()
        result = manager.write("relink", status["snapshot"], lambda: None,
                               sha=self.state.sha, model_id=11, version_id=22)
        self.assertEqual(result["action"], "relink")
        self.assertEqual(self.state.posts[-1][0], "/api/lm/loras/relink-civitai")
        self.assertEqual(self.state.posts[-1][1], {
            "file_path": str(self.model), "model_id": 11, "model_version_id": 22})

        manager, status = self.sync()
        result = manager.write("scan", status["snapshot"], lambda: None)
        self.assertEqual(result["action"], "scan")
        self.assertIn("/api/lm/loras/scan?full_rebuild=true",
                      [path for method, path in self.state.requests if method == "GET"])

    def test_path_or_hash_change_blocks_post(self):
        manager, status = self.sync()
        self.model.write_bytes(b"changed after sync")
        with self.assertRaises(CliError) as failure:
            manager.write("favorite", status["snapshot"], lambda: None,
                          sha=self.state.sha, favorite=True)
        self.assertEqual(failure.exception.code, "stale")
        self.assertEqual(self.state.posts, [])
        self.model.write_bytes(b"synthetic safetensors bytes")

    def test_known_unsupported_and_bad_shapes_are_rejected_without_write_retry(self):
        for mode in ("list_404", "malformed", "oversize"):
            self.state.mode = mode
            manager = self.manager()
            with self.assertRaises(CliError) as failure:
                manager.sync(lambda: None)
            self.assertEqual(failure.exception.code, "upstream", mode)
            self.assertFalse(manager.status()["ready"])

        self.state.mode = "ok"
        manager, status = self.sync()
        self.state.mode = "scan_405"
        with self.assertRaises(CliError) as failure:
            manager.write("scan", status["snapshot"], lambda: None)
        self.assertEqual(failure.exception.code, "upstream")
        self.assertEqual((failure.exception.data or {}).get("reason"), "unsupported")
        self.assertFalse(manager.status()["ready"])

    def test_relink_and_pagination_parameters_are_strict(self):
        manager, status = self.sync()
        for args in (
            ("bad", status["snapshot"], lambda: None),
            ("favorite", status["snapshot"], lambda: None),
        ):
            with self.assertRaises(CliError):
                manager.write(*args, sha=self.state.sha, favorite=True,
                              model_id=1, version_id=2)
        for q, offset, limit in (("x", -1, 1), ("x", 0, 101), ("x", 0, 0)):
            with self.assertRaises(CliError):
                manager.list(q, offset, limit)


if __name__ == "__main__":
    unittest.main(verbosity=2)
