"""Static release gates for CSP, bounded decompression, SQLite timeouts and DOM sinks."""
from __future__ import annotations

from pathlib import Path
from posixpath import normpath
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
                self.assertIn("noreferrer", line, f"{name}: {line.strip()}")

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

    def test_every_html_page_has_csp(self):
        files = _files()
        pages = [name for name in files
                 if name.startswith(("plugins/", "web/")) and name.endswith("/index.html")]
        self.assertGreaterEqual(len(pages), 10)
        for name in pages:
            text = files[name].decode("utf-8")
            self.assertIn("Content-Security-Policy", text, name)
            if name.startswith("plugins/"):
                self.assertIsNone(
                    re.search(r"<script(?![^>]*\bsrc=)[^>]*>([\s\S]*?)</script>", text, re.I), name)

    def test_html_script_sources_exist_and_are_registered(self):
        files = _files()
        checked = 0
        for name, data in files.items():
            if not name.endswith(".html") or name.startswith("tests/"):
                continue
            text = data.decode("utf-8")
            base = name.rsplit("/", 1)[0]
            for src in re.findall(r"<script\b[^>]*\bsrc=[\"']([^\"']+)[\"']", text, re.I):
                if src.startswith(("https://", "http://", "//")):
                    continue
                if src.startswith("/static/"):
                    target = "web/" + src.lstrip("/")
                elif src.startswith("/plugin/"):
                    plugin, _, rest = src[len("/plugin/"):].partition("/")
                    target = f"plugins/{plugin}/static/{rest}"
                else:
                    target = f"{base}/{src}"
                target = normpath(target)
                self.assertIn(target, files, f"{name} -> {src}")
                checked += 1
        self.assertGreater(checked, 20)

    def test_no_direct_parent_document_or_state_access(self):
        pattern = re.compile(
            r"(?:\bwindow\.)?\bparent(?:\.(?:document|state)\b|\s*\[\s*['\"](?:document|state)['\"]\s*\])")
        for name, data in _files().items():
            if name.startswith("tests/") or not name.endswith((".js", ".html")):
                continue
            text = data.decode("utf-8-sig")
            if name.endswith(".js"):
                self.assertIsNone(pattern.search(text), name)
            elif name.endswith(".html"):
                for script in re.findall(r"<script\b[^>]*>([\s\S]*?)</script>", text, re.I):
                    self.assertIsNone(pattern.search(script), name)

    def test_classic_scripts_have_no_cross_file_top_level_conflicts(self):
        """同页普通 <script> 共享全局词法作用域：跨文件重复 let/const/class 会让后加载脚本整体不执行。"""
        files = _files()
        decl_re = re.compile(r"^(?:(async)\s+)?(function|var|let|const|class)\s+([A-Za-z_$][\w$]*)")
        lexical = {"let", "const", "class"}

        def declarations(text):
            out = {}
            for line in text.splitlines():
                match = decl_re.match(line)
                if match:
                    kind = "function" if match.group(1) or match.group(2) == "function" else match.group(2)
                    out[match.group(3)] = kind
            return out

        for page, data in sorted(files.items()):
            if not page.endswith(".html") or page.startswith("tests/"):
                continue
            text = data.decode("utf-8")
            base = page.rsplit("/", 1)[0]
            seen = {}
            for match in re.finditer(r"<script\b([^>]*)>", text, re.I):
                attrs = match.group(1)
                src_match = re.search(r"\bsrc=[\"']([^\"']+)[\"']", attrs, re.I)
                if not src_match or re.search(r"\btype=[\"']module[\"']", attrs, re.I):
                    continue
                src = src_match.group(1)
                if src.startswith(("https://", "http://", "//")):
                    continue
                if src.startswith("/static/"):
                    target = "web/" + src.lstrip("/")
                elif src.startswith("/plugin/"):
                    plugin, _, rest = src[len("/plugin/"):].partition("/")
                    target = f"plugins/{plugin}/static/{rest}"
                else:
                    target = f"{base}/{src}"
                target = normpath(target)
                if target not in files:
                    continue
                for name, kind in declarations(files[target].decode("utf-8-sig")).items():
                    if name in seen:
                        prev_kind, prev_target = seen[name]
                        if prev_target != target and (kind in lexical or prev_kind in lexical):
                            self.fail(f"{page}: {prev_target} ({prev_kind}) 与 {target} ({kind}) 重复声明 {name}")
                    else:
                        seen[name] = (kind, target)

    def test_classic_scripts_have_no_top_level_return(self):
        for name, data in _files().items():
            if not name.endswith(".js") or name.startswith("tests/"):
                continue
            for line_no, line in enumerate(data.decode("utf-8-sig").splitlines(), 1):
                self.assertIsNone(re.match(r"^return\b", line), f"{name}:{line_no}")


if __name__ == "__main__":
    unittest.main()
