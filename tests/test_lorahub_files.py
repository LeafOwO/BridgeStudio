"""Focused offline tests for lora_hub.files; no ComfyUI or real library."""
from __future__ import annotations

import base64
import hashlib
import json
import os
from pathlib import Path
import struct
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "plugins"), str(ROOT / "py")]

from agentbridge.output import CliError
from lora_hub.files import MAX_CHUNK, MAX_ITEM, Uploads, inspect_file, scan

TASK_ROOT = ROOT / "tests"


def safetensors(*, key="lora_unet_x.lora_down.weight", shape=(1, 1), dtype="F32", value=b"\0" * 4):
    header = {
        key: {"dtype": dtype, "shape": list(shape), "data_offsets": [0, len(value)]},
    }
    raw = json.dumps(header, separators=(",", ":")).encode("utf-8")
    return struct.pack("<Q", len(raw)) + raw + value


class LoraHubFilesTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=TASK_ROOT, prefix="files-")
        self.root = Path(self.temp.name)
        self.addCleanup(self.temp.cleanup)
        home = patch.dict(os.environ, AGENT_BRIDGE_HOME=str(self.root), HOME=str(self.root), TAG_LIBRARY_HOME=str(self.root))
        home.start()
        self.addCleanup(home.stop)
        self.source = self.root / "source.safetensors"
        self.data = safetensors()
        self.source.write_bytes(self.data)

    def test_inspect_stream_hash_and_shape(self):
        result = inspect_file(self.source, lambda: None)
        self.assertEqual(result["id"], hashlib.sha256(self.data).hexdigest())
        self.assertEqual(result["size"], len(self.data))
        self.assertEqual(result["adapter_tensors"], 1)

    def test_inspect_accepts_diffusers_and_ai_toolkit_adapter_names(self):
        cases = (
            "diffusion_model.blocks.0.0.attn.wq.lora_A.weight",
            "diffusion_model.blocks.0.0.attn.wq.lora_B.weight",
            "ffn_down.lora_down.weight",
            "ffn_down.lora_up.weight",
            "0.ffn_down.lora_a.default.weight",
            "proj.ffn_down.lokr_w1",
        )
        for i, key in enumerate(cases):
            path = self.root / f"adapter-{i}.safetensors"
            path.write_bytes(safetensors(key=key))
            result = inspect_file(path, lambda: None)
            self.assertEqual(result["adapter_tensors"], 1, key)

    def test_short_names_must_be_paired_in_the_same_module(self):
        for key in ("linear.b", "embedding.a_scale", "other.not_lora_update.weight",
                    "37.k_norm.diff", "layer.lora_a.unrelated"):
            with self.subTest(key=key), self.assertRaises(CliError):
                self.source.write_bytes(safetensors(key=key))
                inspect_file(self.source, lambda: None)
        for second in ("other.b", "0.ffn_down.b"):
            keys = ["0.ffn_down.a", second, "0.ffn_down.a_scale", "37.k_norm.diff"]
            header = {k: dict(dtype="F32", shape=[1], data_offsets=[i*4, i*4+4]) for i, k in enumerate(keys)}
            raw = json.dumps(header).encode()
            self.source.write_bytes(struct.pack("<Q", len(raw)) + raw + bytes(16))
            if second == "other.b":
                with self.assertRaises(CliError):
                    inspect_file(self.source, lambda: None)
            else:
                self.assertEqual(inspect_file(self.source, lambda: None)["adapter_tensors"], 3)

    def test_inspect_rejects_invalid_tensor_and_extension(self):
        bad = self.root / "bad.safetensors"
        bad.write_bytes(safetensors(shape=(1, 2)))
        with self.assertRaises(CliError) as error:
            inspect_file(bad, lambda: None)
        self.assertEqual(error.exception.code, "bad_param")
        txt = self.root / "model.bin"
        txt.write_bytes(self.data)
        with self.assertRaises(CliError) as error:
            inspect_file(txt, lambda: None)
        self.assertEqual(error.exception.code, "bad_param")

    def test_scan_uses_inspect_file_and_rejects_reparse(self):
        nested = self.root / "nested"
        nested.mkdir()
        second = nested / "second.safetensors"
        second.write_bytes(safetensors(key="lora_unet_x.lora_up.weight"))
        rows = scan(self.root, lambda: None)
        self.assertEqual([row["rel"] for row in rows], ["nested/second.safetensors", "source.safetensors"])
        link = self.root / "link.safetensors"
        try:
            link.symlink_to(self.source)
        except (OSError, NotImplementedError):
            # Windows without symlink privileges: simulate the reparse attribute.
            link.write_bytes(self.data)
        lstat = Path.lstat

        def marked(path):
            info = lstat(path)
            if path == link and not getattr(info, "st_file_attributes", 0) & 0x400:
                return SimpleNamespace(st_mode=info.st_mode, st_file_attributes=0x400)
            return info

        with patch.object(Path, "lstat", marked), self.assertRaises(CliError) as error:
            scan(self.root, lambda: None)
        self.assertEqual(error.exception.code, "bad_param")

    def test_upload_round_trip_and_non_overwrite_install(self):
        uploads = Uploads(self.root / "staging")
        name = "sub/model.safetensors"
        result = uploads.begin(name, len(self.data))
        upload = result["upload"]
        half = len(self.data) // 2
        self.assertEqual(uploads.chunk(upload, 0, base64.b64encode(self.data[:half]).decode())["offset"], half)
        self.assertEqual(
            uploads.chunk(upload, half, base64.b64encode(self.data[half:]).decode())["offset"],
            len(self.data),
        )
        finished = uploads.finish(upload, lambda: None)
        self.assertEqual(finished["sha"], hashlib.sha256(self.data).hexdigest())
        self.assertEqual(finished["id"], finished["sha"])
        self.assertEqual(scan(uploads.root, lambda: None), [])
        part, = uploads.root.glob(".upload-*.part")
        with self.assertRaises(CliError) as error:
            inspect_file(part, lambda: None)
        self.assertEqual(error.exception.code, "bad_param")
        installed = uploads.install(upload, finished["sha"], "models", lambda: None)
        self.assertEqual(installed["rel"], "models/sub/model.safetensors")
        target = uploads.root / installed["rel"]
        self.assertEqual(target.read_bytes(), self.data)
        self.assertFalse(list((self.root / "staging").glob(".upload-*.part")))
        self.assertEqual(scan(uploads.root, lambda: None)[0]["id"], finished["id"])
        self.assertNotIn(str(self.root), str(installed))
        target.write_bytes(b"existing content")

        second = uploads.begin(name, len(self.data))
        uploads.chunk(second["upload"], 0, base64.b64encode(self.data).decode())
        uploads.finish(second["upload"], lambda: None)
        with self.assertRaises(CliError) as error:
            uploads.install(second["upload"], finished["sha"], "models", lambda: None)
        self.assertEqual(error.exception.code, "busy")
        self.assertEqual(target.read_bytes(), b"existing content")
        uploads.cancel(second["upload"])

    def _finished(self):
        uploads = Uploads(self.root / "models")
        token = uploads.begin("x.safetensors", len(self.data))["upload"]
        uploads.chunk(token, 0, base64.b64encode(self.data).decode())
        result = uploads.finish(token, lambda: None)
        return uploads, token, result["id"]

    def test_rehash_same_size_before_publication(self):
        uploads, token, sha = self._finished()
        part, = uploads.root.glob("*.part")
        stamp = part.stat()
        part.write_bytes(self.data[:-1] + b"x")
        os.utime(part, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        with self.assertRaises(CliError) as error:
            uploads.install(token, sha, "", lambda: None)
        self.assertEqual(error.exception.code, "stale")
        self.assertFalse((uploads.root / "x.safetensors").exists())
        uploads.cancel(token)

    def test_replaced_part_at_append_and_install(self):
        uploads = Uploads(self.root / "models")
        for complete in (False, True):
            with self.subTest(complete=complete):
                token = uploads.begin("x.safetensors", len(self.data))["upload"]
                if complete:
                    uploads.chunk(token, 0, base64.b64encode(self.data).decode())
                    sha = uploads.finish(token, lambda: None)["id"]
                part = uploads.root / (".upload-" + token + ".part")
                part.rename(part.with_suffix(".original"))
                replacement = self.data if complete else b""
                part.write_bytes(replacement)
                with self.assertRaises(CliError) as error:
                    if complete:
                        uploads.install(token, sha, "", lambda: None)
                    else:
                        uploads.chunk(token, 0, base64.b64encode(self.data).decode())
                self.assertEqual(error.exception.code, "stale")
                uploads.cancel(token)
                self.assertEqual(part.read_bytes(), replacement)
                self.assertFalse((uploads.root / "x.safetensors").exists())

    def test_publication_errors_do_not_disclose_paths(self):
        uploads, token, sha = self._finished()
        with patch("lora_hub.files.os.link", side_effect=PermissionError(str(self.root))):
            with self.assertRaises(CliError) as error:
                uploads.install(token, sha, "", lambda: None)
        self.assertEqual(error.exception.code, "forbidden")
        self.assertNotIn(str(self.root), str(vars(error.exception)))
        self.assertFalse((uploads.root / "x.safetensors").exists())
        uploads.cancel(token)

    def test_retire_does_not_wait_for_install_check(self):
        uploads, token, sha = self._finished()
        checking, resume, retired = threading.Event(), threading.Event(), threading.Event()
        errors = []

        def check():
            checking.set()
            resume.wait(5)

        def install():
            try:
                uploads.install(token, sha, "", check)
            except CliError as exc:
                errors.append(exc.code)

        def retire():
            uploads.retire()
            retired.set()

        worker = threading.Thread(target=install)
        worker.start()
        self.assertTrue(checking.wait(2))
        stopper = threading.Thread(target=retire)
        stopper.start()
        try:
            self.assertTrue(retired.wait(1), "retire blocked on an in-flight check")
        finally:
            resume.set()
            worker.join(3)
            stopper.join(3)
        self.assertFalse(worker.is_alive())
        self.assertEqual(errors, ["stale"])
        self.assertFalse((uploads.root / "x.safetensors").exists())
        with uploads._lock:
            uploads._prune()
        self.assertFalse(list(uploads.root.glob("*.part")))

    def test_three_mib_chunk_limit_and_quota(self):
        uploads = Uploads(self.root / "models")
        self.assertFalse(uploads.root.exists())
        self.assertEqual(MAX_CHUNK, 3 * 1024 ** 2)
        token = uploads.begin("one.safetensors", MAX_ITEM)["upload"]
        other = uploads.begin("two.safetensors", MAX_ITEM)["upload"]
        with self.assertRaises(CliError) as error:
            uploads.begin("three.safetensors", 10)
        self.assertEqual(error.exception.code, "busy")
        data = b"x" * MAX_CHUNK
        with self.assertRaises(CliError) as error:
            uploads.chunk(token, 0, base64.b64encode(data + b"x").decode())
        self.assertEqual(error.exception.code, "bad_param")
        self.assertEqual(uploads.chunk(token, 0, base64.b64encode(data).decode())["offset"], MAX_CHUNK)
        uploads.cancel(token)
        uploads.cancel(other)
        self.assertFalse(list(uploads.root.glob("*.part")))

    def test_upload_limits_offsets_and_name_rules(self):
        uploads = Uploads(self.root / "staging")
        for name in ("", ".", "../x.safetensors", "a//b.safetensors", "CON.safetensors",
                     "a/.. /b.safetensors", "a:b.safetensors", "\\\\server\\x.safetensors"):
            with self.subTest(name=name), self.assertRaises(CliError) as error:
                uploads.begin(name, 9)
            self.assertEqual(error.exception.code, "bad_param")
        with self.assertRaises(CliError) as error:
            uploads.begin("x.safetensors", MAX_ITEM + 1)
        self.assertEqual(error.exception.code, "bad_param")
        item = uploads.begin("x.safetensors", len(self.data))
        with self.assertRaises(CliError) as error:
            uploads.chunk(item["upload"], 1, base64.b64encode(self.data).decode())
        self.assertEqual(error.exception.code, "bad_param")
        with self.assertRaises(CliError) as error:
            uploads.chunk(item["upload"], 0, "%%%")
        self.assertEqual(error.exception.code, "bad_param")
        uploads.cancel(item["upload"])

    def test_expiry_check_failure_cancel_and_retire(self):
        uploads = Uploads(self.root / "staging")
        item = uploads.begin("x.safetensors", len(self.data))
        with patch("lora_hub.files.time.monotonic", return_value=10_000):
            uploads._uploads[item["upload"]]["expires"] = 9_999
            with self.assertRaises(CliError) as error:
                uploads.chunk(item["upload"], 0, base64.b64encode(self.data).decode())
            self.assertEqual(error.exception.code, "stale")
        item = uploads.begin("y.safetensors", len(self.data))
        uploads.chunk(item["upload"], 0, base64.b64encode(self.data).decode())
        with self.assertRaises(CliError) as error:
            uploads.finish(item["upload"], lambda: False)
        self.assertEqual(error.exception.code, "stale")
        self.assertEqual(uploads.cancel(item["upload"])["cancelled"], True)
        self.assertEqual(uploads.retire(), {"retired": True})
        with self.assertRaises(CliError) as error:
            uploads.begin("z.safetensors", len(self.data))
        self.assertEqual(error.exception.code, "stale")


if __name__ == "__main__":
    unittest.main()
