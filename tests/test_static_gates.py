"""Static release gates for CSP, bounded decompression, SQLite timeouts and DOM sinks."""
from __future__ import annotations

from pathlib import Path
import re
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import source_release  # noqa: E402


def _files():
    return source_release.collect()


class StaticGateTests(unittest.TestCase):
    def test_every_plugin_page_has_csp_and_no_inline_script(self):
        files = _files()
        pages = [name for name in files if name.startswith("plugins/") and name.endswith("/static/index.html")]
        self.assertGreaterEqual(len(pages), 9)
        for name in pages:
            text = files[name].decode("utf-8")
            self.assertIn("Content-Security-Policy", text, name)
            self.assertIsNone(
                re.search(r"<script(?![^>]*\bsrc=)[^>]*>([\s\S]*?)</script>", text, re.I), name)

    def test_no_unbounded_zlib_decompress_or_zero_sqlite_timeout(self):
        for name, data in _files().items():
            if not name.endswith(".py") or name.startswith("tests/"):
                continue
            text = data.decode("utf-8-sig")
            self.assertNotIn("zlib.decompress(", text, name)
            self.assertIsNone(
                re.search(r"sqlite3\.connect\([^\n]*timeout\s*=\s*0\b", text), name)

    def test_window_open_always_uses_noopener(self):
        for name, data in _files().items():
            if not name.endswith(".js"):
                continue
            text = data.decode("utf-8-sig")
            for line in text.splitlines():
                if "window.open(" not in line:
                    continue
                self.assertIn("noopener", line, f"{name}: {line.strip()}")

    def test_innerhtml_assignments_are_registered(self):
        allowed = {
            "plugins/style/static/style-page.js",
            "plugins/toolflow/static/app.js",
            "web/static/jobs.js",
            "web/static/presets-lora.js",
            "web/static/settings.js",
            "web/static/setup.js",
            "web/static/shelf-library.js",
            "web/static/status.js",
            "web/static/workflow.js",
        }
        used = set()
        for name, data in _files().items():
            if not name.endswith((".js", ".html")) or name.startswith("tests/"):
                continue
            if re.search(r"\.innerHTML\s*=", data.decode("utf-8-sig")):
                used.add(name)
        self.assertEqual(used - allowed, set())


if __name__ == "__main__":
    unittest.main()
