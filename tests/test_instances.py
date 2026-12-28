"""多实例配置、共享模型目录与远程地址/隧道校验（K-01/K-17/K-22）。"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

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

from agentbridge import config, env_snapshot, instances, remote  # noqa: E402
from agentbridge.output import CliError  # noqa: E402


class InstanceTests(unittest.TestCase):
    def setUp(self):
        config.reset_cache()
        (HOME / "config.json").write_text("{}", encoding="utf-8")
        config.reset_cache()

    def test_legacy_config_migrates_and_projects(self):
        cfg_path = HOME / "config.json"
        cfg_path.write_text(json.dumps({
            "comfy_url": "http://127.0.0.1:8199",
            "comfy_dir": str(HOME / "comfy"),
            "comfy_python": str(HOME / "python.exe"),
        }), encoding="utf-8")
        config.reset_cache()
        cfg = config.load()
        self.assertEqual(cfg["active_instance"], "default")
        self.assertEqual([i["id"] for i in cfg["instances"]], ["default"])
        self.assertEqual(cfg["comfy_dir"], str(HOME / "comfy"))
        self.assertTrue(config.ensure_migrated())
        self.assertFalse(config.ensure_migrated())
        raw = json.loads(cfg_path.read_text(encoding="utf-8"))
        self.assertIn("instances", raw)
        # 顶层旧字段仍保留给老插件兼容投影
        self.assertEqual(raw["comfy_dir"], str(HOME / "comfy"))
        self.assertEqual(raw["active_instance"], "default")

    def test_add_switch_update_delete_and_state_isolation(self):
        first_state = str(config.state_dir("sample"))
        added = instances.add_instance({
            "id": "second", "name": "二号实例",
            "comfy_url": "http://127.0.0.1:8190",
            "comfy_dir": str(HOME / "comfy2"),
            "extra_model_dirs": [str(HOME / "shared-models")],
        })
        self.assertEqual(added["active"], "default")
        self.assertEqual(len(instances.list_instances()), 2)
        with self.assertRaises(CliError) as ctx:
            instances.add_instance({"id": "second", "name": "重复"})
        self.assertEqual(ctx.exception.code, "already_exists")

        instances.switch_instance("second")
        cfg = config.load()
        self.assertEqual(cfg["active_instance"], "second")
        self.assertEqual(cfg["comfy_url"], "http://127.0.0.1:8190")
        self.assertEqual(cfg["comfy_dir"], str(HOME / "comfy2"))
        second_state = str(config.state_dir("sample"))
        self.assertNotEqual(first_state, second_state)
        self.assertIn("instances", second_state)

        # 旧式顶层写入落到当前实例
        config.update(lambda c: c.__setitem__("comfy_dir", str(HOME / "comfy2b")))
        self.assertEqual(instances.get_instance("second")["comfy_dir"], str(HOME / "comfy2b"))
        # 切回默认实例仍保持原配置
        instances.switch_instance("default")
        self.assertEqual(config.load()["comfy_dir"], "")

        shared = instances.shared_model_dirs()
        self.assertTrue(any(item["scope"] == "instance" for item in shared) is False)  # default 实例无额外目录
        instances.switch_instance("second")
        shared = instances.shared_model_dirs()
        self.assertTrue(any(item["scope"] == "instance" and item["read_only"] for item in shared))
        # 删除需确认且归档实例状态目录
        with self.assertRaises(CliError):
            instances.delete_instance("second", confirm=False)
        config.state_dir("marker").mkdir(parents=True, exist_ok=True)
        res = instances.delete_instance("second", confirm=True)
        self.assertTrue(res["removed"])
        self.assertEqual(res["active"], "default")
        with self.assertRaises(CliError):
            instances.delete_instance("default", confirm=True)

    def test_instance_notes_roundtrip(self):
        instances.add_instance({"id": "noted", "name": "备注实例", "notes": "  第一版备注  "})
        self.assertEqual(instances.get_instance("noted")["notes"], "第一版备注")
        instances.update_instance("noted", {"notes": "第二版备注"})
        self.assertEqual(instances.get_instance("noted")["notes"], "第二版备注")
        # 从磁盘重新加载后仍保留
        config.reset_cache()
        self.assertEqual(instances.get_instance("noted")["notes"], "第二版备注")
        # 更新其它字段不会丢 notes，清空后回落为空串
        instances.update_instance("noted", {"name": "改名实例"})
        self.assertEqual(instances.get_instance("noted")["notes"], "第二版备注")
        instances.update_instance("noted", {"notes": ""})
        self.assertEqual(instances.get_instance("noted")["notes"], "")
        with self.assertRaises(CliError):
            instances.update_instance("noted", {"notes": "x" * 501})

    def test_shared_dirs_validation_and_scope(self):
        res = instances.set_shared_model_dirs([str(HOME / "s1"), ""], scope="global")
        self.assertEqual(res["dirs"][0]["scope"], "global")
        self.assertTrue(res["dirs"][0]["read_only"])
        with self.assertRaises(CliError):
            instances.set_shared_model_dirs("not-a-list")

    def test_save_syncs_top_level_fields_when_no_old_file(self):
        cfg_path = HOME / "config.json"
        cfg_path.unlink()
        config.reset_cache()
        data = {"instances": [{"id": "default", "name": "默认实例", "comfy_url": "http://127.0.0.1:8188"}],
                "active_instance": "default", "comfy_dir": str(HOME / "saved-comfy")}
        config.save(data)
        loaded = config.load()
        self.assertEqual(loaded["comfy_dir"], str(HOME / "saved-comfy"))
        self.assertEqual(instances.get_instance("default")["comfy_dir"], str(HOME / "saved-comfy"))

    def test_snapshot_restore_rejects_cross_instance(self):
        config.update(lambda c: c.__setitem__("comfy_dir", str(HOME / "comfy-inst")))
        config.update(lambda c: c.__setitem__("comfy_url", "http://127.0.0.1:1"))
        snap = {"id": "snap-cross-1", "instance_id": "other", "created_at": 1}
        folder = config.state_dir("env_snapshots")
        (folder / "snap-cross-1.json").write_text(json.dumps(snap), encoding="utf-8")
        with self.assertRaises(CliError) as ctx:
            env_snapshot.restore_snapshot("snap-cross-1", confirm=True)
        self.assertEqual(ctx.exception.code, "instance_mismatch")

    def test_instance_validation_rejects_bad_values(self):
        for payload in (
            {"id": "Bad Upper", "name": "x"},
            {"id": "ok", "name": "x", "comfy_url": ("http://" + "user" + ":" + "pw" + "@127.0.0.1:8188")},
            {"id": "ok", "name": "x", "ssh": {"host": "h", "password": "secret"}},
            {"id": "ok", "name": "x", "unknown": 1},
            {"id": "ok", "name": "x", "remote": "yes"},
        ):
            with self.subTest(payload=payload), self.assertRaises(CliError):
                instances.validate_instance(payload)
        clean = instances.validate_instance({
            "id": "ok", "name": "测试", "comfy_url": "http://127.0.0.1:8191",
            "ssh": {"host": "gpu.example.invalid", "port": 2222, "user": "alice",
                    "local_port": 18188, "remote_port": 8188},
        })
        self.assertTrue(clean["ssh"]["enabled"])

    def test_remote_gate_and_tunnel_argv(self):
        url = "http://gpu.example.invalid:8188"
        with self.assertRaises(CliError) as ctx:
            remote.check_allowed(url, cfg={"allow_remote_comfy": False}, instance={"remote": False})
        self.assertEqual(ctx.exception.code, "remote_not_allowed")
        self.assertTrue(remote.check_allowed(url, cfg={"allow_remote_comfy": True})["host"] == "gpu.example.invalid")
        self.assertTrue(remote.check_allowed("http://127.0.0.1:8188", cfg={})["loopback"])
        argv = remote.build_ssh_argv(18188, {
            "enabled": True, "host": "gpu.example.invalid", "port": 2222, "user": "alice",
            "local_port": 18188, "remote_host": "127.0.0.1", "remote_port": 8188,
        })
        self.assertEqual(argv[0], "ssh")
        self.assertIn("127.0.0.1:18188:127.0.0.1:8188", argv)
        self.assertIn("BatchMode=yes", argv)
        with self.assertRaises(CliError):
            remote.build_ssh_argv(18188, {"enabled": True, "host": "bad host", "user": "u"})

    def test_tunnel_start_status_stop_with_fake_process(self):
        instances.add_instance({
            "id": "remote1", "name": "远程", "comfy_url": "http://127.0.0.1:18188", "remote": True,
            "ssh": {"host": "gpu.example.invalid", "port": 22, "user": "alice",
                    "local_port": 18188, "remote_port": 8188},
        })
        instances.switch_instance("remote1")

        class FakeProc:
            pid = 4321
            def __init__(self):
                self.terminated = False
            def poll(self):
                return 0 if self.terminated else None
            def wait(self, timeout=None):
                return 0
            def terminate(self):
                self.terminated = True
            def kill(self):
                self.terminated = True

        proc = FakeProc()
        with patch.object(remote.shutil, "which", return_value=str(HOME / "ssh")), \
                patch.object(remote.subprocess, "Popen", return_value=proc) as popen:
            with self.assertRaises(CliError):
                remote.start_tunnel(confirm=False)
            started = remote.start_tunnel(confirm=True)
            self.assertTrue(started["running"])
            self.assertEqual(started["pid"], 4321)
            args = popen.call_args[0][0]
            self.assertEqual(args[0], str(HOME / "ssh"))
            self.assertIn("-N", args)
            # 第二次启动复用现有隧道，不重复启动进程
            again = remote.start_tunnel(confirm=True)
            self.assertTrue(again["running"])
            self.assertEqual(popen.call_count, 1)
        stopped = remote.stop_tunnel()
        self.assertTrue(stopped["stopped"])
        self.assertFalse(remote.tunnel_status()["running"])


if __name__ == "__main__":
    unittest.main()
