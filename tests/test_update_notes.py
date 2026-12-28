"""更新说明、下载指引与纯文本限制（K-13）。"""
from __future__ import annotations

import json
import sys
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "py")]

from agentbridge.services import update  # noqa: E402


def reset_update():
    with update._lock:
        thread = update._thread
    if thread is not None and thread.is_alive():
        thread.join(3)
    with update._lock:
        update._thread = None
        update._state.update({
            "status": "idle", "latest_version": None,
            "release_url": update.LATEST_RELEASE_URL, "checked_at": None,
            "release_name": "", "release_notes": "", "published_at": "",
            "assets": [], "download_url": update.LATEST_RELEASE_URL,
        })


class _Resp:
    status = 200

    def __init__(self, payload):
        self.payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self, n=0):
        return self.payload if not n else self.payload[:n]


class UpdateNotesTests(unittest.TestCase):
    def setUp(self):
        reset_update()
        self.addCleanup(reset_update)

    def test_release_details_parsed_sanitized_and_limited(self):
        body = "## 修复\n\x00\x07" + ("很长的更新说明" * 500)
        payload = {
            "tag_name": "v99.0.0",
            "name": "v99.0.0 测试版",
            "html_url": update.PROJECT_URL + "/releases/tag/v99.0.0",
            "published_at": "2026-12-28T00:00:00Z",
            "body": body,
            "assets": [
                {"name": "portable.zip", "size": 123, "browser_download_url": update.PROJECT_URL + "/releases/download/v99.0.0/portable.zip"},
                {"name": "evil.zip", "size": 1, "browser_download_url": "https://evil.invalid/x.zip"},
                {"name": "checksums.txt", "size": 10, "browser_download_url": "https://evil.invalid/c.txt"},
            ],
        }
        raw = json.dumps(payload).encode("utf-8")
        with patch.object(update.urllib.request, "urlopen", return_value=_Resp(raw)):
            data = update.check_now(timeout=2.0)
        self.assertEqual(data["status"], "ok")
        self.assertEqual(data["latest_version"], "99.0.0")
        self.assertEqual(data["release_name"], "v99.0.0 测试版")
        self.assertLessEqual(len(data["release_notes"]), update.MAX_NOTES_CHARS)
        self.assertNotIn("\x00", data["release_notes"])
        self.assertEqual(len(data["assets"]), 1)
        self.assertEqual(data["download_url"], update.PROJECT_URL + "/releases/download/v99.0.0/portable.zip")
        self.assertGreaterEqual(len(data["manual_steps"]), 3)
        self.assertTrue(data["mirror_hint"])

    def test_unreachable_keeps_plain_error_and_empty_notes(self):
        with patch.object(update.urllib.request, "urlopen", side_effect=OSError("offline")):
            data = update.check_now(timeout=2.0)
        self.assertEqual(data["status"], "unreachable")
        self.assertEqual(data["message"], update.UNREACHABLE_TEXT)
        self.assertEqual(data["release_notes"], "")
        self.assertEqual(data["assets"], [])
        self.assertEqual(data["download_url"], update.LATEST_RELEASE_URL)

    def test_release_notes_plain_text_cleanup(self):
        text = update._plain_text("  a\r\n\r\n\r\n\r\nb\x01c  ", 100)
        self.assertEqual(text, "a\n\nbc")


if __name__ == "__main__":
    unittest.main()
