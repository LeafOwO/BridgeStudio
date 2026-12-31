"""插件平台治理：声明式设置/权限门面/日志诊断/事件与服务/UI 贡献点/本地插件包。"""
from __future__ import annotations

import base64
import contextlib
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]


def _write_plugin(pid, manifest, code):
    folder = APP / "plugins" / pid
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    (folder / "plugin.py").write_text(code, encoding="utf-8")
    return folder


ALPHA_MANIFEST = {
    "id": "alpha", "name": "Alpha 测试", "version": "1.0.0", "api": 2,
    "min_framework_version": "0.21.8", "entry": "plugin.py", "description": "平台测试插件",
    "permissions": {"fs": ["read"], "http": ["https://example.com"], "storage": True, "system": True},
    "settings": [
        {"id": "enabled", "label": "启用", "type": "boolean", "default": True},
        {"id": "mode", "label": "模式", "type": "select",
         "options": [{"value": "a", "label": "A"}, {"value": "b", "label": "B"}], "default": "a"},
        {"id": "count", "label": "数量", "type": "number", "default": 2, "min": 1, "max": 9, "integer": True},
        {"id": "note", "label": "说明", "type": "string", "default": "",
         "showWhen": {"field": "enabled", "equals": True}},
    ],
    "ui": {
        "titlebar": [{"id": "alpha-btn", "label": "Alpha", "url": "/plugin/alpha/"}],
        "status": [{"id": "alpha-status", "label": "A", "url": "/plugin/alpha/status"}],
    },
}
ALPHA_CODE = '''
def setup(ctx):
    def ping(query=None, body=None):
        ctx.emit("alpha:changed", {"n": True})
        return {"settings": ctx.settings.get_all()}
    def echo(query, body):
        return {"echo": body}
    ctx.register_route("GET", "/api/alpha/ping", ping)
    ctx.register_route("POST", "/api/alpha/echo", echo)
    ctx.provide_service("alpha.svc", {"version": "1"})
    ctx.register_capability("alpha.ping", lambda p=None: {"pong": True}, title="Alpha Ping",
                            kind="inventory", admin_only=True, scope="local")
    ctx.register_ui_slot("titlebar", {"id": "alpha-runtime", "label": "Alpha 运行", "url": "/plugin/alpha/"})
    ctx.register_drop({"id": "alpha-drop", "label": "Alpha 导入", "accept": [".json", "text/plain"],
                       "url": "/api/alpha/echo"})
'''
GAMMA_MANIFEST = {
    "id": "gamma", "name": "Gamma", "version": "1.0.0", "api": 2,
    "min_framework_version": "0.21.8", "entry": "plugin.py",
    "permissions": {"storage": True},
}
GAMMA_CODE = '''
def setup(ctx):
    def on_changed(payload):
        ctx.store.update({"ping": payload.get("n") if isinstance(payload, dict) else payload})
    ctx.on("alpha:changed", on_changed)
    ctx.provide_service("gamma.svc", {"ok": True})
    ctx.register_route("GET", "/api/gamma/status", lambda q: {"seen": ctx.store.get("ping")})
    ctx.register_route("GET", "/api/gamma/consume", lambda q: {"svc": ctx.consume_service("alpha.svc")})
'''
BETA_MANIFEST = {
    "id": "beta", "name": "Beta", "version": "1.0.0", "api": 2,
    "min_framework_version": "0.21.8", "entry": "plugin.py",
}
BETA_CODE = '''
def setup(ctx):
    def write_attempt(query, body):
        return ctx.facade.fs_write(str(body["path"]), "hello")
    ctx.register_route("POST", "/api/beta/write", write_attempt)
'''


def setUpModule():
    global APP, HOME, config, permissions, plugin_logs, plugin_packages, plugin_settings, plugins, CliError, server

    # discover 先导入所有模块。只有进入本模块后才能向 unittest 的共享清理栈登记回调。
    stack = contextlib.ExitStack()
    unittest.addModuleCleanup(stack.close)
    work = Path(stack.enter_context(tempfile.TemporaryDirectory(dir=ROOT / "tests")))
    APP, HOME = work / "app", work / "home"
    HOME.mkdir()
    with patch.object(sys, "path", [str(ROOT / "tools"), *sys.path]):
        import source_release
        for name, data in source_release.collect().items():
            out = APP / name
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(data)
    _write_plugin("alpha", ALPHA_MANIFEST, ALPHA_CODE)
    _write_plugin("gamma", GAMMA_MANIFEST, GAMMA_CODE)
    _write_plugin("beta", BETA_MANIFEST, BETA_CODE)

    stack.enter_context(patch.dict(os.environ))
    for key in list(os.environ):
        if key.startswith(("AGENT_BRIDGE_", "INTAKE_", "EXTRACTOR_", "TAG_LIBRARY_", "PREVIZ_", "COMFY")):
            del os.environ[key]
    os.environ.update(AGENT_BRIDGE_HOME=str(HOME), AGENT_BRIDGE_ROOT=str(APP))
    stack.enter_context(patch.object(sys, "path", [str(APP / "py"), str(APP / "web"), *sys.path]))
    stack.enter_context(patch.dict(sys.modules))
    for name in list(sys.modules):
        if name in ("agentbridge", "server", "upgrade") or name.startswith(("agentbridge.", "agentbridge_plugin_", "_ab_candidate_")):
            del sys.modules[name]
    from agentbridge import config, permissions, plugin_logs, plugin_packages, plugin_settings, plugins
    from agentbridge.output import CliError
    import server


def _route(ctx, method, path):
    for m, p, fn in ctx._routes:
        if m == method and p == path:
            return fn
    raise AssertionError(f"route missing: {method} {path}")


def _api_data(result):
    status, _headers, payload = result
    data = json.loads(payload.decode("utf-8"))
    return status, data


def _zip_bytes(entries):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data in entries:
            zf.writestr(name, data)
    return buf.getvalue()


class PluginPlatformTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with contextlib.redirect_stderr(io.StringIO()):
            cls.loaded = plugins.discover(refresh=True)
        assert not plugins.errors(), plugins.errors()
        cls.by_id = {ctx.plugin_id: ctx for ctx in cls.loaded}
        if not {"alpha", "beta", "gamma"} <= cls.by_id.keys():
            raise AssertionError(f"平台测试插件未加载，插件根目录 {plugins.plugins_root()}，已加载 {sorted(cls.by_id)}")

    def test_catalog_permission_summary_and_untrusted_warning(self):
        items = {item["id"]: item for item in plugins.catalog()}
        alpha = items["alpha"]
        self.assertTrue(alpha["permissions"]["declared"])
        self.assertFalse(alpha["permissions"]["trusted"])
        self.assertEqual(alpha["permissions"]["permissions"]["fs"], ["read"])
        self.assertEqual(alpha["permissions"]["permissions"]["http"], ["https://example.com"])
        self.assertEqual(alpha["settings_count"], 4)
        self.assertEqual(alpha["ui_slots"], 3)
        self.assertEqual(alpha["drops"], 1)
        beta = items["beta"]
        self.assertFalse(beta["permissions"]["declared"])
        self.assertIn("未声明 permissions", beta["permission_warning"])
        self.assertEqual(items["gallery"]["permissions"]["trusted"], True)
        self.assertEqual(items["gallery"]["permission_warning"], "")
        self.assertFalse(permissions.is_trusted("viewer"))
        alpha["permissions"]["permissions"]["fs"].append("write")
        self.assertFalse(self.by_id["alpha"].facade.has("fs", "write"))

    def test_settings_schema_validation_and_persistence(self):
        bad_schemas = [
            [{"id": "a", "label": "A", "type": "wat"}],
            [{"id": "a", "label": "A", "type": "string", "unknown": 1}],
            [{"id": "a", "label": "A", "type": "select"}],
            [{"id": "a", "label": "A", "type": "select", "options": ["x"], "default": "y"}],
            [{"id": "a", "label": "A", "type": "string"}, {"id": "a", "label": "B", "type": "string"}],
            [{"id": "a", "label": "A", "type": "string", "showWhen": {"field": "missing", "equals": 1}}],
            [{"id": "a", "label": "A", "type": "number", "min": 5, "max": 1}],
        ]
        for schema in bad_schemas:
            with self.subTest(schema=schema), self.assertRaises(plugin_settings.SettingsSchemaError):
                plugin_settings.validate_schema(schema)
        schema = plugins.settings_schema("alpha")
        defaults = plugin_settings.get_all("alpha", schema)["values"]
        self.assertEqual(defaults, {"enabled": True, "mode": "a", "count": 2, "note": ""})
        with self.assertRaises(CliError):
            plugin_settings.set_values("alpha", schema, {"count": 99})
        with self.assertRaises(CliError):
            plugin_settings.set_values("alpha", schema, {"unknown": 1})
        with self.assertRaises(CliError):
            plugin_settings.set_values("alpha", schema, {"mode": "z"})
        seen = []
        plugin_settings.add_listener("alpha", seen.append)
        try:
            # 实例切换时，同一次修改的读取、写入和返回值都沿用首次定位的文件。
            with patch.object(plugin_settings, "_store_path", wraps=plugin_settings._store_path) as locate:
                res = plugin_settings.set_values("alpha", schema, {"mode": "b", "count": 5, "note": "你好"})
            locate.assert_called_once_with("alpha")
        finally:
            plugin_settings.remove_listeners("alpha")
        self.assertEqual(res["values"]["mode"], "b")
        self.assertEqual(seen[-1]["count"], 5)
        stored = HOME / ".state" / "plugin_settings" / "alpha.json"
        self.assertTrue(stored.is_file())
        raw = stored.read_text(encoding="utf-8")
        self.assertFalse(raw.startswith("\ufeff"))
        self.assertEqual(json.loads(raw)["values"]["mode"], "b")
        self.assertNotIn("values", config.load())  # 不写入 config.json
        plugin_settings.reset("alpha", schema, ["mode", "count", "note"])
        self.assertEqual(plugin_settings.effective_values("alpha", schema)["mode"], "a")

    def test_facade_uses_one_instance_per_root_check(self):
        facade = self.by_id["alpha"].facade
        cfg = dict(config.load(), comfy_dir=str(HOME / "comfy"), input_dir=str(HOME / "input"),
                   download_dirs=[str(HOME / "downloads")], shared_model_dirs=[str(HOME / "shared")])
        with patch.object(config, "load", side_effect=[cfg, cfg]) as load:
            read = facade.read_roots()
            write = facade.write_roots()
            self.assertEqual(load.call_count, 2)
        self.assertIn(HOME / "comfy" / "output", write)
        self.assertIn(HOME / "downloads", write)
        self.assertNotIn(HOME / "downloads", read)
        for directory in (HOME / "shared", HOME / "input", self.by_id["alpha"].root):
            self.assertIn(directory, read)
            self.assertNotIn(directory, write)

    def test_permissions_facade_denials_and_http_guard(self):
        alpha = self.by_id["alpha"]
        beta = self.by_id["beta"]
        with self.assertRaises(permissions.PluginPermissionDenied) as ctx:
            alpha.facade.fs_write(str(HOME / ".state" / "should-not-write.txt"), "x")
        self.assertEqual(ctx.exception.code, "permission_denied")
        logs = plugin_logs.tail(plugin="alpha", category="permission", limit=5)
        self.assertTrue(logs and "fs:write" in logs[0]["message"])
        with self.assertRaises(permissions.PluginPermissionDenied):
            beta.facade.fs_read_text(str(APP / "config.json"))
        with self.assertRaises(permissions.PluginPermissionDenied):
            alpha.facade.http_request("https://evil.invalid/x")
        with self.assertRaises(permissions.PluginPermissionDenied):
            alpha.facade.python_run(["python", "-c", "print(1)"])
        with self.assertRaises(permissions.PluginPermissionDenied):
            beta.facade.metrics()

        class Resp:
            status = 200
            headers = {"Content-Type": "application/json"}

            def geturl(self):
                return "https://example.com/api/v1"

            def read(self, n=0):
                return b'{"ok": true}'

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        class Opener:
            def open(self, req, timeout=None):
                return Resp()

        with patch.object(permissions.urllib.request, "build_opener", return_value=Opener()):
            data = alpha.facade.http_get_json("https://example.com/api/v1")
        self.assertEqual(data, {"ok": True})

    def test_events_services_ui_drops_and_reload(self):
        alpha = self.by_id["alpha"]
        gamma = self.by_id["gamma"]
        with plugins.request_context("admin", "127.0.0.1"):
            ping = _route(alpha, "GET", "/api/alpha/ping")
            self.assertEqual(plugins.call_route(ping, {}), {"settings": plugin_settings.get_all("alpha", plugins.settings_schema("alpha"))["values"]})
            status = _route(gamma, "GET", "/api/gamma/status")
            self.assertIs(plugins.call_route(status, {})["seen"], True)
            consume = _route(gamma, "GET", "/api/gamma/consume")
            self.assertEqual(plugins.call_route(consume, {})["svc"], {"version": "1"})
            slots = plugins.ui_slots()
            self.assertEqual([s["id"] for s in slots if s["plugin_id"] == "alpha"],
                             sorted(["alpha-btn", "alpha-status", "alpha-runtime"]))
            self.assertTrue(any(d["id"] == "alpha-drop" and d["plugin_id"] == "alpha" for d in plugins.ui_drops()))
            # 非本插件前缀/非法事件名被拒绝
            with self.assertRaises(ValueError):
                alpha.emit("beta:evil", {})
            with self.assertRaises(ValueError):
                alpha.on("not-an-event", lambda p: None)
            # 数据路由：请求上下文中的角色/来源沿用宿主校验
            with plugins.request_context("viewer", "127.0.0.1"):
                with self.assertRaises(CliError) as ctx:
                    plugins.call_capability("alpha.ping")
                self.assertEqual(ctx.exception.code, "forbidden")

            # 禁用 gamma 后：事件退订、路由与服务消失
            with contextlib.redirect_stderr(io.StringIO()):
                plugins.set_enabled("gamma", False)
            self.assertEqual(_route(alpha, "GET", "/api/alpha/ping") and plugins.call_route(ping, {}), {"settings": plugin_settings.get_all("alpha", alpha.settings_schema)["values"]})
            # gamma 不再接收事件
            gamma.store.update({"ping": "stale"})
            plugins.call_route(ping, {})
            self.assertEqual(gamma.store.get("ping"), "stale")
            self.assertFalse(any(r[1] == "/api/gamma/status" for r in plugins.all_routes()))
            self.assertFalse(any(s["plugin"] == "gamma" for s in alpha.list_services()))
            self.assertEqual([s for s in plugins.snapshot()["panels"] if s.get("plugin_id") == "gamma"], [])

            # 重新加载 alpha：旧上下文退役，新上下文生效且路由不重复
            old_alpha = alpha
            old_root = old_alpha.root
            res = plugins.reload_plugin("alpha")
            self.assertTrue(res["loaded"], res)
            new_alpha = next(c for c in plugins.discover() if c.plugin_id == "alpha")
            self.assertIsNot(new_alpha, old_alpha)
            routes = [r for r in plugins.all_routes() if r[1] == "/api/alpha/ping"]
            self.assertEqual(len(routes), 1)
            self.assertEqual([s["plugin_id"] for s in plugins.ui_slots()].count("alpha"), 3)
            with contextlib.redirect_stderr(io.StringIO()):
                plugins.set_enabled("gamma", True)
            with plugins.request_context("admin", "127.0.0.1"):
                ping = _route(new_alpha, "GET", "/api/alpha/ping")
                plugins.call_route(ping, {})
            gamma2 = next(c for c in plugins.discover() if c.plugin_id == "gamma")
            self.assertIs(gamma2.store.get("ping"), True)
            self.assertEqual(gamma2.consume_service("alpha.svc"), {"version": "1"})
            self.assertEqual(gamma2.consume_service("alpha.svc", provider_plugin="alpha"), {"version": "1"})
            self.assertTrue(old_root.is_dir())

    def test_logs_redaction_and_admin_only_routes(self):
        alpha = self.by_id["alpha"]
        alpha.log("调试 token=secret-1234567890 事件")
        items = plugin_logs.tail(plugin="alpha", limit=5)
        self.assertTrue(items)
        self.assertNotIn("secret-1234567890", items[0]["message"])
        with plugins.request_context("admin", "127.0.0.1"):
            status, data = _api_data(server.api_plugins_logs({}))
            self.assertEqual(status, 200)
            self.assertTrue(any(row["plugin"] == "alpha" for row in data["data"]["items"]))
            status, cleared = _api_data(server.api_plugins_logs_clear({}, {"plugin": "alpha"}))
            self.assertEqual(status, 200)
            self.assertGreaterEqual(cleared["data"]["cleared"], 1)
        with plugins.request_context("viewer", "127.0.0.1"):
            with self.assertRaises(CliError) as ctx:
                server.api_plugins_logs({})
            self.assertEqual(ctx.exception.code, "forbidden")

    def test_manifest_errors_are_diagnostic_and_repairable(self):
        bad = _write_plugin("badcfg", {
            "id": "badcfg", "name": "Bad", "version": "1.0.0", "api": 2,
            "min_framework_version": "0.21.8", "entry": "plugin.py",
            "settings": [{"id": "x", "label": "X", "type": "string", "mystery": True}],
        }, "def setup(ctx):\n    pass\n")
        try:
            with contextlib.redirect_stderr(io.StringIO()):
                plugins.discover(refresh=True)
            snap = plugins.snapshot()
            err = next(e for e in snap["errors"] if e["dir"] == "badcfg")
            self.assertEqual(err["category"], "manifest")
            self.assertIn("repair", err)
            row = next(x for x in snap["catalog"] if x["id"] == "badcfg")
            self.assertEqual(row["status"], "error")
            self.assertIn("settings", row["error"])
        finally:
            shutil.rmtree(bad, ignore_errors=True)
            with contextlib.redirect_stderr(io.StringIO()):
                plugins.discover(refresh=True)
        self.assertFalse(any(e["dir"] == "badcfg" for e in plugins.errors()))

    def test_plugin_package_malicious_rejections_and_rollback(self):
        manifest = {"id": "third", "name": "Third", "version": "1.0.0", "api": 2,
                    "min_framework_version": "0.21.8", "entry": "plugin.py",
                    "permissions": {"storage": True}}
        good = _zip_bytes([
            ("manifest.json", json.dumps(manifest)),
            ("plugin.py", "def setup(ctx):\n    ctx.register_route('GET', '/api/third/ping', lambda q: {'v': 1})\n"),
        ])
        with self.assertRaises(CliError):
            plugin_packages.install_local(good, confirm=False)
        with self.assertRaises(CliError):
            plugin_packages.install_local(b"not-a-zip", confirm=True)
        bad_cases = {
            "traversal": _zip_bytes([("manifest.json", json.dumps(manifest)), ("../evil.txt", b"x")]),
            "absolute": _zip_bytes([("manifest.json", json.dumps(manifest)), ("/evil.txt", b"x")]),
            "backslash": _zip_bytes([("manifest.json", json.dumps(manifest)), ("sub\\evil.txt", b"x")]),
            "missing_manifest": _zip_bytes([("plugin.py", "def setup(ctx): pass")]),
            "bad_schema": _zip_bytes([
                ("manifest.json", json.dumps(dict(manifest, settings=[{"id": "x", "label": "X", "type": "wat"}]))),
                ("plugin.py", "def setup(ctx): pass"),
            ]),
            "builtin_override": _zip_bytes([
                ("manifest.json", json.dumps(dict(manifest, id="gallery"))),
                ("plugin.py", "def setup(ctx): pass"),
            ]),
            "retired_viewer": _zip_bytes([
                ("manifest.json", json.dumps(dict(manifest, id="viewer"))),
                ("plugin.py", "def setup(ctx): pass"),
            ]),
            "builtin_hello": _zip_bytes([
                ("manifest.json", json.dumps(dict(manifest, id="hello"))),
                ("plugin.py", "def setup(ctx): pass"),
            ]),
            "dir_traversal": _zip_bytes([
                ("manifest.json", json.dumps(manifest)), ("plugin.py", "def setup(ctx): pass"),
                ("../evil/", b""),
            ]),
            "dir_reserved": _zip_bytes([
                ("manifest.json", json.dumps(manifest)), ("plugin.py", "def setup(ctx): pass"),
                ("CON/", b""),
            ]),
            "dir_badchar": _zip_bytes([
                ("manifest.json", json.dumps(manifest)), ("plugin.py", "def setup(ctx): pass"),
                ("a|b/", b""),
            ]),
            "dir_long": _zip_bytes([
                ("manifest.json", json.dumps(manifest)), ("plugin.py", "def setup(ctx): pass"),
                ("x" * 260 + "/", b""),
            ]),
            "dir_duplicate": _zip_bytes([
                ("manifest.json", json.dumps(manifest)), ("plugin.py", "def setup(ctx): pass"),
                ("dup/", b""), ("dup/", b""),
            ]),
        }
        duplicate_buf = io.BytesIO()
        with zipfile.ZipFile(duplicate_buf, "w") as zf:
            zf.writestr("manifest.json", json.dumps(manifest))
            zf.writestr("manifest.json", json.dumps(manifest))
        bad_cases["duplicate"] = duplicate_buf.getvalue()
        sym_buf = io.BytesIO()
        with zipfile.ZipFile(sym_buf, "w") as zf:
            zf.writestr("manifest.json", json.dumps(manifest))
            info = zipfile.ZipInfo("link.txt")
            info.external_attr = (0o120777 << 16)
            zf.writestr(info, "target")
        bad_cases["symlink"] = sym_buf.getvalue()
        for label, data in bad_cases.items():
            with self.subTest(label=label), self.assertRaises(CliError):
                plugin_packages.install_local(data, confirm=True)
        fake = zipfile.ZipInfo("enc.bin")
        fake.flag_bits |= 0x1
        with self.assertRaises(CliError):
            plugin_packages._validate_entry(fake, set())

        res = plugin_packages.install_local(good, confirm=True)
        self.assertEqual(res["id"], "third")
        self.assertTrue(res["installed"])
        with contextlib.redirect_stderr(io.StringIO()):
            plugins.discover(refresh=True)
        self.assertIn("third", {c.plugin_id for c in plugins.discover()})
        self.assertTrue(any(r[1] == "/api/third/ping" for r in plugins.all_routes()))

        manifest2 = dict(manifest, version="1.1.0")
        good2 = _zip_bytes([
            ("manifest.json", json.dumps(manifest2)),
            ("plugin.py", "def setup(ctx):\n    ctx.register_route('GET', '/api/third/ping', lambda q: {'v': 2})\n"),
        ])
        with self.assertRaises(CliError):
            plugin_packages.install_local(good2, confirm=True)  # 默认不覆盖已安装
        up = plugin_packages.install_local(good2, confirm=True, upgrade=True)
        self.assertTrue(up["upgraded"])
        with contextlib.redirect_stderr(io.StringIO()):
            plugins.discover(refresh=True)
        row = next(x for x in plugins.catalog() if x["id"] == "third")
        self.assertEqual(row["version"], "1.1.0")
        rb = plugin_packages.rollback_local("third", confirm=True)
        self.assertEqual(rb["version"], "1.0.0")
        with contextlib.redirect_stderr(io.StringIO()):
            plugins.discover(refresh=True)
        row = next(x for x in plugins.catalog() if x["id"] == "third")
        self.assertEqual(row["version"], "1.0.0")
        self.assertTrue((HOME / ".state" / "plugin_registry.json").is_file())

    def test_registry_shared_across_instances(self):
        manifest = {"id": "scoped", "name": "Scoped", "version": "1.0.0", "api": 2,
                    "min_framework_version": "0.21.8", "entry": "plugin.py",
                    "permissions": {"storage": True}}
        v1 = _zip_bytes([
            ("manifest.json", json.dumps(manifest)),
            ("plugin.py", "def setup(ctx):\n    ctx.store.update({'version': '1'})\n"),
        ])
        res = plugin_packages.install_local(v1, confirm=True)
        self.assertEqual(res["id"], "scoped")

        def mutate(cfg):
            insts = cfg.get("instances") if isinstance(cfg.get("instances"), list) else []
            if not any(isinstance(i, dict) and i.get("id") == "second" for i in insts):
                insts.append({"id": "second", "name": "二号实例", "comfy_url": "http://127.0.0.1:8190"})
            cfg["instances"] = insts
            cfg["active_instance"] = "second"
        config.update(mutate)
        try:
            self.assertIn("instances", str(config.state_root()))
            snap = plugin_packages.registry_snapshot()["packages"]
            self.assertIn("scoped", snap)
            self.assertEqual(snap["scoped"]["version"], "1.0.0")
            v2 = _zip_bytes([
                ("manifest.json", json.dumps(dict(manifest, version="1.1.0"))),
                ("plugin.py", "def setup(ctx):\n    ctx.store.update({'version': '2'})\n"),
            ])
            up = plugin_packages.install_local(v2, confirm=True, upgrade=True)
            self.assertTrue(up["upgraded"])
            self.assertEqual(plugin_packages.registry_snapshot()["packages"]["scoped"]["version"], "1.1.0")
            rb = plugin_packages.rollback_local("scoped", confirm=True)
            self.assertEqual(rb["version"], "1.0.0")
            self.assertEqual(plugin_packages.registry_snapshot()["packages"]["scoped"]["previous"], [])
        finally:
            config.update(lambda c: c.__setitem__("active_instance", "default"))

    def test_reload_failure_keeps_old_context(self):
        old = next(c for c in plugins.discover() if c.plugin_id == "alpha")
        with patch.object(plugins, "_activate_context",
                          return_value=(None, {"dir": "alpha", "error": "RuntimeError: broken",
                                               "trace": "", "category": "activate"})):
            res = plugins.reload_plugin("alpha")
        self.assertTrue(res["loaded"])
        self.assertTrue(res["fallback"])
        self.assertIs(next(c for c in plugins.discover() if c.plugin_id == "alpha"), old)
        self.assertTrue(any(e.get("dir") == "alpha" and e.get("kind") == "reload_fallback"
                            for e in plugins.errors()))
        # 成功重载后清除回退错误
        with contextlib.redirect_stderr(io.StringIO()):
            ok = plugins.reload_plugin("alpha")
        self.assertTrue(ok["loaded"])
        self.assertFalse(ok.get("fallback", False))
        self.assertFalse(any(e.get("dir") == "alpha" for e in plugins.errors()))

    def test_upgrade_keeps_lazy_imports_with_their_version(self):
        code = '''
from . import sub
def setup(ctx):
    def read():
        from .sub.late import value
        return value
    ctx.register_route('GET', '/api/lazy/read', read)
'''
        def install(version, source):
            manifest = dict(id='lazy', api=2, version=f'{version}.0.0')
            data = _zip_bytes([('manifest.json', json.dumps(manifest)), ('plugin.py', source),
                               ('sub/__init__.py', ''), ('sub/late.py', f'value = {version}')])
            plugin_packages.install_local(data, confirm=True, upgrade=True, activate=True)

        def read():
            handler = next(h for _, path, h in plugins.all_routes() if path == '/api/lazy/read')
            return plugins.call_route(handler, {})

        install(1, code)
        seen = []

        def reject(data):
            seen.append(read())
            raise OSError('full')

        with patch.object(plugin_packages, '_registry_save', reject):
            with self.assertRaises(CliError):
                install(2, code)
        self.assertEqual(seen, [1])
        self.assertEqual(read(), 1)
        install(3, code)
        self.assertEqual(read(), 3)

    def test_upgrade_failure_rollback_keeps_earlier_history(self):
        manifest = {"id": "multi", "name": "Multi", "version": "1.0.0", "api": 2,
                    "min_framework_version": "0.21.8", "entry": "plugin.py",
                    "permissions": {"storage": True}}

        def pack(version, code):
            return _zip_bytes([
                ("manifest.json", json.dumps(dict(manifest, version=version))),
                ("plugin.py", code),
            ])
        good_code = "def setup(ctx):\n    pass\n"
        for minor in range(4):
            plugin_packages.install_local(pack(f"1.{minor}.0", good_code), confirm=True, upgrade=True)
        record = plugin_packages.registry_snapshot()["packages"]["multi"]
        self.assertEqual(len(record["previous"]), 3)
        previous = plugins.reload_plugin("multi")
        self.assertTrue(previous["loaded"])
        live = plugins.discover()
        bad = pack("1.4.0", "def setup(ctx):\n    raise RuntimeError('boom')\n")
        body = {"archive_base64": base64.b64encode(bad).decode(), "confirm": True, "upgrade": True}
        with plugins.request_context("admin", "127.0.0.1"):
            with self.assertRaises(CliError) as ex:
                server.api_plugins_install_local({}, body)
            self.assertEqual(ex.exception.code, "plugin_error")
            nested = "def setup(ctx):\n    from agentbridge import plugins\n    plugins.set_enabled(ctx.plugin_id, False)"
            body["archive_base64"] = base64.b64encode(pack("1.4.0", nested)).decode()
            with self.assertRaisesRegex(CliError, "不能修改插件状态"):
                server.api_plugins_install_local({}, body)
            self.assertNotIn("multi", plugins._disabled_ids())
            with patch.object(plugin_packages, "_registry_save", side_effect=OSError("full")):
                with self.assertRaises(CliError):
                    server.api_plugins_rollback({}, {"id": "multi", "confirm": True})
            self.assertIs(plugins.discover(), live)
            self.assertEqual(plugin_packages.registry_snapshot()["packages"]["multi"], record)
            path = APP / "plugins/multi/manifest.json"
            self.assertEqual(json.loads(path.read_bytes())["version"], record["version"])
            plugins.set_enabled("multi", False)
            body["archive_base64"] = base64.b64encode(pack("1.4.0", good_code)).decode()
            _, response = _api_data(server.api_plugins_install_local({}, body))
            self.assertFalse(response["data"]["loaded"])
            self.assertTrue(plugins.set_enabled("multi", True)["loaded"])
            plugins.uninstall("multi")
            self.assertNotIn("multi", plugin_packages.registry_snapshot()["packages"])
            plugin_packages.install_local(bad, confirm=True)
            plugin_packages.install_local(pack("2.0.0", good_code), confirm=True, upgrade=True)
            plugins.set_enabled("multi", True)
            live = plugins.discover()
            with self.assertRaisesRegex(CliError, "加载失败"):
                server.api_plugins_rollback({}, {"id": "multi", "confirm": True})
            self.assertIs(plugins.discover(), live)
            self.assertEqual(json.loads(path.read_bytes())["version"], "2.0.0")
            history = plugin_packages.registry_snapshot()["packages"]["multi"]["previous"]
            self.assertEqual([item["version"] for item in history], ["1.4.0"])


if __name__ == "__main__":
    unittest.main()
