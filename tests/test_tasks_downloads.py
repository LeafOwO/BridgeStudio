"""统一任务中心与模型下载队列（K-06 / K-05）。"""
from __future__ import annotations

import hashlib
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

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

from agentbridge import config, downloads, tasks  # noqa: E402
from agentbridge.output import CliError  # noqa: E402


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def do_GET(self):
        srv = self.server
        srv.requests.append({"path": self.path, "range": self.headers.get("Range")})
        if self.path.startswith("/missing") and not getattr(srv, "missing_ok", False):
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if self.path.startswith("/slowheaders") and getattr(srv, "header_delay", 0):
            time.sleep(srv.header_delay)
        data = srv.payload
        rng = self.headers.get("Range")
        start = 0
        if rng and rng.startswith("bytes="):
            try:
                start = int(rng[6:].split("-", 1)[0])
            except ValueError:
                start = 0
        if start >= len(data) and data:
            self.send_response(416)
            self.send_header("Content-Range", f"bytes */{len(data)}")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        body = data[start:]
        self.send_response(206 if start else 200)
        if start:
            self.send_header("Content-Range", f"bytes {start}-{len(data) - 1}/{len(data)}")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        step = 16 * 1024
        try:
            for i in range(0, len(body), step):
                self.wfile.write(body[i:i + step])
                self.wfile.flush()
                if srv.delay:
                    time.sleep(srv.delay)
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass


class DownloadTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        cls.server.daemon_threads = True
        cls.server.requests = []
        cls.server.payload = bytes((i * 37) % 256 for i in range(160 * 1024))
        cls.server.delay = 0
        cls.server.header_delay = 0
        cls.server.missing_ok = False
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.port = cls.server.server_address[1]

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        downloads.reset_for_tests()
        config.reset_cache()
        (HOME / "config.json").write_text("{}", encoding="utf-8")
        self.allowed = HOME / "models"
        self.allowed.mkdir(exist_ok=True)
        config.update(lambda c: c.__setitem__("download_dirs", [str(self.allowed)]))
        self.server.requests = []
        self.server.delay = 0
        self.server.header_delay = 0
        self.server.missing_ok = False
        self.server.payload = bytes((i * 37) % 256 for i in range(160 * 1024))

    def _url(self):
        return f"http://127.0.0.1:{self.port}/file"

    def test_download_with_sha256_and_atomic_rename(self):
        payload = self.server.payload
        sha = hashlib.sha256(payload).hexdigest()
        job = downloads.enqueue(self._url(), self.allowed, "model.bin", expected_sha256=sha)
        done = downloads.wait(job["id"], 15)
        self.assertEqual(done["status"], "done", done)
        self.assertEqual((self.allowed / "model.bin").read_bytes(), payload)
        self.assertFalse((self.allowed / "model.bin.part").exists())
        self.assertEqual(done["checksum"], "ok")
        saved = json.loads((config.state_dir("downloads") / "jobs.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["jobs"][-1]["id"], job["id"])
        self.assertNotIn("headers", saved["jobs"][-1])

    def test_sha_mismatch_rejected_without_final_file(self):
        job = downloads.enqueue(self._url(), self.allowed, "bad.bin", expected_sha256="0" * 64)
        done = downloads.wait(job["id"], 15)
        self.assertEqual(done["status"], "failed")
        self.assertEqual(done["error_code"], "sha_mismatch")
        self.assertFalse((self.allowed / "bad.bin").exists())
        self.assertFalse((self.allowed / "bad.bin.part").exists())

    def test_resume_range_and_pause_cancel(self):
        payload = self.server.payload
        sha = hashlib.sha256(payload).hexdigest()
        half = len(payload) // 2
        part = self.allowed / "resume.bin.part"
        part.write_bytes(payload[:half])
        job = downloads.enqueue(self._url(), self.allowed, "resume.bin", expected_sha256=sha)
        done = downloads.wait(job["id"], 15)
        self.assertEqual(done["status"], "done", done)
        self.assertTrue(any(r["range"] for r in self.server.requests))
        self.assertEqual((self.allowed / "resume.bin").read_bytes(), payload)

        # 暂停 → 继续 → 完成
        self.server.delay = 0.01
        slow = downloads.enqueue(self._url(), self.allowed, "slow.bin")
        time.sleep(0.08)
        paused = downloads.pause(slow["id"])
        self.assertIn(paused["status"], ("paused", "done"))
        time.sleep(0.1)
        self.assertNotEqual(downloads.get_download(slow["id"])["status"], "running")
        resumed = downloads.resume(slow["id"])
        self.assertIn(resumed["status"], ("queued", "running", "done"))
        done = downloads.wait(slow["id"], 15)
        self.assertEqual(done["status"], "done", done)

        # 取消清理 .part
        slow2 = downloads.enqueue(self._url(), self.allowed, "cancel.bin")
        time.sleep(0.08)
        downloads.cancel(slow2["id"])
        cancelled = downloads.wait(slow2["id"], 10)
        self.assertEqual(cancelled["status"], "cancelled")
        self.assertFalse((self.allowed / "cancel.bin.part").exists())
        self.assertFalse((self.allowed / "cancel.bin").exists())

    def test_validation_rejects_bad_targets_and_names(self):
        with self.assertRaises(CliError) as ctx:
            downloads.enqueue(self._url(), HOME / "outside", "x.bin")
        self.assertEqual(ctx.exception.code, "forbidden")
        for name in ("../evil.bin", "sub/x.bin", ".hidden", "CON", "bad\x01name.bin", "x" * 200):
            with self.subTest(name=name), self.assertRaises(CliError):
                downloads.enqueue(self._url(), self.allowed, name)
        with self.assertRaises(CliError):
            downloads.enqueue(("http://" + "user" + ":" + "pw" + "@127.0.0.1:1/x"), self.allowed, "a.bin")
        with self.assertRaises(CliError):
            downloads.enqueue(self._url(), self.allowed, "a.bin", expected_sha256="xyz")
        with self.assertRaises(CliError):
            downloads.enqueue(self._url(), self.allowed, "a.bin", headers={"X-Bad": "1"})
        (self.allowed / "exist.bin").write_bytes(b"old")
        with self.assertRaises(CliError) as ctx:
            downloads.enqueue(self._url(), self.allowed, "exist.bin")
        self.assertEqual(ctx.exception.code, "file_exists")

    def test_http_error_and_retry(self):
        job = downloads.enqueue(f"http://127.0.0.1:{self.port}/missing", self.allowed, "err.bin")
        done = downloads.wait(job["id"], 10)
        self.assertEqual(done["status"], "failed")
        self.assertEqual(done["error_code"], "http_404")
        self.assertIn("404", done["error"])
        self.assertFalse((self.allowed / "err.bin").exists())
        self.server.missing_ok = True
        retried = downloads.retry(job["id"])
        self.assertIn(retried["status"], ("queued", "running", "done"))
        done = downloads.wait(job["id"], 10)
        self.assertEqual(done["status"], "done", done)
        self.assertEqual((self.allowed / "err.bin").read_bytes(), self.server.payload)

    def test_pause_during_delayed_headers_then_resume(self):
        self.server.header_delay = 0.4
        slow = downloads.enqueue(f"http://127.0.0.1:{self.port}/slowheaders",
                                 self.allowed, "race.bin")
        time.sleep(0.12)
        paused = downloads.pause(slow["id"])
        self.assertEqual(paused["status"], "paused")
        # 等响应头到达后再确认状态没有被 _run 覆盖成 running
        time.sleep(0.45)
        self.assertEqual(downloads.get_download(slow["id"])["status"], "paused")
        resumed = downloads.resume(slow["id"])
        self.assertIn(resumed["status"], ("running", "queued", "done"))
        done = downloads.wait(slow["id"], 15)
        self.assertEqual(done["status"], "done", done)
        self.assertEqual((self.allowed / "race.bin").read_bytes(), self.server.payload)

    def test_url_credentials_redacted_at_rest_and_retry_refused(self):
        url = (f"http://127.0.0.1:{self.port}/missing?"
               "token=SUPERSECRET123&x-amz-signature=SIGSECRET456&x=1")
        job = downloads.enqueue(url, self.allowed, "secret.bin")
        self.assertNotIn("SUPERSECRET123", job["url"])
        self.assertNotIn("SIGSECRET456", job["url"])
        self.assertTrue(job["url_redacted"])
        done = downloads.wait(job["id"], 10)
        self.assertEqual(done["status"], "failed")
        self.assertEqual(done["error_code"], "http_404")
        raw = (config.state_dir("downloads") / "jobs.json").read_text(encoding="utf-8")
        self.assertNotIn("SUPERSECRET123", raw)
        self.assertNotIn("SIGSECRET456", raw)
        # 模拟服务重启：从磁盘加载脱敏任务后不能拿脱敏地址重试
        downloads.reset_for_tests()
        rows = downloads.list_downloads()
        row = next(r for r in rows if r["id"] == job["id"])
        self.assertTrue(row["url_redacted"])
        self.assertNotIn("SUPERSECRET123", row["url"])
        with self.assertRaises(CliError) as ex:
            downloads.retry(job["id"])
        self.assertIn("已脱敏", ex.exception.message)
        self.assertIn("重新添加下载", ex.exception.message)


class TaskTests(unittest.TestCase):
    def setUp(self):
        tasks.clear_done()
        tasks.cancel_all()

    def test_task_progress_and_completion(self):
        def fn(handle):
            handle.update(detail="开始", progress=10)
            time.sleep(0.05)
            handle.update(detail="一半", progress=50)
            return {"answer": 42}

        row = tasks.start("测试任务", fn, subtitle="子标题")
        done = tasks.wait(row["id"], 5)
        self.assertEqual(done["status"], "done")
        self.assertEqual(done["result"], {"answer": 42})
        self.assertEqual(done["progress"], 50)
        self.assertTrue(any(t["id"] == row["id"] for t in tasks.list_tasks(include_done=True)))
        self.assertFalse(any(t["id"] == row["id"] for t in tasks.list_tasks(include_done=False)))

    def test_task_cancel_and_failure_and_plugin_cleanup(self):
        started = threading.Event()

        def looping(handle):
            handle.update(detail="循环")
            started.set()
            while True:
                handle.check_cancel()
                time.sleep(0.02)

        row = tasks.start("可取消任务", looping, plugin="demo")
        self.assertTrue(started.wait(2))
        tasks.cancel(row["id"])
        done = tasks.wait(row["id"], 5)
        self.assertEqual(done["status"], "cancelled")
        self.assertTrue(done["cancel_requested"])

        row2 = tasks.start("会失败", lambda h: (_ for _ in ()).throw(ValueError("boom")), plugin="demo2")
        done2 = tasks.wait(row2["id"], 5)
        self.assertEqual(done2["status"], "failed")
        self.assertEqual(done2["error_type"], "ValueError")
        self.assertIn("boom", done2["error"])

        def wait_forever(handle):
            started2.set() if False else None
            while True:
                handle.check_cancel()
                time.sleep(0.02)

        r3 = tasks.start("插件任务", wait_forever, plugin="demo3")
        r4 = tasks.start("另一插件", wait_forever, plugin="other")
        time.sleep(0.05)
        self.assertEqual(tasks.cancel_for_plugin("demo3"), 1)
        self.assertEqual(tasks.wait(r3["id"], 5)["status"], "cancelled")
        self.assertEqual(tasks.get(r4["id"])["status"], "running")
        tasks.cancel(r4["id"])
        tasks.wait(r4["id"], 5)
        removed = tasks.clear_done()["removed"]
        self.assertGreaterEqual(removed, 4)


if __name__ == "__main__":
    unittest.main()
