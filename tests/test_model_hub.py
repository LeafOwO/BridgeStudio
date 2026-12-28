"""Offline tests for the model library operations and model_hub plugin (K-05/K-22)."""
from __future__ import annotations

import contextlib
import hashlib
import importlib.util
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "py")]

from agentbridge import config, downloads, instances, models_ops, permissions, plugin_settings, tasks  # noqa: E402
from agentbridge.output import CliError  # noqa: E402

PLUGIN_DIR = ROOT / "plugins" / "model_hub"


def load_plugin_module():
    spec = importlib.util.spec_from_file_location("model_hub_plugin_offline_test", PLUGIN_DIR / "plugin.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def safetensors_bytes(metadata=None, payload=b"data"):
    header = {"tensor": {"dtype": "F32", "shape": [0], "data_offsets": [0, 0]}}
    if metadata is not None:
        header["__metadata__"] = metadata
    raw = json.dumps(header, ensure_ascii=False).encode("utf-8")
    return len(raw).to_bytes(8, "little") + raw + payload


class HubCase(unittest.TestCase):
    def setUp(self):
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        base = Path(self.stack.enter_context(tempfile.TemporaryDirectory(prefix="bs-model-hub-")))
        self.base = base
        self.home = base / "home"
        self.home.mkdir()
        self.comfy = base / "comfy"
        self.comfy.mkdir()
        self.models = self.comfy / "models"
        self.models.mkdir()
        env = {"AGENT_BRIDGE_HOME": str(self.home), "AGENT_BRIDGE_ROOT": str(ROOT)}
        self.stack.enter_context(patch.dict(os.environ, env))
        for target, attr, value in (
            (config, "ROOT", ROOT),
            (config, "_data_root", None),
            (config, "_cache", None),
            (config, "_active_path", None),
            (config, "CONFIG_PATH", self.home / "config.json"),
        ):
            self.stack.enter_context(patch.object(target, attr, value))
        self.write_config({"comfy_dir": str(self.comfy)})
        models_ops.reset_hash_cache()
        downloads.reset_for_tests()
        tasks.clear_done()
        self.addCleanup(models_ops.reset_hash_cache)
        self.addCleanup(downloads.reset_for_tests)
        self.addCleanup(tasks.clear_done)

    def write_config(self, data, *, extra=None):
        payload = dict(data)
        if extra:
            payload.update(extra)
        (self.home / "config.json").write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        config._cache = None
        config._active_path = None
        config._data_root = None

    def put(self, rel, data: bytes = b"data"):
        path = self.models / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def put_model(self, rel, *, metadata=None, payload=b"data"):
        path = self.models / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        if str(rel).lower().endswith(".safetensors"):
            path.write_bytes(safetensors_bytes(metadata, payload))
        else:
            path.write_bytes(payload)
        return path


class CategoryAndRootTests(HubCase):
    def test_classify_category_aliases_and_unknown(self):
        self.assertEqual(models_ops.classify_category("checkpoints"), "checkpoints")
        self.assertEqual(models_ops.classify_category(["unet"]), "diffusion_models")
        self.assertEqual(models_ops.classify_category("LoRA/foo"), "loras")
        self.assertEqual(models_ops.classify_category("clip"), "text_encoders")
        self.assertEqual(models_ops.classify_category("upscale"), "upscale_models")
        self.assertEqual(models_ops.classify_category("embedding"), "embeddings")
        self.assertEqual(models_ops.classify_category("style_models"), "style_models")
        self.assertEqual(models_ops.classify_category("audio_encoders"), "audio_encoders")
        self.assertEqual(models_ops.classify_category("ipadapter"), "ipadapter")
        self.assertEqual(models_ops.classify_category("controlnet"), "controlnet")
        self.assertEqual(models_ops.classify_category("weird_dir"), "other")
        self.assertEqual(models_ops.classify_category(""), "other")
        self.assertEqual(models_ops.classify_category(None), "other")
        self.assertEqual(models_ops.canonical_category("lora"), "loras")
        self.assertEqual(models_ops.canonical_category("VAE"), "vae")
        self.assertIsNone(models_ops.canonical_category("weird"))

    def test_model_roots_local_shared_and_dedup(self):
        extra_lora = self.base / "external_loras"
        extra_lora.mkdir()
        download_dir = self.base / "downloads"
        download_dir.mkdir()
        shared = self.base / "shared_models"
        (shared / "loras").mkdir(parents=True)
        self.write_config({
            "comfy_dir": str(self.comfy),
            "comfy_lora_dir": str(extra_lora),
            "download_dirs": [str(download_dir)],
            "shared_model_dirs": [str(shared), str(Path(self.base.anchor)), str(shared)],
        })
        roots = models_ops.model_roots(include_shared=True)
        ids = [r["id"] for r in roots]
        self.assertEqual(ids[:3], ["models", "lora", roots[2]["id"]])
        by_id = {r["id"]: r for r in roots}
        self.assertTrue(by_id["models"]["writable"])
        self.assertFalse(by_id["models"]["shared"])
        self.assertEqual(by_id["models"]["kind"], "models")
        self.assertEqual(by_id["lora"]["kind"], "lora")
        self.assertTrue(by_id["lora"]["writable"])
        self.assertEqual(roots[2]["kind"], "extra")
        self.assertTrue(roots[2]["writable"])
        shared_roots = [r for r in roots if r["shared"]]
        self.assertEqual(len(shared_roots), 1)
        self.assertFalse(shared_roots[0]["writable"])
        self.assertEqual(shared_roots[0]["kind"], "extra")
        self.assertTrue(shared_roots[0]["exists"])
        self.assertTrue(models_ops._is_bad_root(Path(self.base.anchor)))
        local_only = models_ops.model_roots(include_shared=False)
        self.assertTrue(all(not r["shared"] for r in local_only))
        report = models_ops.shared_model_dirs_report()
        self.assertEqual(len(report), 1)
        self.assertTrue(report[0]["read_only"])
        self.assertFalse(report[0]["writable"])

    def test_derived_lora_dir_inside_models_is_deduplicated(self):
        self.write_config({"comfy_dir": str(self.comfy)})
        roots = models_ops.model_roots(include_shared=False)
        self.assertEqual([r["id"] for r in roots], ["models"])


class ScanAndMetadataTests(HubCase):
    def test_parse_safetensors_metadata(self):
        meta = {
            "modelspec.architecture": "stable-diffusion-xl-v1-base/lora",
            "modelspec.trigger_phrase": "foo, bar, foo",
            "ss_tag_frequency": json.dumps({"dataset": {"alpha": 3, "beta": 1}}, ensure_ascii=False),
        }
        path = self.base / "meta.safetensors"
        path.write_bytes(safetensors_bytes(meta))
        parsed = models_ops.parse_safetensors_metadata(path)
        self.assertEqual(parsed["base_model"], "stable-diffusion-xl-v1-base/lora")
        self.assertEqual(parsed["trigger_words"][:2], ["foo", "bar"])
        self.assertIn("alpha", parsed["trigger_words"])
        self.assertTrue(set(parsed) <= {"base_model", "trigger_words"})

        short = self.base / "short.safetensors"
        short.write_bytes(b"1234")
        self.assertEqual(models_ops.parse_safetensors_metadata(short), {})
        huge = self.base / "huge.safetensors"
        huge.write_bytes((2 * 1024 * 1024).to_bytes(8, "little"))
        self.assertEqual(models_ops.parse_safetensors_metadata(huge), {})
        corrupt = self.base / "corrupt.safetensors"
        corrupt.write_bytes((4).to_bytes(8, "little") + b"{bad")
        self.assertEqual(models_ops.parse_safetensors_metadata(corrupt), {})
        missing = self.base / "missing.safetensors"
        self.assertEqual(models_ops.parse_safetensors_metadata(missing), {})

    def test_scan_models_categories_shared_metadata_and_filters(self):
        shared = self.base / "shared_models"
        (shared / "loras").mkdir(parents=True)
        (shared / "loras" / "shared_lora.safetensors").write_bytes(
            safetensors_bytes({"modelspec.base_model": "sd_v1.5"}))
        self.write_config({"comfy_dir": str(self.comfy), "shared_model_dirs": [str(shared)]})

        base_meta = {
            "modelspec.architecture": "stable-diffusion-xl-v1-base/lora",
            "modelspec.trigger_phrase": "foo, bar",
        }
        self.put_model("checkpoints/sdxl/base.safetensors", metadata=base_meta)
        self.put_model("loras/anime/style.safetensors")
        self.put_model("loras/sub/nested.safetensors")
        self.put_model("vae/vae.ckpt")
        self.put_model("embeddings/emb.bin")
        self.put_model("clip_vision/cv.pt")
        self.put_model("custom_misc/file.pt")
        self.put_model("root_level.pt")
        self.put("checkpoints/ignore.txt", b"text")
        self.put("checkpoints/.hidden.safetensors", safetensors_bytes())
        deep = self.models / "checkpoints" / "/".join(f"d{i}" for i in range(9))
        deep.mkdir(parents=True)
        (deep / "too_deep.safetensors").write_bytes(safetensors_bytes())

        result = models_ops.scan_models()
        self.assertEqual(set(result), {"roots", "items", "total", "by_category", "errors"})
        items = result["items"]
        self.assertEqual(result["total"], len(items))
        by_rel = {item["rel"]: item for item in items}
        self.assertIn("checkpoints/sdxl/base.safetensors", by_rel)
        self.assertIn("root_level.pt", by_rel)
        self.assertIn("custom_misc/file.pt", by_rel)
        self.assertIn("loras/sub/nested.safetensors", by_rel)
        self.assertIn("loras/shared_lora.safetensors", by_rel)
        self.assertNotIn("checkpoints/ignore.txt", by_rel)
        self.assertNotIn("checkpoints/.hidden.safetensors", by_rel)
        self.assertFalse(any("too_deep" in rel for rel in by_rel))
        self.assertTrue(any(err.get("code") == "depth_limit" for err in result["errors"]))

        base = by_rel["checkpoints/sdxl/base.safetensors"]
        self.assertEqual(base["id"], models_ops._item_id(base["root_id"], base["rel"]))
        self.assertEqual(base["category"], "checkpoints")
        self.assertEqual(base["raw_dir"], "checkpoints")
        self.assertEqual(base["ext"], ".safetensors")
        self.assertEqual(base["source"], "local")
        self.assertTrue(base["writable"])
        self.assertFalse(base["shared"])
        self.assertEqual(base["metadata"]["base_model"], "stable-diffusion-xl-v1-base/lora")
        self.assertEqual(base["metadata"]["trigger_words"][:2], ["foo", "bar"])

        self.assertEqual(by_rel["root_level.pt"]["category"], "other")
        self.assertEqual(by_rel["root_level.pt"]["raw_dir"], "")
        self.assertEqual(by_rel["custom_misc/file.pt"]["category"], "other")
        self.assertEqual(by_rel["custom_misc/file.pt"]["raw_dir"], "custom_misc")
        self.assertEqual(by_rel["vae/vae.ckpt"]["category"], "vae")
        self.assertEqual(by_rel["embeddings/emb.bin"]["category"], "embeddings")
        self.assertEqual(by_rel["clip_vision/cv.pt"]["category"], "clip_vision")

        shared_item = by_rel["loras/shared_lora.safetensors"]
        self.assertTrue(shared_item["shared"])
        self.assertFalse(shared_item["writable"])
        self.assertTrue(shared_item["root_id"].startswith("shared_"))
        self.assertEqual(shared_item["category"], "loras")
        self.assertEqual(shared_item["metadata"]["base_model"], "sd_v1.5")

        self.assertEqual(result["by_category"]["checkpoints"], 1)
        self.assertEqual(result["by_category"]["loras"], 3)
        self.assertEqual(result["by_category"]["other"], 2)
        self.assertEqual(result["by_category"]["vae"], 1)

        loras = models_ops.scan_models(category="loras")
        self.assertEqual(loras["total"], 3)
        alias = models_ops.scan_models(category="lora")
        self.assertEqual(alias["total"], 3)
        raw_other = models_ops.scan_models(category="custom_misc")
        self.assertEqual([i["rel"] for i in raw_other["items"]], ["custom_misc/file.pt"])
        filtered = models_ops.scan_models(query="STYLE")
        self.assertEqual([i["rel"] for i in filtered["items"]], ["loras/anime/style.safetensors"])
        local_only = models_ops.scan_models(shared=False)
        self.assertFalse(any(i["shared"] for i in local_only["items"]))
        self.assertNotIn("loras/shared_lora.safetensors", {i["rel"] for i in local_only["items"]})
        only_shared = models_ops.scan_models(roots=[shared_item["root_id"]])
        self.assertEqual([i["rel"] for i in only_shared["items"]], ["loras/shared_lora.safetensors"])

    def test_scan_skips_link_when_supported(self):
        target = self.base / "outside.safetensors"
        target.write_bytes(safetensors_bytes())
        link = self.models / "loras" / "linked.safetensors"
        link.parent.mkdir(parents=True, exist_ok=True)
        symlink_created = True
        try:
            os.symlink(str(target), str(link))
        except (OSError, NotImplementedError):
            symlink_created = False
            link.write_bytes(target.read_bytes())
        if symlink_created:
            result = models_ops.scan_models()
            self.assertNotIn("loras/linked.safetensors", {i["rel"] for i in result["items"]})
        else:
            size = link.stat().st_size
            original = models_ops.pathsafe.is_reparse_info
            with patch.object(models_ops.pathsafe, "is_reparse_info",
                              side_effect=lambda info: getattr(info, "st_size", -1) == size or original(info)):
                result = models_ops.scan_models()
            self.assertNotIn("loras/linked.safetensors", {i["rel"] for i in result["items"]})

    def test_scan_skips_reparse_flagged_entry(self):
        self.put_model("loras/normal.safetensors")
        flagged = self.put("loras/flagged.safetensors", b"x" * 777777)
        original = models_ops.pathsafe.is_reparse_info

        def fake_reparse(info):
            return getattr(info, "st_size", -1) == 777777 or original(info)

        with patch.object(models_ops.pathsafe, "is_reparse_info", side_effect=fake_reparse):
            result = models_ops.scan_models()
        rels = {i["rel"] for i in result["items"]}
        self.assertIn("loras/normal.safetensors", rels)
        self.assertNotIn("loras/flagged.safetensors", rels)
        self.assertTrue(flagged.exists())


class HashAndDuplicateTests(HubCase):
    def test_hash_models_cache_and_duplicates(self):
        a = self.put("checkpoints/a.safetensors", safetensors_bytes(payload=b"same"))
        b = self.put("loras/b.safetensors", safetensors_bytes(payload=b"same"))
        c = self.put("loras/c.safetensors", safetensors_bytes(payload=b"different"))
        expected_a = hashlib.sha256(a.read_bytes()).hexdigest()
        expected_c = hashlib.sha256(c.read_bytes()).hexdigest()
        scanned = models_ops.scan_models(refresh=True)
        by_rel = {item["rel"]: item for item in scanned["items"]}
        item_a = by_rel["checkpoints/a.safetensors"]
        hashes = models_ops.hash_models()
        self.assertEqual(len(hashes), 3)
        self.assertEqual(hashes[item_a["id"]], expected_a)
        self.assertEqual(hashes[by_rel["loras/c.safetensors"]["id"]], expected_c)

        cache_path = config.state_dir("model_hub") / "hash_cache.json"
        self.assertTrue(cache_path.is_file())
        cache = json.loads(cache_path.read_text(encoding="utf-8"))
        entries = cache["entries"]
        self.assertEqual(entries[models_ops._cache_key(item_a["root_id"], item_a["rel"],
                                                       item_a["size"], item_a["mtime"])], expected_a)

        with patch.object(models_ops, "sha256_file", side_effect=AssertionError("should use cache")):
            cached = models_ops.file_sha256(a, cached=True, root_id=item_a["root_id"], rel=item_a["rel"])
        self.assertEqual(cached, expected_a)

        groups = models_ops.find_duplicates()
        self.assertIn("groups", groups)
        self.assertIn("duplicates", groups)
        self.assertEqual(groups["group_count"], 1)
        group = groups["groups"][0]
        self.assertEqual(group["sha256"], expected_a)
        self.assertEqual(group["size"], a.stat().st_size)
        self.assertEqual(len(group["ids"]), 2)
        self.assertEqual(sorted(group["names"]), ["a.safetensors", "b.safetensors"])
        self.assertEqual(groups["wasted_bytes"], a.stat().st_size)

        rescanned = models_ops.scan_models()
        marked = {i["rel"]: i for i in rescanned["items"]}
        self.assertTrue(marked["loras/b.safetensors"].get("duplicate_of"))

        limited = models_ops.hash_models([item_a["id"]])
        self.assertEqual(list(limited), [item_a["id"]])

    def test_sha256_file_honours_cancel_handle(self):
        path = self.put("checkpoints/big.bin", b"x" * (2 * 1024 * 1024))

        class Handle:
            def __init__(self):
                self.calls = 0

            def check_cancel(self):
                self.calls += 1
                if self.calls > 1:
                    raise tasks.CancelledError("cancelled")

        with self.assertRaises(tasks.CancelledError):
            models_ops.sha256_file(path, handle=Handle(), chunk=1024 * 1024)
        with self.assertRaises(tasks.CancelledError):
            models_ops.sha256_file(path, handle=Handle(), chunk=1024 * 1024)


class OrganizeTrashTests(HubCase):
    class FakeFacade:
        def __init__(self, allowed=True, roots=None):
            self.allowed = allowed
            self.roots = roots

        def has(self, name, mode=None):
            return self.allowed if name == "fs" and mode == "write" else False

        def write_roots(self):
            return self.roots or []

    def test_organize_move_validation_and_conflicts(self):
        moving = self.put_model("loras/move_me.safetensors")
        stale = self.put_model("checkpoints/sorted/move_me.safetensors")
        stale.unlink()
        conflict_a = self.put_model("loras/conflict.safetensors", payload=b"one")
        conflict_b = self.put_model("vae/conflict.safetensors", payload=b"two")
        existing = self.put_model("loras/existing.safetensors", payload=b"new")
        self.put_model("checkpoints/existing.safetensors", payload=b"old")
        shared = self.base / "shared_models"
        (shared / "loras").mkdir(parents=True)
        shared_file = shared / "loras" / "readonly.safetensors"
        shared_file.write_bytes(safetensors_bytes())
        self.write_config({"comfy_dir": str(self.comfy), "shared_model_dirs": [str(shared)]})

        scan = models_ops.scan_models()
        by_rel = {i["rel"]: i for i in scan["items"]}
        item_moving = by_rel["loras/move_me.safetensors"]
        item_conflict_a = by_rel["loras/conflict.safetensors"]
        item_conflict_b = by_rel["vae/conflict.safetensors"]
        item_existing = by_rel["loras/existing.safetensors"]
        item_shared = by_rel["loras/readonly.safetensors"]

        with self.assertRaises(CliError) as err:
            models_ops.organize_move([{"id": item_moving["id"]}], "checkpoints/sorted")
        self.assertEqual(err.exception.code, "bad_param")

        for bad in ("../evil", "a/../b", "a//b", "/abs", "CON", "a:b", "x" * 121, ".hidden"):
            with self.assertRaises(CliError):
                models_ops.organize_move([{"id": item_moving["id"]}], bad, confirm=True)
        bad_abs = str(Path(self.base.anchor) / "evil")
        with self.assertRaises(CliError):
            models_ops.organize_move([{"id": item_moving["id"]}], bad_abs, confirm=True)

        shared_result = models_ops.organize_move([{"id": item_shared["id"]}], "loras/moved", confirm=True)
        self.assertEqual(shared_result["moved"], [])
        self.assertEqual(shared_result["failed"][0]["code"], "read_only")
        self.assertTrue(shared_file.exists())

        denied = self.FakeFacade(allowed=False)
        with self.assertRaises(CliError) as err:
            models_ops.organize_move([{"id": item_moving["id"]}], "checkpoints/sorted",
                                     confirm=True, facade=denied)
        self.assertEqual(err.exception.code, "forbidden")

        narrow = self.FakeFacade(allowed=True, roots=[str(self.home)])
        with self.assertRaises(CliError) as err:
            models_ops.organize_move([{"id": item_moving["id"]}], "checkpoints/sorted",
                                     confirm=True, facade=narrow)
        self.assertEqual(err.exception.code, "forbidden")

        allowed = self.FakeFacade(allowed=True, roots=[str(self.comfy), str(config.state_dir())])
        result = models_ops.organize_move(
            [{"id": item_moving["id"]}, {"id": item_conflict_a["id"]}],
            "checkpoints/sorted", confirm=True, facade=allowed)
        self.assertEqual(len(result["moved"]), 2)
        self.assertEqual(result["failed"], [])
        self.assertFalse(moving.exists())
        moved_path = self.models / "checkpoints" / "sorted" / "move_me.safetensors"
        self.assertTrue(moved_path.is_file())
        self.assertTrue((self.models / "checkpoints" / "sorted" / "conflict.safetensors").is_file())
        self.assertEqual(result["target_subdir"], "checkpoints/sorted")
        self.assertEqual(result["moved"][0]["target_rel"], "checkpoints/sorted/move_me.safetensors")

        conflict_result = models_ops.organize_move([{"id": item_conflict_b["id"]}], "checkpoints/sorted",
                                                   confirm=True)
        self.assertEqual(conflict_result["moved"], [])
        self.assertEqual(conflict_result["failed"][0]["code"], "file_exists")
        self.assertEqual(conflict_b.read_bytes(), safetensors_bytes(payload=b"two"))

        existing_result = models_ops.organize_move([{"id": item_existing["id"]}], "checkpoints",
                                                   confirm=True)
        self.assertEqual(existing_result["failed"][0]["code"], "file_exists")
        self.assertEqual(existing.read_bytes(), safetensors_bytes(payload=b"new"))

        same = models_ops.organize_move([{"root_id": "models", "rel": "checkpoints/sorted/move_me.safetensors"}],
                                        "checkpoints/sorted", confirm=True)
        self.assertEqual(same["failed"][0]["code"], "same_path")

        unknown = models_ops.organize_move([{"id": "0" * 24}], "checkpoints/sorted", confirm=True)
        self.assertEqual(unknown["failed"][0]["code"], "not_found")

    def test_trash_list_restore_and_validation(self):
        trashable = self.put_model("loras/trash_me.safetensors", payload=b"trash")
        original_bytes = trashable.read_bytes()
        shared = self.base / "shared_models"
        (shared / "loras").mkdir(parents=True)
        shared_file = shared / "loras" / "readonly.safetensors"
        shared_file.write_bytes(safetensors_bytes())
        self.write_config({"comfy_dir": str(self.comfy), "shared_model_dirs": [str(shared)]})
        scan = models_ops.scan_models()
        by_rel = {i["rel"]: i for i in scan["items"]}
        item = by_rel["loras/trash_me.safetensors"]
        shared_item = by_rel["loras/readonly.safetensors"]

        with self.assertRaises(CliError):
            models_ops.trash_models([{"id": item["id"]}])
        with self.assertRaises(CliError):
            models_ops.trash_models([{"id": item["id"]}], confirm=False)

        denied = self.FakeFacade(allowed=False)
        with self.assertRaises(CliError) as err:
            models_ops.trash_models([{"id": item["id"]}], confirm=True, facade=denied)
        self.assertEqual(err.exception.code, "forbidden")

        shared_result = models_ops.trash_models([{"id": shared_item["id"]}], confirm=True)
        self.assertEqual(shared_result["trashed"], [])
        self.assertEqual(shared_result["failed"][0]["code"], "read_only")
        self.assertTrue(shared_file.exists())

        result = models_ops.trash_models([{"id": item["id"]}], confirm=True)
        self.assertEqual(len(result["trashed"]), 1)
        self.assertEqual(result["failed"], [])
        self.assertFalse(trashable.exists())
        batch = result["batch"]
        trashed_path = config.state_dir("model_trash") / batch / "models" / "loras" / "trash_me.safetensors"
        self.assertTrue(trashed_path.is_file())
        self.assertEqual(trashed_path.read_bytes(), original_bytes)

        listing = models_ops.list_trash()
        self.assertEqual(listing["total"], 1)
        entry = listing["items"][0]
        self.assertEqual(entry["batch"], batch)
        self.assertEqual(entry["root_id"], "models")
        self.assertEqual(entry["rel"], "loras/trash_me.safetensors")
        self.assertEqual(entry["id"], result["trashed"][0]["id"])

        with self.assertRaises(CliError):
            models_ops.restore_trash(entry)
        restored = models_ops.restore_trash(entry, confirm=True)
        self.assertEqual(len(restored["restored"]), 1)
        self.assertTrue(trashable.is_file())
        self.assertEqual(trashable.read_bytes(), original_bytes)
        self.assertEqual(models_ops.list_trash()["total"], 0)

        again = models_ops.trash_models([{"root_id": "models", "rel": "loras/trash_me.safetensors"}],
                                        confirm=True)
        self.assertEqual(len(again["trashed"]), 1)
        trashable.write_bytes(b"new content")
        conflict = models_ops.restore_trash(again["trashed"][0], confirm=True)
        self.assertEqual(conflict["restored"], [])
        self.assertEqual(conflict["failed"][0]["code"], "file_exists")
        self.assertEqual(trashable.read_bytes(), b"new content")


class FakeFacade:
    def __init__(self, responses=None):
        self.responses = list(responses or [])
        self.calls = []

    def http_get_json(self, url, *, headers=None, timeout=10.0, max_bytes=2 * 1024 * 1024):
        self.calls.append({"url": url, "headers": dict(headers or {}), "timeout": timeout, "max_bytes": max_bytes})
        for matcher, responder in self.responses:
            if matcher(url):
                value = responder(url, headers) if callable(responder) else responder
                if isinstance(value, BaseException):
                    raise value
                return value
        raise CliError("http_failed", "no fake response for test")


class MarketTests(HubCase):
    def test_civitai_search_projection_and_mirror_fallback(self):
        raw = {
            "items": [{
                "id": 123,
                "name": "Model A",
                "type": "LORA",
                "nsfw": False,
                "creator": {"username": "alice", "extra": "drop"},
                "stats": {"downloadCount": 7, "thumbsUpCount": 2, "raw": {"x": 1}},
                "versions": [{
                    "id": 456,
                    "name": "v1",
                    "baseModel": "SDXL",
                    "files": [{
                        "id": 9,
                        "name": "a.safetensors",
                        "sizeKB": 1024.5,
                        "type": "Model",
                        "hashes": {"SHA256": "A" * 64, "MD5": "b" * 32},
                        "downloadUrl": "https://civitai.com/api/download/models/456",
                        "raw": "drop",
                    }],
                }],
            }],
            "metadata": {"nextCursor": "next-token"},
        }

        def responder(url, headers):
            if "civitai.com" in url:
                return CliError("http_failed", "network down")
            return raw

        facade = FakeFacade([
            (lambda u: "civitai.com" in u, responder),
            (lambda u: "civitai.red" in u, responder),
        ])
        result = models_ops.civitai_search(facade, "  flux  ", limit=10, types=["LORA", "Checkpoint"],
                                           sort="Newest", period="Month")
        self.assertEqual(len(facade.calls), 2)
        self.assertIn("civitai.com/api/v1/models", facade.calls[0]["url"])
        self.assertIn("civitai.red/api/v1/models", facade.calls[1]["url"])
        query_url = facade.calls[0]["url"]
        self.assertIn("query=flux", query_url)
        self.assertIn("limit=10", query_url)
        self.assertIn("sort=Newest", query_url)
        self.assertIn("period=Month", query_url)
        self.assertIn("types=LORA", query_url)
        self.assertIn("types=Checkpoint", query_url)
        self.assertEqual(facade.calls[0]["max_bytes"], 4 * 1024 * 1024)
        self.assertEqual(result["nextCursor"], "next-token")
        item = result["items"][0]
        self.assertEqual(set(item), {"id", "name", "type", "nsfw", "creator", "stats", "versions"})
        self.assertEqual(item["creator"], "alice")
        self.assertEqual(item["stats"], {"downloadCount": 7, "thumbsUpCount": 2})
        version = item["versions"][0]
        self.assertEqual(set(version), {"id", "name", "baseModel", "files"})
        file_row = version["files"][0]
        self.assertEqual(set(file_row), {"id", "name", "sizeKB", "type", "hashes", "downloadUrl"})
        self.assertEqual(file_row["hashes"], {"SHA256": "a" * 64})
        self.assertEqual(file_row["sizeKB"], 1024.5)

        for kwargs in (
            {"limit": 0}, {"limit": 101}, {"limit": True}, {"sort": "bad"}, {"period": "bad"},
            {"types": ["Nope"]}, {"cursor": "has space"}, {"status": "x"},
        ):
            if "status" in kwargs:
                continue
            with self.assertRaises(CliError) as err:
                models_ops.civitai_search(facade, "flux", **kwargs)
            self.assertEqual(err.exception.code, "bad_param")
        with self.assertRaises(CliError):
            models_ops.civitai_search(facade, "x" * 121)

        not_found = FakeFacade([(lambda u: True, CliError("not_found", "missing", data={"status": 404}))])
        with self.assertRaises(CliError) as err:
            models_ops.civitai_search(not_found, "flutter")
        self.assertEqual(err.exception.code, "not_found")
        self.assertEqual(len(not_found.calls), 1)

    def test_civitai_match_and_detail(self):
        version_payload = {
            "id": 456,
            "modelId": 123,
            "name": "v1",
            "baseModel": "SDXL",
            "triggerWords": ["trigger one", "trigger two"],
            "model": {"id": 123, "name": "Model A", "type": "LORA", "extra": "drop"},
            "files": [{
                "id": 9, "name": "a.safetensors", "sizeKB": 10, "type": "Model",
                "hashes": {"SHA256": "a" * 64},
                "downloadUrl": "https://civitai.com/api/download/models/456",
            }],
            "extra": "drop",
        }
        facade = FakeFacade([(lambda u: "by-hash" in u, version_payload)])
        token = "secret-token-123"
        result = models_ops.civitai_match_by_hash(facade, "A" * 64, token=token)
        self.assertTrue(result["found"])
        self.assertEqual(result["status"], 200)
        self.assertEqual(result["model"], {"id": 123, "name": "Model A", "type": "LORA"})
        self.assertEqual(result["version"]["id"], 456)
        self.assertEqual(result["version"]["modelId"], 123)
        self.assertEqual(result["version"]["triggerWords"], ["trigger one", "trigger two"])
        self.assertNotIn("extra", result["version"])
        self.assertEqual(facade.calls[0]["headers"]["Authorization"], "Bearer " + token)
        self.assertNotIn(token, facade.calls[0]["url"])
        self.assertNotIn(token, json.dumps(result, ensure_ascii=False))

        for status, code in ((404, "not_found"), (429, "rate_limited"), (401, "unauthorized"), (403, "forbidden")):
            if status == 404:
                fake = FakeFacade([(lambda u: True, CliError("not_found", "missing", data={"status": 404}))])
                res = models_ops.civitai_match_by_hash(fake, "a" * 64, token=token)
                self.assertEqual(res, {"found": False, "status": 404})
                self.assertNotIn(token, fake.calls[0]["url"])
                continue
            fake = FakeFacade([(lambda u: True, CliError(code, "error " + token))])
            with self.assertRaises(CliError) as err:
                models_ops.civitai_match_by_hash(fake, "a" * 64, token=token)
            self.assertEqual(err.exception.code, code)
            self.assertNotIn(token, err.exception.message)

        class StatusError(Exception):
            def __init__(self, status):
                self.status = status
                super().__init__("http")

        fake = FakeFacade([(lambda u: True, StatusError(404))])
        self.assertEqual(models_ops.civitai_match_by_hash(fake, "a" * 64), {"found": False, "status": 404})
        with self.assertRaises(CliError):
            models_ops.civitai_match_by_hash(facade, "not-a-sha")

        detail_payload = {
            "id": 5, "name": "Detail", "type": "Checkpoint", "nsfw": True,
            "creator": {"username": "bob"},
            "stats": {"downloadCount": 3},
            "versions": [{"id": 6, "name": "v2", "baseModel": "SD15", "files": []}],
            "extra": "drop",
        }
        detail_facade = FakeFacade([(lambda u: "/api/v1/models/5" in u, detail_payload)])
        detail = models_ops.civitai_model_detail(detail_facade, 5)
        self.assertTrue(detail["found"])
        self.assertEqual(detail["model"]["id"], 5)
        self.assertTrue(detail["model"]["nsfw"])
        self.assertEqual(detail["model"]["versions"][0]["id"], 6)
        missing_facade = FakeFacade([(lambda u: True, CliError("not_found", "missing"))])
        self.assertEqual(models_ops.civitai_model_detail(missing_facade, 5), {"found": False, "status": 404})

    def test_hf_search_files_and_resolve_url(self):
        raw = [
            {"id": "owner/repo", "downloads": 10, "likes": 2, "tags": ["a", "b"],
             "pipeline_tag": "text-to-image", "updated": "2026-01-01", "extra": "drop"},
            {"id": "bad", "downloads": 1},
        ]
        facade = FakeFacade([(lambda u: "/api/models?" in u, raw)])
        result = models_ops.hf_search(facade, "flux", limit=5, mirror=True)
        self.assertEqual(len(facade.calls), 1)
        url = facade.calls[0]["url"]
        self.assertTrue(url.startswith("https://hf-mirror.com/api/models?"))
        self.assertIn("search=flux", url)
        self.assertIn("limit=5", url)
        self.assertIn("sort=downloads", url)
        self.assertIn("direction=-1", url)
        self.assertEqual(result["items"], [{
            "id": "owner/repo", "downloads": 10, "likes": 2, "tags": ["a", "b"],
            "pipeline_tag": "text-to-image", "updated": "2026-01-01",
        }])
        with self.assertRaises(CliError):
            models_ops.hf_search(facade, "flux", mirror="yes")
        with self.assertRaises(CliError):
            models_ops.hf_search(facade, "flux", limit=0)

        tree = [
            {"type": "file", "path": "model.safetensors", "size": 100,
             "lfs": {"oid": "b" * 64, "size": 100}},
            {"type": "directory", "path": "sub", "size": 0},
            {"type": "file", "path": "../evil.bin", "size": 1},
            {"type": "file", "path": "ok/sub.bin", "size": 2},
        ]
        files_facade = FakeFacade([(lambda u: "/tree/main" in u, tree)])
        files = models_ops.hf_files(files_facade, "owner/repo")
        self.assertEqual([f["path"] for f in files["files"]], ["model.safetensors", "ok/sub.bin"])
        self.assertEqual(files["files"][0]["lfs"]["oid"], "b" * 64)
        self.assertIn("https://huggingface.co/api/models/owner/repo/tree/main", files_facade.calls[0]["url"])
        self.assertIn("recursive=true", files_facade.calls[0]["url"])
        with self.assertRaises(CliError) as err:
            models_ops.hf_files(files_facade, "no-slash")
        self.assertEqual(err.exception.code, "bad_param")
        missing = FakeFacade([(lambda u: True, CliError("not_found", "missing", data={"status": 404}))])
        with self.assertRaises(CliError) as err:
            models_ops.hf_files(missing, "owner/repo", revision="v1", mirror=True)
        self.assertEqual(err.exception.code, "not_found")
        self.assertIn("owner/repo@v1", err.exception.message)

        self.assertEqual(
            models_ops.resolve_url(True, "owner/repo", "main", "dir/model file.safetensors"),
            "https://hf-mirror.com/owner/repo/resolve/main/dir/model%20file.safetensors")
        self.assertEqual(
            models_ops.resolve_url(False, "owner/repo", "v1", "a.safetensors"),
            "https://huggingface.co/owner/repo/resolve/v1/a.safetensors")
        for bad in (("bad", "main", "a.bin"), ("o/r", "../main", "a.bin"), ("o/r", "main", "../a.bin")):
            with self.assertRaises(CliError):
                models_ops.resolve_url(False, bad[0], bad[1], bad[2])

    def test_build_download_request(self):
        token = "tok-secret"
        req = models_ops.build_download_request(
            "civitai", version_id=456, filename="model.safetensors", token=token)
        self.assertEqual(req["url"], "https://civitai.com/api/download/models/456")
        self.assertEqual(req["filename"], "model.safetensors")
        self.assertEqual(req["headers"]["Authorization"], "Bearer " + token)
        self.assertNotIn(token, req["url"])
        dv = models_ops.build_download_request(
            "civitai", download_url="https://civitai.com/api/download/models/7",
            filename="x.safetensors")
        self.assertEqual(dv["url"], "https://civitai.com/api/download/models/7")
        self.assertNotIn("headers", dv)
        for kwargs in (
            {"download_url": "https://evil.example/x", "filename": "x.safetensors"},
            {"version_id": 1, "filename": "../x.safetensors"},
            {"version_id": 0, "filename": "x.safetensors"},
            {"version_id": 1, "filename": "x.safetensors", "token": "bad token"},
        ):
            with self.assertRaises(CliError):
                models_ops.build_download_request("civitai", **kwargs)

        hf = models_ops.build_download_request(
            "hf", repo="owner/repo", path="sub/m.safetensors", revision="main", mirror=True)
        self.assertEqual(hf["url"], "https://hf-mirror.com/owner/repo/resolve/main/sub/m.safetensors")
        self.assertEqual(hf["filename"], "m.safetensors")
        direct = models_ops.build_download_request(
            "direct", url="https://example.com/a.bin", filename="a.bin")
        self.assertEqual(direct["url"], "https://example.com/a.bin")
        by_id = models_ops.build_download_request(
            "civitai", id="99", filename="id.safetensors")
        self.assertEqual(by_id["url"], "https://civitai.com/api/download/models/99")
        by_file = models_ops.build_download_request(
            "civitai", versionId=100,
            file={"id": 5, "name": "file.safetensors",
                  "downloadUrl": "https://civitai.com/api/download/models/100"})
        self.assertEqual(by_file["filename"], "file.safetensors")
        self.assertEqual(by_file["url"], "https://civitai.com/api/download/models/100")
        for args in (
            ("direct", {"url": "ftp://example.com/a.bin", "filename": "a.bin"}),
            ("direct", {"url": ("https://" + "user" + ":" + "pass" + "@example.com/a.bin"), "filename": "a.bin"}),
            ("direct", {"url": "https://example.com/a.bin", "filename": "../a.bin"}),
            ("hf", {"repo": "bad", "path": "a.bin"}),
            ("hf", {"repo": "o/r", "path": "a.bin", "token": token}),
        ):
            with self.assertRaises(CliError):
                models_ops.build_download_request(args[0], **args[1])


class DownloadOpsTests(HubCase):
    class EnqueueCtx:
        def __init__(self):
            self.calls = []

        def enqueue_download(self, url, target_dir, filename, **kwargs):
            self.calls.append({"url": url, "target_dir": target_dir, "filename": filename, **kwargs})
            return {"id": "job1", "url": url, "target_dir": target_dir, "filename": filename,
                    "status": "queued", "_headers": kwargs.get("headers"),
                    "headers": kwargs.get("headers")}

    def test_enqueue_download_validation_and_token_redaction(self):
        ctx = self.EnqueueCtx()
        job = models_ops.enqueue_download(
            ctx, provider="civitai", url="https://civitai.com/api/download/models/9",
            filename="m.safetensors", category="loras", confirm=True,
            headers={"Authorization": "Bearer super-secret"})
        self.assertEqual(len(ctx.calls), 1)
        call = ctx.calls[0]
        self.assertEqual(Path(call["target_dir"]), (self.models / "loras").resolve())
        self.assertEqual(call["headers"], {"Authorization": "Bearer super-secret"})
        self.assertNotIn("super-secret", json.dumps(job, ensure_ascii=False))
        self.assertNotIn("_headers", job)
        with self.assertRaises(CliError) as err:
            models_ops.enqueue_download(
                ctx, provider="civitai", url="https://civitai.com/api/download/models/9",
                filename="m.safetensors", category="loras", confirm=False)
        self.assertEqual(err.exception.code, "bad_param")

        cases = [
            dict(provider="civitai", url="https://civitai.com/api/download/models/9",
                 filename="m.safetensors", category="unknown", confirm=True),
            dict(provider="civitai", url="https://civitai.com/api/download/models/9",
                 filename="../m.safetensors", category="loras", confirm=True),
            dict(provider="civitai", url="https://evil.example/api/download/models/9",
                 filename="m.safetensors", category="loras", confirm=True),
            dict(provider="hf", url="https://huggingface.co/o/r/resolve/main/m.bin",
                 filename="m.bin", category="loras", confirm=True,
                 headers={"Authorization": "Bearer nope"}),
            dict(provider="civitai", url="https://civitai.com/api/download/models/9",
                 filename="m.safetensors", category="loras", confirm=True,
                 target_dir=str(self.base / "outside")),
            dict(provider="civitai", url="https://civitai.com/api/download/models/9",
                 filename="m.safetensors", category="loras", confirm=True,
                 headers={"Authorization": "Bearer bad\r\nvalue"}),
            dict(provider="civitai", url="https://civitai.com/api/download/models/9",
                 filename="m.safetensors", category="loras", confirm=True,
                 expected_sha256="not-a-sha"),
            dict(provider="civitai", url=("https://" + "user" + ":" + "pass" + "@civitai.com/api/download/models/9"),
                 filename="m.safetensors", category="loras", confirm=True),
        ]
        for kwargs in cases:
            with self.assertRaises(CliError):
                models_ops.enqueue_download(ctx, **kwargs)
        self.assertEqual(len(ctx.calls), 1)

        # 合法直链走宿主 downloads.enqueue 的路径：patch _run 保持离线
        with patch.object(downloads, "_run", lambda job_id: None):
            downloads.reset_for_tests()
            job2 = models_ops.enqueue_download(
                None, provider="direct", url="https://example.com/m.safetensors",
                filename="m.safetensors", category="checkpoints", confirm=True)
            self.assertEqual(job2["filename"], "m.safetensors")
            self.assertTrue(job2["id"])
            rows = downloads.list_downloads(include_finished=True)
            self.assertTrue(any(row["id"] == job2["id"] for row in rows))
            downloads.reset_for_tests()


class FakeSettings:
    def __init__(self, values=None):
        self.values = dict(values or {})

    def get(self, key, default=None):
        return self.values.get(key, default)

    def get_all(self):
        return dict(self.values)


class FakeCtx:
    def __init__(self, *, role="admin", loopback=True, facade=None, settings=None):
        self.plugin_id = "model_hub"
        self.root = PLUGIN_DIR
        self.role = role
        self.loopback = loopback
        self.facade = facade if facade is not None else FakeFacade()
        self.settings = FakeSettings(settings or {})
        self.routes = {}
        self.panels = []
        self.statics = []
        self.capabilities = {}
        self.services = {}
        self.events = []
        self.tasks = []
        self.enqueued = []

    def register_route(self, method, path, handler):
        self.routes[(method, path)] = handler

    def register_static(self, prefix, subdir="static"):
        self.statics.append((prefix, subdir))

    def register_panel(self, panel):
        self.panels.append(panel)

    def register_capability(self, name, handler, **kwargs):
        self.capabilities[name] = {"handler": handler, **kwargs}

    def provide_service(self, name, provider):
        self.services[name] = provider

    def emit(self, event, payload=None):
        self.events.append((event, payload))
        return 0

    def run_task(self, title, fn, *, subtitle="", cancellable=True, meta=None):
        task = {"id": "task-" + str(len(self.tasks) + 1), "title": title, "subtitle": subtitle,
                "status": "queued", "plugin": "model_hub", "cancellable": cancellable,
                "meta": meta or {}, "result": None}
        self.tasks.append({"task": task, "fn": fn})
        return task

    def current_role(self):
        return self.role

    def is_loopback(self):
        return self.loopback

    def enqueue_download(self, url, target_dir, filename, **kwargs):
        self.enqueued.append({"url": url, "target_dir": target_dir, "filename": filename, **kwargs})
        return {"id": "dl-1", "url": url, "target_dir": target_dir, "filename": filename,
                "status": "queued", "_headers": kwargs.get("headers"),
                "headers": kwargs.get("headers")}


class FakeHandle:
    def __init__(self):
        self.details = []
        self.progress = []

    def check_cancel(self):
        return None

    def update(self, *, detail=None, progress=None):
        if detail is not None:
            self.details.append(detail)
        if progress is not None:
            self.progress.append(progress)


class PluginTests(HubCase):
    @classmethod
    def setUpClass(cls):
        cls.module = load_plugin_module()

    def make_ctx(self, **kwargs):
        ctx = FakeCtx(**kwargs)
        self.module.setup(ctx)
        return ctx

    def test_manifest_and_registration(self):
        manifest = json.loads((PLUGIN_DIR / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["id"], "model_hub")
        self.assertEqual(manifest["name"], "模型库")
        self.assertEqual(manifest["version"], "1.0.0")
        self.assertEqual(manifest["api"], 2)
        self.assertEqual(manifest["min_framework_version"], "0.21.8")
        self.assertEqual(manifest["group"], "extension")
        perms = permissions.validate_permissions(manifest["permissions"])
        self.assertEqual(set(perms["fs"]), {"read", "write"})
        self.assertEqual(set(perms["http"]), {
            "https://civitai.com", "https://civitai.red",
            "https://huggingface.co", "https://hf-mirror.com",
        })
        self.assertTrue(perms["storage"])
        self.assertTrue(perms["system"])
        schema = plugin_settings.validate_schema(manifest["settings"])
        self.assertGreaterEqual(len(schema), 3)
        by_id = {item["id"]: item for item in schema}
        self.assertEqual(by_id["default_category"]["type"], "select")
        self.assertEqual(by_id["default_category"]["default"], "checkpoints")
        self.assertEqual(by_id["hf_mirror"]["type"], "boolean")
        self.assertTrue(by_id["hf_mirror"]["default"])

        ctx = self.make_ctx()
        self.assertEqual(ctx.panels, [{"id": "model_hub", "title": "模型库", "icon": "📦", "order": 26}])
        self.assertEqual(ctx.statics, [("/plugin/model_hub", "static")])
        self.assertTrue(all(path.startswith("/api/model_hub/") for _m, path in ctx.routes))
        expected_routes = {
            ("GET", "/api/model_hub/models"), ("POST", "/api/model_hub/hash"),
            ("POST", "/api/model_hub/duplicates"), ("POST", "/api/model_hub/organize"),
            ("POST", "/api/model_hub/trash"), ("GET", "/api/model_hub/roots"),
            ("POST", "/api/model_hub/roots"), ("GET", "/api/model_hub/market/civitai"),
            ("GET", "/api/model_hub/market/civitai/match"),
            ("POST", "/api/model_hub/market/civitai/match"),
            ("GET", "/api/model_hub/market/hf"), ("GET", "/api/model_hub/market/hf/files"),
            ("POST", "/api/model_hub/download"), ("GET", "/api/model_hub/downloads"),
            ("POST", "/api/model_hub/downloads/action"),
        }
        self.assertTrue(expected_routes <= set(ctx.routes))
        for key in expected_routes:
            self.assertTrue(getattr(ctx.routes[key], "local_browser_only", False), key)
        self.assertEqual(set(ctx.capabilities), {"models.scan", "models.match", "models.download"})
        scan_cap = ctx.capabilities["models.scan"]
        self.assertEqual((scan_cap["kind"], scan_cap["scope"], scan_cap["admin_only"]),
                         ("inventory", "local", True))
        download_cap = ctx.capabilities["models.download"]
        self.assertEqual((download_cap["kind"], download_cap["scope"], download_cap["admin_only"]),
                         ("action", "local", True))
        self.assertIn("model.library", ctx.services)
        self.assertEqual(ctx.services["model.library"]["version"], 1)
        self.assertIn("scan", ctx.services["model.library"])

    def test_static_page_csp_and_no_inline_script(self):
        html = (PLUGIN_DIR / "static" / "index.html").read_text(encoding="utf-8")
        self.assertIn("Content-Security-Policy", html)
        self.assertIn("script-src 'self'", html)
        self.assertIn("style-src 'self' 'unsafe-inline'", html)
        self.assertIn("default-src 'none'", html)
        self.assertIn('src="./app.js"', html)
        self.assertNotRegex(html, r"<script(?![^>]*\bsrc=)[^>]*>")
        js = (PLUGIN_DIR / "static" / "app.js").read_text(encoding="utf-8")
        self.assertIn("(() => {", js)
        self.assertNotIn(".innerHTML", js)
        self.assertNotIn("parent.document", js)
        self.assertIn("fetch(", js)

    def test_route_authorization_and_models_route(self):
        self.put_model("checkpoints/a.safetensors")
        shared = self.base / "shared_models"
        (shared / "loras").mkdir(parents=True)
        (shared / "loras" / "s.safetensors").write_bytes(safetensors_bytes())
        self.write_config({"comfy_dir": str(self.comfy), "shared_model_dirs": [str(shared)]})

        viewer = self.make_ctx(role="viewer")
        with self.assertRaises(CliError) as err:
            viewer.routes[("GET", "/api/model_hub/models")]({})
        self.assertEqual(err.exception.code, "forbidden")

        remote = self.make_ctx(role="admin", loopback=False)
        with self.assertRaises(CliError) as err:
            remote.routes[("POST", "/api/model_hub/organize")]({}, {"items": [], "target_subdir": "x", "confirm": True})
        self.assertEqual(err.exception.code, "forbidden")

        ctx = self.make_ctx(settings={"auto_union_roots": False, "default_category": "loras", "hf_mirror": False})
        data = ctx.routes[("GET", "/api/model_hub/models")]({"q": ["a.safetensors"], "shared": ["1"]})
        self.assertEqual([i["name"] for i in data["items"]], ["a.safetensors"])
        no_shared = ctx.routes[("GET", "/api/model_hub/models")]({})
        self.assertFalse(any(i["shared"] for i in no_shared["items"]))
        roots = ctx.routes[("GET", "/api/model_hub/roots")]({})
        self.assertTrue(any(r["id"] == "models" for r in roots["roots"]))
        self.assertEqual(roots["settings"]["default_category"], "loras")
        self.assertIn("models_root", roots)

    def test_task_routes_hash_and_duplicates(self):
        a = self.put("loras/a.safetensors", safetensors_bytes(payload=b"dup"))
        b = self.put("loras/b.safetensors", safetensors_bytes(payload=b"dup"))
        ctx = self.make_ctx()
        task = ctx.routes[("POST", "/api/model_hub/hash")]({}, {"ids": []})
        self.assertEqual(task["id"], "task-1")
        self.assertEqual(ctx.tasks[0]["task"]["meta"]["kind"], "hash")
        with self.assertRaises(CliError):
            ctx.routes[("POST", "/api/model_hub/hash")]({}, {"ids": "nope"})
        with self.assertRaises(CliError):
            ctx.routes[("POST", "/api/model_hub/hash")]({}, {"other": 1})
        scan = ctx.routes[("GET", "/api/model_hub/models")]({})
        ids = [item["id"] for item in scan["items"]]
        ctx.tasks.clear()
        task2 = ctx.routes[("POST", "/api/model_hub/hash")]({}, {"ids": ids})
        self.assertEqual(task2["id"], "task-1")
        handle = FakeHandle()
        result = ctx.tasks[0]["fn"](handle)
        self.assertEqual(result["count"], 2)
        self.assertEqual(result["hashes"][ids[0]], hashlib.sha256(a.read_bytes()).hexdigest())

        dup_task = ctx.routes[("POST", "/api/model_hub/duplicates")]({}, {})
        self.assertEqual(dup_task["meta"]["kind"], "duplicates")
        with self.assertRaises(CliError):
            ctx.routes[("POST", "/api/model_hub/duplicates")]({}, {"x": 1})
        dup_result = ctx.tasks[-1]["fn"](FakeHandle())
        self.assertEqual(dup_result["group_count"], 1)
        self.assertEqual(len(dup_result["groups"][0]["ids"]), 2)

    def test_organize_trash_roots_routes(self):
        path = self.put_model("loras/move.safetensors")
        scan = models_ops.scan_models()
        item = scan["items"][0]
        ctx = self.make_ctx()
        with self.assertRaises(CliError):
            ctx.routes[("POST", "/api/model_hub/organize")](
                {}, {"items": [{"id": item["id"]}], "target_subdir": "sorted", "confirm": False})
        result = ctx.routes[("POST", "/api/model_hub/organize")](
            {}, {"items": [{"id": item["id"]}], "target_subdir": "sorted", "confirm": True})
        self.assertEqual(len(result["moved"]), 1)
        self.assertFalse(path.exists())
        self.assertTrue((self.models / "sorted" / "move.safetensors").is_file())
        self.assertEqual(ctx.events[-1][0], "model_hub:changed")
        self.assertEqual(ctx.events[-1][1]["reason"], "organize")

        moved_item = models_ops.scan_models()["items"][0]
        with self.assertRaises(CliError):
            ctx.routes[("POST", "/api/model_hub/trash")]({}, {"items": [{"id": moved_item["id"]}], "confirm": False})
        trashed = ctx.routes[("POST", "/api/model_hub/trash")](
            {}, {"items": [{"id": moved_item["id"]}], "confirm": True})
        self.assertEqual(len(trashed["trashed"]), 1)
        self.assertEqual(ctx.events[-1][1]["reason"], "trash")
        self.assertFalse((self.models / "sorted" / "move.safetensors").exists())

        new_shared = self.base / "shared_two"
        new_shared.mkdir()
        with self.assertRaises(CliError):
            ctx.routes[("POST", "/api/model_hub/roots")]({}, {"dirs": [str(new_shared)], "scope": "global"})
        saved = ctx.routes[("POST", "/api/model_hub/roots")](
            {}, {"dirs": [str(new_shared)], "scope": "global", "confirm": True})
        self.assertEqual(saved["scope"], "global")
        self.assertTrue(any(Path(r["resolved"]) == new_shared.resolve()
                            for r in instances.shared_model_dirs()))
        self.assertEqual(ctx.events[-1][1]["reason"], "roots")

    def test_market_routes_and_download_token_not_echoed(self):
        version_payload = {
            "id": 456, "modelId": 123, "name": "v1", "baseModel": "SDXL",
            "triggerWords": ["w1"], "model": {"id": 123, "name": "M", "type": "LORA"},
            "files": [{"id": 1, "name": "m.safetensors", "sizeKB": 1, "type": "Model",
                       "hashes": {"SHA256": "a" * 64}}],
        }
        responses = [
            (lambda u: "/api/v1/models?" in u, {"items": [{"id": 1, "name": "M", "type": "LORA",
                                                            "versions": []}], "metadata": {}}),
            (lambda u: "by-hash" in u, version_payload),
            (lambda u: "/api/models?" in u, [{"id": "o/r", "downloads": 1, "likes": 1,
                                              "tags": [], "pipeline_tag": "", "updated": ""}]),
            (lambda u: "/tree/main" in u, [{"type": "file", "path": "m.bin", "size": 3}]),
        ]
        ctx = self.make_ctx(facade=FakeFacade(responses), settings={"hf_mirror": True})
        search = ctx.routes[("GET", "/api/model_hub/market/civitai")](
            {"q": ["model"], "limit": ["5"], "types": ["LORA", "Checkpoint"], "sort": ["Newest"]})
        self.assertEqual(len(search["items"]), 1)
        self.assertIn("types=LORA", ctx.facade.calls[0]["url"])
        self.assertIn("types=Checkpoint", ctx.facade.calls[0]["url"])
        token = "super-secret-token"
        match_post = ctx.routes[("POST", "/api/model_hub/market/civitai/match")](
            {}, {"sha256": "A" * 64, "token": token})
        self.assertTrue(match_post["found"])
        self.assertNotIn(token, json.dumps(match_post, ensure_ascii=False))
        self.assertEqual(ctx.facade.calls[-1]["headers"]["Authorization"], "Bearer " + token)
        match_get = ctx.routes[("GET", "/api/model_hub/market/civitai/match")]({"sha256": ["a" * 64]})
        self.assertTrue(match_get["found"])
        scan = models_ops.scan_models()
        self.put_model("checkpoints/x.safetensors")
        scan = models_ops.scan_models()
        local_id = next(i["id"] for i in scan["items"] if i["name"] == "x.safetensors")
        match_by_id = ctx.routes[("GET", "/api/model_hub/market/civitai/match")]({"id": [local_id]})
        self.assertTrue(match_by_id["found"])
        self.assertEqual(len(match_by_id["sha256"]), 64)

        hf = ctx.routes[("GET", "/api/model_hub/market/hf")]({"q": ["flux"]})
        self.assertEqual(hf["items"][0]["id"], "o/r")
        self.assertIn("hf-mirror.com", ctx.facade.calls[-1]["url"])
        hf_files = ctx.routes[("GET", "/api/model_hub/market/hf/files")](
            {"repo": ["o/r"], "revision": ["main"]})
        self.assertEqual(hf_files["files"][0]["path"], "m.bin")

        with self.assertRaises(CliError):
            ctx.routes[("POST", "/api/model_hub/download")](
                {}, {"provider": "civitai", "version_id": 456, "filename": "m.safetensors",
                     "category": "loras", "confirm": False})
        with self.assertRaises(CliError):
            ctx.routes[("POST", "/api/model_hub/download")](
                {}, {"provider": "civitai", "version_id": 456, "filename": "m.safetensors",
                     "category": "loras", "confirm": True, "token": token, "extra": 1})
        with self.assertRaises(CliError):
            ctx.routes[("POST", "/api/model_hub/download")](
                {}, {"provider": "hf", "repo": "o/r", "path": "m.bin", "filename": "m.bin",
                     "category": "loras", "confirm": True, "token": token})
        job = ctx.routes[("POST", "/api/model_hub/download")](
            {}, {"provider": "civitai", "version_id": 456, "filename": "m.safetensors",
                 "category": "loras", "confirm": True, "token": token})
        self.assertEqual(job["id"], "dl-1")
        self.assertNotIn(token, json.dumps(job, ensure_ascii=False))
        self.assertEqual(ctx.enqueued[-1]["headers"]["Authorization"], "Bearer " + token)
        self.assertEqual(Path(ctx.enqueued[-1]["target_dir"]), (self.models / "loras").resolve())
        self.assertEqual(ctx.events[-1][0], "model_hub:changed")
        self.assertEqual(ctx.events[-1][1]["reason"], "download_enqueued")

        hf_job = ctx.routes[("POST", "/api/model_hub/download")](
            {}, {"provider": "hf", "repo": "o/r", "path": "dir/m.bin", "revision": "main",
                 "mirror": True, "filename": "m.bin", "category": "checkpoints", "confirm": True})
        self.assertEqual(ctx.enqueued[-1]["url"],
                         "https://hf-mirror.com/o/r/resolve/main/dir/m.bin")
        self.assertEqual(hf_job["id"], "dl-1")
        rel_job = ctx.routes[("POST", "/api/model_hub/download")](
            {}, {"provider": "hf", "repo": "o/r", "path": "m.bin", "mirror": True,
                 "filename": "m.bin", "target_rel": "loras/sdxl", "confirm": True})
        self.assertEqual(rel_job["id"], "dl-1")
        self.assertEqual(Path(ctx.enqueued[-1]["target_dir"]),
                         (self.models / "loras" / "sdxl").resolve())
        with self.assertRaises(CliError):
            ctx.routes[("POST", "/api/model_hub/download")](
                {}, {"provider": "hf", "repo": "o/r", "path": "m.bin", "filename": "m.bin",
                     "target_rel": "unknown_cat/sub", "confirm": True})

    def test_downloads_routes_and_capabilities(self):
        ctx = self.make_ctx()
        with patch.object(downloads, "list_downloads", return_value=[{"id": "j1", "status": "done"}]) as lister:
            data = ctx.routes[("GET", "/api/model_hub/downloads")]({"include_done": ["0"], "limit": ["5"]})
        self.assertEqual(data["downloads"][0]["id"], "j1")
        lister.assert_called_once_with(include_finished=False, limit=5)

        with patch.object(downloads, "pause", return_value={"id": "j1", "status": "paused"}) as pauser:
            res = ctx.routes[("POST", "/api/model_hub/downloads/action")]({}, {"action": "pause", "id": "j1"})
        self.assertEqual(res["status"], "paused")
        pauser.assert_called_once_with("j1")
        with self.assertRaises(CliError):
            ctx.routes[("POST", "/api/model_hub/downloads/action")]({}, {"action": "clear", "confirm": False})
        with patch.object(downloads, "clear_finished", return_value={"removed": 2}) as clearer:
            res = ctx.routes[("POST", "/api/model_hub/downloads/action")]({}, {"action": "clear", "confirm": True})
        self.assertEqual(res, {"removed": 2})
        clearer.assert_called_once_with()

        self.put_model("checkpoints/a.safetensors")
        scan_cap = ctx.capabilities["models.scan"]["handler"]({"shared": False})
        self.assertEqual(scan_cap["total"], 1)
        with self.assertRaises(CliError):
            ctx.capabilities["models.scan"]["handler"]({"extra": 1})
        facade = FakeFacade([(lambda u: "by-hash" in u, {
            "id": 2, "modelId": 1, "name": "v", "baseModel": "SD", "triggerWords": [],
            "model": {"id": 1, "name": "M", "type": "LORA"}, "files": []})])
        ctx.facade = facade
        matched = ctx.capabilities["models.match"]["handler"]({"sha256": "a" * 64})
        self.assertTrue(matched["found"])
        with self.assertRaises(CliError):
            ctx.capabilities["models.download"]["handler"]({
                "provider": "civitai", "version_id": 2, "filename": "x.safetensors",
                "category": "loras", "confirm": False})
        job = ctx.capabilities["models.download"]["handler"]({
            "provider": "civitai", "version_id": 2, "filename": "x.safetensors",
            "category": "loras", "confirm": True})
        self.assertEqual(job["id"], "dl-1")

    def test_service_provider(self):
        ctx = self.make_ctx()
        service = ctx.services["model.library"]
        self.put_model("checkpoints/a.safetensors")
        scanned = service["scan"]({"shared": False})
        self.assertEqual(scanned["total"], 1)
        roots = service["roots"]()
        self.assertTrue(any(r["id"] == "models" for r in roots))
        hashes = service["hash"]({"ids": [scanned["items"][0]["id"]]})
        self.assertEqual(len(hashes), 1)
        dups = service["duplicates"]()
        self.assertIn("groups", dups)


if __name__ == "__main__":
    unittest.main()
