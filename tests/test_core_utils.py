"""Core infrastructure tests: SQLite helper, config locking, file locks, WS framing."""
from __future__ import annotations

from contextlib import closing
from pathlib import Path
import socket
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
import sys
if str(ROOT / "py") not in sys.path:
    sys.path.insert(0, str(ROOT / "py"))

from agentbridge import config, filelock, sqlite_util  # noqa: E402
from agentbridge.ws import WSClient  # noqa: E402


class CoreUtilTests(unittest.TestCase):
    def test_sqlite_wal_readonly_tx_and_schema_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sample.sqlite3"
            calls = []

            def schema(conn):
                calls.append(1)
                conn.execute("CREATE TABLE IF NOT EXISTS items (value INTEGER)")

            with closing(sqlite_util.connect(path, timeout=5.0)) as db:
                self.assertEqual(str(db.execute("PRAGMA journal_mode").fetchone()[0]).lower(), "wal")
                self.assertTrue(sqlite_util.ensure_schema(db, path, "test.items", schema))
                self.assertFalse(sqlite_util.ensure_schema(db, path, "test.items", schema))
                with sqlite_util.immediate_tx(db):
                    db.execute("INSERT INTO items VALUES (1)")
                with self.assertRaises(RuntimeError):
                    with sqlite_util.immediate_tx(db):
                        db.execute("INSERT INTO items VALUES (2)")
                        raise RuntimeError("rollback")
                self.assertEqual(db.execute("SELECT COUNT(*) FROM items").fetchone()[0], 1)
            with closing(sqlite_util.connect(path, readonly=True, timeout=5.0)) as db:
                self.assertEqual(db.execute("PRAGMA query_only").fetchone()[0], 1)
                self.assertEqual(db.execute("SELECT COUNT(*) FROM items").fetchone()[0], 1)
                with self.assertRaises(sqlite3.OperationalError):
                    db.execute("INSERT INTO items VALUES (3)")
            sqlite_util.forget_schema(path, "test.items")
            with closing(sqlite_util.connect(path, timeout=5.0)) as db:
                self.assertTrue(sqlite_util.ensure_schema(db, path, "test.items", schema))
            self.assertEqual(len(calls), 2)

    def test_config_copy_and_locked_update(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            with patch.object(config, "CONFIG_PATH", path), \
                    patch.object(config, "_active_path", None), \
                    patch.object(config, "_cache", None):
                first = config.load()
                first["web_port"] = 9999
                second = config.load()
                self.assertEqual(second["web_port"], config.DEFAULTS["web_port"])
                config.update(lambda cfg: cfg.update({"web_port": 8201, "client_id": "updated"}))
                current = config.load()
                self.assertEqual((current["web_port"], current["client_id"]), (8201, "updated"))
                self.assertIn('"client_id": "updated"', path.read_text(encoding="utf-8"))

    def test_file_lock_is_reentrant_and_serializes(self):
        with tempfile.TemporaryDirectory() as tmp:
            lock_path = Path(tmp) / ".lock"
            lock = filelock.FileLock(lock_path, timeout=2.0)
            with lock:
                with lock:
                    self.assertEqual(lock._depth, 2)
                self.assertEqual(lock._depth, 1)
            self.assertEqual(lock._depth, 0)
            self.assertIsNone(lock._fh)

    def test_ws_half_frame_timeout_preserves_stream(self):
        client = WSClient("ws://127.0.0.1:1", timeout=1.0)
        frame = b"\x81\x05hello"

        class FakeSock:
            def __init__(self):
                self.chunks = []

            def settimeout(self, _value):
                pass

            def recv(self, _n):
                if self.chunks:
                    return self.chunks.pop(0)
                raise socket.timeout("recv timeout")

        sock = FakeSock()
        client.sock = sock
        sock.chunks.append(frame[:2])
        self.assertIsNone(client.recv(0.05))
        self.assertEqual(bytes(client._buf), frame[:2])
        sock.chunks.append(frame[2:])
        self.assertEqual(client.recv(0.05), "hello")

    def test_media_meta_shared_bounded_helpers(self):
        import struct
        import zlib
        from agentbridge import media_meta
        payload = b"A" * 2048
        packed = zlib.compress(payload)
        self.assertEqual(media_meta.bounded_decompress(packed, 1024), b"")
        self.assertEqual(media_meta.bounded_decompress(packed, 2048), payload)
        self.assertEqual(media_meta.bounded_decompress(b"not-zlib", 1024), b"")
        comment = b"ASCII\0\0\0Steps: 12, Seed: 7, Model: paper"
        prefix = b"II" + struct.pack("<HI", 42, 8)
        main = struct.pack("<HHHIII", 1, 0x8769, 4, 1, 26, 0)
        sub = struct.pack("<HHHIII", 1, 0x9286, 7, len(comment), 44, 0)
        self.assertEqual(media_meta.tiff_user_comment(prefix + main + sub + comment),
                         "Steps: 12, Seed: 7, Model: paper")
        png = (b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR" +
               struct.pack(">IIBBBBB", 320, 200, 8, 2, 0, 0, 0) + b"\0\0\0\0")
        self.assertEqual(media_meta.sniff_image(png), "png")
        self.assertEqual(media_meta.image_size(png), [320, 200])


if __name__ == "__main__":
    unittest.main()
