"""构图预演（previz）插件：目录/校验/存储/路由/参考库/无头/CLI/能力测试（合成 fixture）。"""
from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.request
from http.client import HTTPConnection
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "py"), str(ROOT / "web"), str(ROOT / "plugins"), str(ROOT / "tools")]

TEMP = tempfile.TemporaryDirectory(dir=ROOT / "tests", prefix="previz-")
unittest.addModuleCleanup(TEMP.cleanup)
BASE = Path(TEMP.name)
STATE_HOME = BASE / "state"
STATE_HOME.mkdir()
for _k in list(os.environ):
    if _k.upper().startswith(("AGENT_BRIDGE_", "INTAKE_", "EXTRACTOR_", "TAG_LIBRARY_", "COMFY", "PREVIZ_")):
        del os.environ[_k]
os.environ.update(AGENT_BRIDGE_HOME=str(STATE_HOME), AGENT_BRIDGE_ROOT=str(ROOT),
                  HOME=str(BASE / "userhome"), USERPROFILE=str(BASE / "userhome"))
(STATE_HOME / "config.json").write_text('{"local_auto_login":false}', encoding="utf-8")

from agentbridge import plugins  # noqa: E402
from agentbridge.output import CliError  # noqa: E402
import server  # noqa: E402

CONTEXTS = {c.plugin_id: c for c in plugins.discover()}
CTX = CONTEXTS["previz"]
from agentbridge_plugin_previz.previz_core import checks, cdp, headless, schema  # noqa: E402
from agentbridge_plugin_previz.previz_core.errors import PrevizError, respond_data  # noqa: E402
from agentbridge_plugin_previz.previz_core.service import PrevizService  # noqa: E402
from agentbridge_plugin_previz.previz_core.store import PrevizStore  # noqa: E402
STATE_ROOT = STATE_HOME / ".state" / "previz"
PREVIZ_ROUTES = {(m, p): h for m, p, h in plugins.all_routes() if p.startswith("/api/previz/v1/")}


def call(method, path, q=None, body=None, role="admin", remote="127.0.0.1"):
    with plugins.request_context(role, remote):
        return PREVIZ_ROUTES[(method, "/api/previz/v1/" + path)](q or {}, body if body is not None else {})


def body_of(resp):
    status, headers, raw = resp
    return status, json.loads(raw.decode("utf-8"))


class Base(unittest.TestCase):
    def setUp(self):
        shutil.rmtree(STATE_ROOT, ignore_errors=True)
        self.svc = PrevizService(CTX)
        self.tmp = tempfile.TemporaryDirectory(dir=BASE, prefix="t-")
        self.addCleanup(self.tmp.cleanup)
        self.tmp_path = Path(self.tmp.name)


class CatalogSchemaTests(Base):
    def test_catalog_counts_and_view_values(self):
        cat = self.svc.catalog()
        self.assertEqual((len(cat["projections"]), len(cat["poses"]["legacy"]), len(cat["poses"]["library"]),
                          len(cat["views"]["items"]), len(cat["scenes"]["items"]), len(cat["modules"])),
                         (27, 9, 32, 21, 5, 1))
        self.assertTrue(all(p.get("cue") for p in cat["projections"]))
        views = {v["id"]: v for v in cat["views"]["items"]}
        self.assertEqual(views["rooftop170"]["patch"]["pitch"], -48)
        self.assertEqual(views["pannini_wide"]["name"], "帕尼尼大广角建筑低机位")
        self.assertEqual(views["4pt"]["patch"], {"projA": "cyl_h", "fov": 155, "yaw": 20, "pitch": 0, "blendEnabled": False})
        self.assertEqual(views["front"]["toast"], "已切换视角：正面")
        self.assertNotIn("root", json.dumps(self.svc.status()))
        status = self.svc.status()
        self.assertEqual(status["headless"]["family"] in ("chromium", "edge"), True)

    def test_validate_scene_rules(self):
        sample = json.loads((ROOT / "plugins/previz/data/sample_spec.json").read_text(encoding="utf-8"))
        res = self.svc.validate("scene", sample)
        self.assertEqual(len(res["normalized"]["objects"]), 3)
        # project-only field warning ignored in scene
        res2 = self.svc.validate("scene", {"objects": [], "colors": {"x": "#ff0000"}, "mossRes": "1280x1280"})
        self.assertNotIn("colors", res2["normalized"])
        self.assertIn("ignored_project_field:colors", res2["warnings"])
        cases = [
            ({"projA": "nope"}, "bad_param"),
            ({"width": 16, "height": 16}, None),
            ({"projA": "rect_1pt", "fov": 300}, "bad_param"),
            ({"objects": [{"type": "human", "pose": "unknown_pose"}]}, "bad_param"),
            ({"objects": [{"type": "human", "pose": "SIT"}, {"type": "human", "pose": "hips"}]}, None),
            ({"objects": [{"id": "a"}, {"id": "a"}]}, "bad_param"),
            ({"objects": [{"type": "box", "name": "A", "stackOn": "A"}]}, "bad_param"),
            ({"objects": [{"type": "box", "name": "A", "stackOn": "B"}, {"type": "box", "name": "B", "stackOn": "A"}]}, "bad_param"),
            ({"objects": [{"type": "box", "name": "A", "stackOn": "Missing"}]}, "bad_param"),
            ({"objects": [{"type": "human", "joints": {"badJoint": 1}}]}, "bad_param"),
            ({"objects": [{"type": "box", "x": True}]}, "bad_param"),
            ({"objects": [{"type": "box"} for _ in range(129)]}, "too_large"),
            ({"layout2dBoxes": [{"kind": "text_title", "layer": "front", "label": "T", "nx1": 0, "ny1": 0, "nx2": .1, "ny2": .1} for _ in range(65)], "width": 16, "height": 16}, "too_large"),
            ({"layout2dBoxes": [{"kind": "text_title", "layer": "front", "label": "T", "nx1": .2, "ny1": .1, "nx2": .8, "ny2": .5, "text": "hello"}]}, None),
        ]
        for payload, code in cases:
            with self.subTest(payload=payload):
                if code is None:
                    self.svc.validate("scene", payload)
                else:
                    with self.assertRaises(PrevizError) as err:
                        self.svc.validate("scene", payload)
                    self.assertEqual(err.exception.code, code)
        # scene keeps missing object fields absent; light aliases; layout text
        norm = self.svc.validate("scene", {
            "light": {"clockDeg": 30, "elevation_deg": 44, "colorTemp": "amber_dusk"}, "lightElevDeg": 20,
            "objects": [{"type": "human", "name": "H", "pose": "lib_sit"}, {"type": "box", "name": "B", "snapGround": True}],
        })["normalized"]
        self.assertEqual(norm["light"]["elevDeg"], 44)
        self.assertEqual(norm["light"]["color_temp"], "amber_dusk")
        self.assertNotIn("x", norm["objects"][1])
        self.assertTrue(norm["objects"][1]["snapGround"])

    def test_project_v3_mapping_and_v4_roundtrip(self):
        v3 = {
            "version": 3, "projA": "rect_2pt", "fov": 70, "mossRes": "1280x1280",
            "colors": {"x": "#ff0000"}, "show": {"thirds": True},
            "lightClockDeg": 45, "lightElevDeg": 33,
            "sceneObjects": [{"id": "obj_1", "type": "human", "name": "H", "pose": "stand", "hipDropOverride": -0.42,
                              "poseLabel": "x", "joints": {"lArm": 0, "lArmPitch": 0},
                              "_stackOn": "Base"}, {"id": "obj_2", "type": "box", "name": "Base", "x": 1, "y": 0, "z": 0}],
            "sphereStrokes": [{"color": "#ffffff", "width": 2, "points": [{"x": 1, "y": 0, "z": 0}, {"x": 0, "y": 1, "z": 0}]}],
        }
        res = self.svc.validate("project", v3)
        p = res["normalized"]
        self.assertEqual((p["schema_version"], p["name"]), (4, "导入工程"))
        self.assertEqual(p["scene"]["colors"], {"x": "#ff0000"})
        self.assertTrue(p["scene"]["show"]["thirds"])
        self.assertEqual(p["scene"]["mossRes"], "1280x1280")
        self.assertEqual(p["scene"]["objects"][0]["id"], "obj_1")
        self.assertEqual(p["scene"]["objects"][0]["hipDropOverride"], -0.42)
        self.assertEqual(p["scene"]["objects"][0]["stackOn"], "Base")
        self.assertNotIn("_stackOn", p["scene"]["objects"][0])
        self.assertEqual(p["scene"]["objects"][0]["joints"]["lArm"], 0)
        self.assertEqual(len(p["scene"]["sphereStrokes"]), 1)
        with self.assertRaises(PrevizError) as err:
            self.svc.validate("project", {"schema_version": 4, "name": "x", "scene": {"colors": {"x": "#12345"}}})
        self.assertEqual(err.exception.code, "bad_param")
        self.svc.validate("scene", {"width": 4096, "height": 4096})

    def test_b2_m2_m3_regressions(self):
        # M2 pack non-scalar ids -> bad_param (not TypeError/500)
        for field in ("poses", "views", "scenes"):
            pack = {"format": "previz-pack/1", field: [{"id": [], "name": "x", "cat": "custom"}]}
            with self.assertRaises(PrevizError) as err:
                self.svc.validate("pack", pack)
            self.assertEqual(err.exception.code, "bad_param")
        # M3 project customPoses duplicate / builtin conflicts
        for cps in ([{"id": "stand", "name": "x", "cat": "custom"}],
                    [{"id": "lib_stand", "name": "x", "cat": "custom"}],
                    [{"id": "custom_a1", "name": "a", "cat": "custom"}, {"id": "custom_a1", "name": "b", "cat": "custom"}]):
            with self.assertRaises(PrevizError) as err:
                self.svc.validate("project", {"schema_version": 4, "name": "p", "scene": {"customPoses": cps}})
            self.assertIn(err.exception.code, ("conflict", "bad_param"))
        # L1 layout unknown field / duplicate id / empty selectedIndex / lookAt ref warning
        with self.assertRaises(PrevizError):
            self.svc.validate("scene", {"layout2dBoxes": [{"kind": "text_title", "layer": "front", "label": "x", "nx1": 0, "ny1": 0, "nx2": .2, "ny2": .2, "bad": 1}]})
        with self.assertRaises(PrevizError):
            self.svc.validate("scene", {"layout2dBoxes": [
                {"id": "same", "kind": "text_title", "layer": "front", "label": "x", "nx1": 0, "ny1": 0, "nx2": .2, "ny2": .2},
                {"id": "same", "kind": "text_title", "layer": "front", "label": "y", "nx1": 0, "ny1": 0, "nx2": .2, "ny2": .2}]})
        with self.assertRaises(PrevizError):
            self.svc.validate("pack", {"format": "previz-pack/1", "scenes": [{"id": "sc1", "name": "s", "objects": [], "selectedIndex": 0}]})
        res = self.svc.validate("scene", {"objects": [{"type": "box", "name": "A"}], "lookAt": "Missing:head"})
        self.assertIn("look_at_reference_not_found", res["warnings"])
        with self.assertRaises(PrevizError):
            self.svc.validate("scene", {"lookAt": [1, 2, 3, 4]})

    def test_pack_validation_and_library_file(self):
        lib = {"schema_version": 1, "categories": {"poses": [{"id": "dance", "name": "舞蹈"}], "views": []},
               "poses": [{"id": "custom_a1", "name": "甲", "cat": "custom", "tag": "", "hipDrop": 0, "j": {}}],
               "views": [], "scenes": []}
        norm = schema.validate_library_data(lib, self.svc.builtin)
        self.assertEqual(norm["categories"]["poses"][0]["id"], "dance")
        bad_lib = json.loads(json.dumps(lib))
        bad_lib["poses"][0]["id"] = "lib_stand"
        with self.assertRaises(PrevizError) as err:
            schema.validate_library_data(bad_lib, self.svc.builtin)
        self.assertEqual(err.exception.code, "storage_error")
        pack = {"format": "previz-pack/1", "name": "p",
                "categories": {"poses": [{"id": "dance2", "name": "舞2"}], "views": []},
                "poses": [{"id": "pack_pose", "name": "包姿势", "cat": "dance2", "tag": "", "hipDrop": 0, "j": {}}],
                "views": [{"id": "pack_view", "name": "包视角", "cat": "custom", "patch": {"projA": "rect_1pt", "fov": 80}}],
                "scenes": [{"id": "pack_scene", "name": "包场景", "objects": [{"type": "human", "name": "A", "pose": "pack_pose"}]}]}
        p = schema.validate_pack(pack, self.svc.builtin, norm)
        self.assertEqual(p["poses"][0]["id"], "pack_pose")
        for bad in [
            {**pack, "format": "x"},
            {**pack, "poses": [pack["poses"][0], pack["poses"][0]]},
            {**pack, "poses": [{**pack["poses"][0], "id": "lib_stand"}]},
            {**pack, "categories": {"poses": [{"id": "custom", "name": "改名"}], "views": []}},
            {**pack, "views": [{**pack["views"][0], "patch": {"unknown": 1}}]},
            {**pack, "views": [{**pack["views"][0], "patch": {"projA": "rect_1pt", "fov": 300}}]},
        ]:
            with self.assertRaises(PrevizError):
                schema.validate_pack(bad, self.svc.builtin, norm)
        # 2 MiB pack limit enforced by HTTP/service serialization layer; schema entry limits
        with self.assertRaises(PrevizError):
            schema.validate_pack({**pack, "poses": [dict(pack["poses"][0], id=f"p{i}") for i in range(201)]}, self.svc.builtin, norm)


class StoreServiceTests(Base):
    def test_projects_crud_and_storage_failure(self):
        scene = self.svc.validate("project", {"objects": [{"type": "box", "name": "B", "x": 0}]})["normalized"]["scene"]
        res = self.svc.projects_save({"name": "工程一", "scene": scene})
        pid = res["id"]
        self.assertRegex(pid, r"^p_[0-9a-f]{12}$")
        got = self.svc.projects_get(pid)
        self.assertEqual(got["name"], "工程一")
        rows = self.svc.projects_list()["projects"]
        self.assertEqual(len(rows), 1)
        res2 = self.svc.projects_save({"id": pid, "name": "工程二", "scene": scene})
        self.assertFalse(res2["created"])
        self.assertEqual(self.svc.projects_get(pid)["name"], "工程二")
        with self.assertRaises(PrevizError) as err:
            self.svc.projects_get("../x")
        self.assertEqual(err.exception.code, "bad_param")
        # corrupt stored project -> storage_error, not bad_param
        (STATE_ROOT / "projects" / f"{pid}.json").write_text("{bad", encoding="utf-8")
        with self.assertRaises(PrevizError) as err:
            self.svc.projects_get(pid)
        self.assertEqual(err.exception.code, "storage_error")
        self.assertTrue(self.svc.projects_delete({"id": pid})["deleted"])
        # atomic write failure keeps old file
        res3 = self.svc.projects_save({"name": "保留", "scene": scene})
        pid3 = res3["id"]
        old = (STATE_ROOT / "projects" / f"{pid3}.json").read_bytes()
        with patch("agentbridge_plugin_previz.previz_core.store.os.replace", side_effect=OSError("x")):
            with self.assertRaises(PrevizError):
                self.svc.projects_save({"id": pid3, "name": "新名", "scene": scene})
        self.assertEqual((STATE_ROOT / "projects" / f"{pid3}.json").read_bytes(), old)
        self.assertEqual(list((STATE_ROOT / "projects").glob("*.tmp-*")), [])

    def test_store_path_safety_symlink_and_reparse(self):
        store = self.svc.store
        store._ensure_root()
        real_lstat = Path.lstat
        fake = type("S", (), {"st_mode": stat.S_IFLNK | 0o777, "st_file_attributes": 0, "st_size": 1})()
        def only_library(selfp):
            if selfp.name == "library.json":
                return fake
            return real_lstat(selfp)
        with patch.object(Path, "lstat", only_library):
            with self.assertRaises(PrevizError) as err:
                store._safe_path("library.json")
            self.assertEqual(err.exception.code, "path_denied")
        (store.root / "ref_galleries.json").write_text('{"schema_version":1,"galleries":[]}', encoding="utf-8")
        fake_rp = type("S", (), {"st_mode": stat.S_IFREG | 0o644, "st_file_attributes": 0x400, "st_size": 1})()
        def only_refs(selfp):
            if selfp.name == "ref_galleries.json":
                return fake_rp
            return real_lstat(selfp)
        with patch.object(Path, "lstat", only_refs):
            with self.assertRaises(PrevizError) as err:
                store._safe_path("ref_galleries.json", must_exist=True)
            self.assertEqual(err.exception.code, "path_denied")

    def test_library_save_update_delete_and_pack_import(self):
        pose = {"id": "custom_pose1", "name": "姿势1", "cat": "custom", "tag": "", "hipDrop": 0, "j": {"torsoPitch": 5}}
        r = self.svc.library_save({"kind": "pose", "item": pose})
        self.assertEqual(r["counts"]["poses"], 1)
        with self.assertRaises(PrevizError) as err:
            self.svc.library_save({"kind": "pose", "item": pose})
        self.assertEqual(err.exception.code, "conflict")
        pose2 = dict(pose, name="姿势改名")
        r = self.svc.library_save({"kind": "pose", "item": pose2, "update": True})
        self.assertEqual(r["item"]["name"], "姿势改名")
        with self.assertRaises(PrevizError) as err:
            self.svc.library_save({"kind": "pose", "item": {**pose, "id": "lib_stand"}})
        self.assertEqual(err.exception.code, "conflict")
        with self.assertRaises(PrevizError) as err:
            self.svc.library_save({"kind": "pose", "item": {**pose, "id": "custom_nope"}, "update": True})
        self.assertEqual(err.exception.code, "not_found")
        view = {"id": "custom_view1", "name": "视角", "cat": "custom", "patch": {"projA": "rect_1pt", "fov": 80}}
        self.svc.library_save({"kind": "view", "item": view})
        pack = {"format": "previz-pack/1", "name": "包",
                "categories": {"poses": [{"id": "dance", "name": "舞蹈"}], "views": []},
                "poses": [{"id": "pack_p1", "name": "包姿势", "cat": "dance", "tag": "", "hipDrop": 0, "j": {}}],
                "views": [], "scenes": [{"id": "pack_s1", "name": "包场景", "objects": [{"type": "human", "name": "H", "pose": "pack_p1"}]}]}
        dry = self.svc.library_import({"pack": pack})
        self.assertTrue(dry["dry_run"])
        self.assertEqual(self.svc.catalog()["poses"]["custom"][0]["id"], "custom_pose1")
        applied = self.svc.library_import({"pack": pack, "dry_run": False})
        self.assertFalse(applied["dry_run"])
        cat = self.svc.catalog()
        self.assertTrue(any(p["id"] == "pack_p1" for p in cat["poses"]["custom"]))
        self.assertTrue(any(s["id"] == "pack_s1" for s in cat["scenes"]["custom"]))
        # delete pose referenced by custom scene -> conflict
        with self.assertRaises(PrevizError) as err:
            self.svc.library_delete({"kind": "pose", "id": "pack_p1"})
        self.assertEqual(err.exception.code, "conflict")
        self.assertTrue(self.svc.library_delete({"kind": "scene", "id": "pack_s1"})["deleted"])
        self.assertTrue(self.svc.library_delete({"kind": "pose", "id": "pack_p1"})["deleted"])
        with self.assertRaises(PrevizError) as err:
            self.svc.library_delete({"kind": "view", "id": "../bad"})
        self.assertEqual(err.exception.code, "bad_param")

    def test_b1_library_limits_and_b2_delete_by_name_case(self):
        # B1: prefill 199 poses -> 200th ok -> 201st too_large; import over limit rejected
        lib = self.svc._library_empty()
        for i in range(199):
            lib["poses"].append({"id": f"custom_p{i:03d}", "name": f"P{i}", "cat": "custom", "tag": "", "hipDrop": 0, "j": {}})
        self.svc.store.write_library(lib)
        self.svc.library_save({"kind": "pose", "item": {"id": "custom_p199", "name": "P199", "cat": "custom", "tag": "", "hipDrop": 0, "j": {}}})
        with self.assertRaises(PrevizError) as err:
            self.svc.library_save({"kind": "pose", "item": {"id": "custom_p200", "name": "P200", "cat": "custom", "tag": "", "hipDrop": 0, "j": {}}})
        self.assertEqual(err.exception.code, "too_large")
        pack = {"format": "previz-pack/1", "poses": [{"id": "pack_over", "name": "over", "cat": "custom", "tag": "", "hipDrop": 0, "j": {}}]}
        with self.assertRaises(PrevizError) as err:
            self.svc.library_import({"pack": pack, "dry_run": True})
        self.assertEqual(err.exception.code, "too_large")
        # views/scenes limits
        lib = self.svc._library_empty()
        for i in range(100):
            lib["views"].append({"id": f"custom_v{i:03d}", "name": f"V{i}", "cat": "custom", "patch": {}})
        for i in range(50):
            lib["scenes"].append({"id": f"custom_s{i:03d}", "name": f"S{i}", "objects": []})
        self.svc.store.write_library(lib)
        with self.assertRaises(PrevizError) as err:
            self.svc.library_save({"kind": "view", "item": {"id": "custom_vnew", "name": "V", "cat": "custom", "patch": {}}})
        self.assertEqual(err.exception.code, "too_large")
        with self.assertRaises(PrevizError) as err:
            self.svc.library_save({"kind": "scene", "item": {"id": "custom_snew", "name": "S", "objects": []}})
        self.assertEqual(err.exception.code, "too_large")
        with self.assertRaises(PrevizError) as err:
            self.svc.library_save({"kind": "view", "item": {"id": "custom_vnew", "name": "V", "cat": "custom", "patch": {}}, "update": "false"})
        self.assertEqual(err.exception.code, "bad_param")
        # B2: reference by Chinese name / uppercase id must be detected on delete
        self.svc.store.write_library(self.svc._library_empty())
        self.svc.library_save({"kind": "pose", "item": {"id": "custom_del1", "name": "删除测试", "cat": "custom", "tag": "", "hipDrop": 0, "j": {}}})
        self.svc.library_save({"kind": "scene", "item": {"id": "sc_ref1", "name": "s1", "objects": [{"type": "human", "name": "H", "pose": "删除测试"}]}})
        self.svc.library_save({"kind": "scene", "item": {"id": "sc_ref2", "name": "s2", "objects": [{"type": "human", "name": "H", "pose": "CUSTOM_DEL1"}]}})
        # stored scenes are normalized to canonical pose id; also write legacy raw ref to verify fallback
        lib = self.svc.store.read_library()
        lib["scenes"][0]["objects"][0]["pose"] = "删除测试"
        lib["scenes"][1]["objects"][0]["pose"] = "CUSTOM_DEL1"
        self.svc.store.write_library(lib)
        with self.assertRaises(PrevizError) as err:
            self.svc.library_delete({"kind": "pose", "id": "custom_del1"})
        self.assertEqual(err.exception.code, "conflict")

    def test_corrupt_library_and_refs_state(self):
        STORE_ROOT = STATE_ROOT
        STORE_ROOT.mkdir(parents=True, exist_ok=True)
        (STORE_ROOT / "library.json").write_text("{broken", encoding="utf-8")
        cat = self.svc.catalog()
        self.assertIn("library_unreadable", cat.get("warnings", []))
        self.assertEqual(len(cat["poses"]["custom"]), 0)
        with self.assertRaises(PrevizError) as err:
            self.svc.library_save({"kind": "pose", "item": {"id": "custom_ok1", "name": "x", "cat": "custom", "tag": "", "hipDrop": 0, "j": {}}})
        self.assertEqual(err.exception.code, "storage_error")
        self.assertEqual((STORE_ROOT / "library.json").read_text(encoding="utf-8"), "{broken")
        (STORE_ROOT / "library.json").write_text(json.dumps({"schema_version": 1, "categories": {"poses": "bad", "views": []}, "poses": [], "views": [], "scenes": []}), encoding="utf-8")
        self.assertIn("library_unreadable", self.svc.catalog().get("warnings", []))
        self.assertTrue(self.svc.status()["library_warning"] == "library_unreadable")
        (STORE_ROOT / "ref_galleries.json").write_text("bad", encoding="utf-8")
        self.assertEqual(self.svc.refs_galleries().get("warning"), "storage_error")
        bad_root = str(self.tmp_path) + "\x00bad"
        (STORE_ROOT / "ref_galleries.json").write_text(json.dumps({"schema_version": 1, "galleries": [
            {"id": "ref_aaaaaaaa", "title": "x", "format": "ai-pose-gallery-zh", "root": bad_root},
        ]}), encoding="utf-8")
        self.assertEqual(self.svc.refs_galleries().get("warning"), "storage_error")
        (STORE_ROOT / "ref_galleries.json").write_text(json.dumps({"schema_version": 1, "galleries": [
            {"id": "ref_aaaaaaaa", "title": "x", "format": "ai-pose-gallery-zh", "root": str(self.tmp_path)},
            {"id": "ref_aaaaaaaa", "title": "y", "format": "ai-pose-gallery-zh", "root": str(self.tmp_path)},
        ]}), encoding="utf-8")
        self.assertEqual(self.svc.refs_galleries().get("warning"), "storage_error")
        before = (STORE_ROOT / "ref_galleries.json").read_text(encoding="utf-8")
        valid_gallery = self.tmp_path / "valid"
        (valid_gallery / "data").mkdir(parents=True)
        (valid_gallery / "data" / "pose-zh.json").write_text(json.dumps([
            {"id": "g_a1", "体系": "站姿", "姿势编号": "P001", "分类": "站姿", "姿势名称": "测试一", "角度": "正面",
             "缩略图": "thumbs/a1.jpg", "原图": "img/a1.png", "检索": "g_a1 站姿 P001 测试一 正面"},
        ], ensure_ascii=False), encoding="utf-8")
        with self.assertRaises(PrevizError) as err:
            self.svc.refs_register({"path": str(valid_gallery)})
        self.assertEqual(err.exception.code, "storage_error")
        self.assertEqual((STORE_ROOT / "ref_galleries.json").read_text(encoding="utf-8"), before)


class RefsServiceTests(Base):
    def make_gallery(self, root: Path, records, images=True):
        (root / "data").mkdir(parents=True, exist_ok=True)
        (root / "thumbs").mkdir(exist_ok=True)
        (root / "img").mkdir(exist_ok=True)
        if images:
            from PIL import Image
            for name in ("a1", "a2", "b1"):
                with Image.new("RGB", (24, 32), (130, 50, 70)) as im:
                    im.save(root / "thumbs" / f"{name}.jpg")
                    im.save(root / "img" / f"{name}.png")
        (root / "data" / "pose-zh.json").write_text(json.dumps(records, ensure_ascii=False), encoding="utf-8")

    def default_records(self):
        return [
            {"id": "g_a1", "体系": "站姿", "姿势编号": "P001", "分类": "站姿", "姿势名称": "测试一", "角度": "正面", "缩略图": "thumbs/a1.jpg", "原图": "img/a1.png", "检索": "g_a1 站姿 P001 测试一 正面"},
            {"id": "g_a2", "体系": "站姿", "姿势编号": "P001", "分类": "站姿", "姿势名称": "测试一", "角度": "侧面", "缩略图": "thumbs/a2.jpg", "原图": "img/a2.png", "检索": "g_a2 站姿 P001 测试一 侧面"},
            {"id": "g_b1", "体系": "坐姿", "姿势编号": "P002", "分类": "坐姿", "姿势名称": "测试二", "角度": "正面", "缩略图": "thumbs/b1.jpg", "原图": "img/b1.png", "检索": "g_b1 坐姿 P002 测试二 正面"},
        ]

    def test_register_list_filter_image_and_remove(self):
        root = self.tmp_path / "gallery"
        self.make_gallery(root, self.default_records())
        reg = self.svc.refs_register({"path": str(root), "title": "合成参考库"})
        self.assertTrue(reg["created"])
        gid = reg["id"]
        self.assertRegex(gid, r"^ref_[0-9a-f]{8}$")
        self.assertNotIn(str(root), json.dumps(self.svc.refs_galleries(), ensure_ascii=False))
        # duplicate root updates title
        reg2 = self.svc.refs_register({"path": str(root), "title": "改名"})
        self.assertFalse(reg2["created"])
        self.assertEqual(reg2["id"], gid)
        self.assertEqual(self.svc.refs_galleries()["galleries"][0]["title"], "改名")
        groups = self.svc.refs_groups({"gallery": gid, "limit": "10", "offset": "0"})
        self.assertEqual(groups["total"], 2)
        g1 = next(g for g in groups["items"] if g["number"] == "P001")
        self.assertEqual(len(g1["angles"]), 2)
        self.assertEqual(g1["angles"][0]["检索"], "g_a1 站姿 P001 测试一 正面")
        self.assertTrue(g1["angles"][0]["thumb_url"].startswith("/api/previz/v1/refs/image?"))
        self.assertNotIn(str(root), json.dumps(groups))
        filt = self.svc.refs_groups({"gallery": gid, "q": "测试二", "limit": "10", "offset": "0"})
        self.assertEqual(filt["total"], 1)
        filt2 = self.svc.refs_groups({"gallery": gid, "system": "站姿", "angle": "侧面", "limit": "1", "offset": "0"})
        self.assertEqual(filt2["total"], 1)
        page = self.svc.refs_groups({"gallery": gid, "limit": "1", "offset": "1"})
        self.assertEqual((page["total"], len(page["items"])), (2, 1))
        status, headers, raw = self.svc.refs_image({"gallery": gid, "item": "g_a1", "size": "thumb"})
        self.assertEqual(status, 200)
        self.assertEqual(headers["Content-Type"], "image/jpeg")
        self.assertTrue(raw.startswith(b"\xff\xd8"))
        self.assertIn("private", headers["Cache-Control"])
        self.assertIn("ETag", headers)
        status, headers, raw = self.svc.refs_image({"gallery": gid, "item": "g_a1", "size": "full"})
        self.assertEqual(headers["Content-Type"], "image/png")
        self.assertTrue(raw.startswith(b"\x89PNG"))
        for q in ({"gallery": gid, "item": "../x", "size": "thumb"}, {"gallery": gid, "item": "g_a1", "size": "big"},
                  {"gallery": "ref_00000000", "item": "g_a1", "size": "thumb"}):
            with self.assertRaises(PrevizError):
                self.svc.refs_image(q)
        self.assertTrue(self.svc.refs_remove({"id": gid})["deleted"])
        self.assertTrue((root / "data" / "pose-zh.json").is_file())
        self.assertEqual(self.svc.refs_galleries()["galleries"], [])

    def test_refs_validation_edges(self):
        # bad path
        for body in ({"path": "relative/path"}, {"path": ""}):
            with self.assertRaises(PrevizError):
                self.svc.refs_register(body)
        root = self.tmp_path / "bad"
        root.mkdir()
        with self.assertRaises(PrevizError) as err:
            self.svc.refs_register({"path": str(root)})
        self.assertEqual(err.exception.code, "bad_file")
        # bad records skipped, invalid rel path skipped, duplicate id skipped
        recs = self.default_records() + [
            {"id": "bad/../x", "体系": "a", "姿势编号": "P1", "分类": "c", "姿势名称": "n", "角度": "正面", "缩略图": "thumbs/a1.jpg", "原图": "img/a1.png"},
            {"id": "g_a1", "体系": "站姿", "姿势编号": "P001", "分类": "站姿", "姿势名称": "重复", "角度": "正面", "缩略图": "thumbs/a1.jpg", "原图": "img/a1.png"},
            {"id": "evil", "体系": "a", "姿势编号": "P3", "分类": "c", "姿势名称": "n", "角度": "正面", "缩略图": "../outside.jpg", "原图": "img/a1.png"},
        ]
        self.make_gallery(root, recs)
        reg = self.svc.refs_register({"path": str(root)})
        self.assertEqual(reg["count"], 3)
        self.assertEqual(reg["skipped"], 3)
        gid = reg["id"]
        groups = self.svc.refs_groups({"gallery": gid, "limit": "10", "offset": "0"})
        all_ids = [a["item_id"] for g in groups["items"] for a in g["angles"]]
        self.assertEqual(all_ids, ["g_a1", "g_a2", "g_b1"])
        # missing image fallback / 404
        (root / "thumbs" / "a1.jpg").unlink()
        status, headers, raw = self.svc.refs_image({"gallery": gid, "item": "g_a1", "size": "thumb"})
        self.assertEqual(headers["Content-Type"], "image/png")
        (root / "img" / "a1.png").unlink()
        with self.assertRaises(PrevizError) as err:
            self.svc.refs_image({"gallery": gid, "item": "g_a1", "size": "thumb"})
        self.assertEqual(err.exception.code, "not_found")
        # huge index rejected
        big = self.tmp_path / "big"
        (big / "data").mkdir(parents=True)
        (big / "data" / "pose-zh.json").write_text("[" + "0," * (2 * 1024 * 1024) + "0]", encoding="utf-8")
        with self.assertRaises(PrevizError) as err:
            self.svc.refs_register({"path": str(big)})
        self.assertEqual(err.exception.code, "too_large")
        # title limits
        with self.assertRaises(PrevizError):
            self.svc.refs_register({"path": str(root), "title": "x" * 81})
        with self.assertRaises(PrevizError):
            self.svc.refs_register({"path": str(root), "title": "bad\nname"})
        # missing source -> unavailable
        shutil.rmtree(root / "data")
        summary = [g for g in self.svc.refs_galleries()["galleries"] if g["id"] == gid][0]
        self.assertFalse(summary["available"])
        self.assertEqual(summary["warning"], "source_missing")
        # M5: long 检索 / path skipped
        root_len = self.tmp_path / "limits"
        recs2 = self.default_records()[:1] + [
            {"id": "longsearch", "体系": "站", "姿势编号": "P9", "分类": "站", "姿势名称": "长", "角度": "正面", "缩略图": "thumbs/a1.jpg", "原图": "img/a1.png", "检索": "x" * 201},
            {"id": "longpath", "体系": "站", "姿势编号": "P8", "分类": "站", "姿势名称": "长", "角度": "正面", "缩略图": "thumbs/" + "a" * 200 + ".jpg", "原图": "img/a1.png"},
        ]
        self.make_gallery(root_len, recs2)
        regl = self.svc.refs_register({"path": str(root_len)})
        self.assertEqual((regl["count"], regl["skipped"]), (1, 2))
        # max galleries (existing 2: gid + regl; register 6 more ok; next conflict)
        for i in range(6):
            r = self.tmp_path / f"g{i}"
            self.make_gallery(r, self.default_records()[:1], images=False)
            self.svc.refs_register({"path": str(r)})
        r = self.tmp_path / "g_overflow"
        self.make_gallery(r, self.default_records()[:1], images=False)
        with self.assertRaises(PrevizError) as err:
            self.svc.refs_register({"path": str(r)})
        self.assertEqual(err.exception.code, "conflict")

    def test_ref_symlink_and_path_escape(self):
        root = self.tmp_path / "linktest"
        self.make_gallery(root, self.default_records())
        reg = self.svc.refs_register({"path": str(root)})
        gid = reg["id"]
        real_lstat = Path.lstat
        fake = type("S", (), {"st_mode": stat.S_IFLNK | 0o777, "st_file_attributes": 0, "st_size": 10})()
        def link_lstat(selfp):
            if selfp.name in ("a1.jpg", "a1.png") and selfp.parent.name in ("thumbs", "img"):
                return fake
            return real_lstat(selfp)
        with patch.object(Path, "lstat", link_lstat):
            with self.assertRaises(PrevizError) as err:
                self.svc.refs_image({"gallery": gid, "item": "g_a1", "size": "thumb"})
            self.assertEqual(err.exception.code, "path_denied")
            with self.assertRaises(PrevizError) as err:
                self.svc.refs_image({"gallery": gid, "item": "g_a1", "size": "full"})
            self.assertEqual(err.exception.code, "path_denied")
        # index record path escaping root is skipped and not exposed
        recs = self.default_records() + [
            {"id": "esc1", "体系": "a", "姿势编号": "P1", "分类": "c", "姿势名称": "n", "角度": "正面", "缩略图": "../outside.jpg", "原图": "img/a1.png"},
            {"id": "esc2", "体系": "a", "姿势编号": "P2", "分类": "c", "姿势名称": "n", "角度": "正面", "缩略图": "thumbs/a1.jpg", "原图": "/etc/passwd"},
        ]
        root2 = self.tmp_path / "linktest2"
        self.make_gallery(root2, recs)
        reg2 = self.svc.refs_register({"path": str(root2)})
        self.assertEqual(reg2["count"], 3)
        self.assertEqual(reg2["skipped"], 2)


class ChecksHeadlessTests(Base):
    def test_extra_warnings_original_spec_semantics(self):
        compiled = {"camera": {"pitch_deg": 0, "roll_deg": 0, "horizon_y_ratio": 0.5},
                    "moss_draft_skeleton": {"items": [{"label": "character", "name": "H", "bbox": [100, 100, 400, 600], "depth_m": 5}]}}
        self.assertTrue(checks._check_bystander_camera(compiled, 1000, 1000)[0].startswith("BYSTANDER_CAMERA_WARN"))
        compiled2 = json.loads(json.dumps(compiled))
        compiled2["camera"]["pitch_deg"] = 25
        self.assertEqual(checks._check_bystander_camera(compiled2, 1000, 1000), [])
        floating = {"camera": {"pitch_deg": 25}, "moss_draft_skeleton": {"items": [
            {"label": "object", "name": "Prop", "bbox": [50, 800, 300, 950], "depth_m": 2}]}}
        spec = {"objects": [{"type": "box", "name": "Prop", "x": 0, "y": 0, "z": 0, "sx": 1, "sy": 1, "sz": 1}]}
        warns = checks._check_floating_props(floating, spec, 1000, 1000)
        self.assertTrue(warns and warns[0].startswith("FLOATING_PROP_WARN"))
        spec_ground = {"objects": [{"type": "box", "name": "Prop", "x": 0, "y": 0, "z": 0, "snapGround": True}]}
        self.assertEqual(checks._check_floating_props(floating, spec_ground, 1000, 1000), [])
        # duplicate names: original spec_by_name keeps the last one
        spec_dup = {"objects": [{"type": "box", "name": "Prop", "x": 0, "y": 0, "snapGround": True},
                                {"type": "box", "name": "Prop", "x": 5, "y": 5}]}
        self.assertTrue(checks._check_floating_props(floating, spec_dup, 1000, 1000))

    def test_modes_parse(self):
        self.assertEqual(headless.parse_modes("standard", None), ["standard"])
        self.assertEqual(headless.parse_modes("standard", "depth,standard,depth"), ["depth", "standard"])
        with self.assertRaises(PrevizError):
            headless.parse_modes("bad", None)
        with self.assertRaises(PrevizError):
            headless.parse_modes("standard", "depth,bad")

    def test_render_jobs_fake_session_artifacts_contact_sheet(self):
        from PIL import Image
        out = self.tmp_path / "out"
        session_calls = []

        class FakeSession:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def load_scene(self, spec):
                session_calls.append(("load", spec))
                return {"objectCount": len(spec.get("objects", []))}

            def compile(self, w, h):
                session_calls.append(("compile", w, h))
                return {"canvas": {"width": w, "height": h},
                        "camera": {"projection": "Test", "equiv_focal_mm": 35, "pitch_deg": 0, "roll_deg": 0, "horizon_y_ratio": 0.5},
                        "objects": [], "spatial_relations": [], "topology_warnings": [],
                        "moss_draft_skeleton": {"items": []}}

            def render_data_url(self, opts):
                session_calls.append(("render", opts))
                # 16x16 PNG via Pillow
                import io, base64
                with Image.new("RGB", (16, 16), (20, 30, 40)) as im:
                    buf = io.BytesIO(); im.save(buf, "PNG")
                return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")

        jobs = [
            {"name": "one", "spec": {"objects": [{"type": "box", "name": "A"}]}, "raw_spec": {"objects": [{"type": "box", "name": "A"}]},
             "width": 320, "height": 240, "primary_out": str(out / "one.png"), "out_json": str(out / "one_layout.json"),
             "modes": ["depth", "standard"], "bbox": True, "grid": False},
            {"name": "two", "spec": {"objects": []}, "raw_spec": {"objects": []}, "width": 320, "height": 240,
             "primary_out": str(out / "two.png"), "out_json": None, "modes": ["standard"], "bbox": False, "grid": True},
        ]
        results = headless.render_jobs(jobs, self.svc.catalog(), session_factory=lambda: FakeSession())
        self.assertEqual(len(results), 2)
        self.assertTrue((out / "one.png").is_file() and (out / "one_standard.png").is_file() and (out / "two.png").is_file())
        self.assertTrue((out / "one_layout.json").is_file())
        data = json.loads((out / "one_layout.json").read_text(encoding="utf-8"))
        self.assertEqual(data["generator"], "bridge-studio-previz/1.0.0")
        self.assertEqual(data["rendered_png_bytes"], len((out / "one.png").read_bytes()))
        import hashlib
        png = (out / "one.png").read_bytes()
        self.assertEqual(data["verification"]["schema_version"], "frustum_v2")
        self.assertEqual(data["verification"]["png_sha256"], hashlib.sha256(png).hexdigest()[:16])
        self.assertEqual(data["verification"]["skeleton_hash"],
                         hashlib.sha256(b'{"w":320,"h":240,"items":[]}').hexdigest()[:16])
        self.assertEqual(data["verification"]["items_signature"], [])
        self.assertIn("depth", data["rendered_passes"])
        renders = [c for c in session_calls if c[0] == "render"]
        self.assertEqual(renders[0][1]["renderMode"], "depth")
        self.assertFalse(renders[0][1]["bboxOverlay"])
        self.assertFalse(renders[0][1]["grid"])
        self.assertEqual(renders[1][1]["renderMode"], "standard")
        self.assertTrue(renders[1][1]["bboxOverlay"])
        self.assertFalse(renders[1][1]["grid"])
        self.assertIn("precompiled", renders[1][1])
        self.assertNotIn("precompiled", renders[0][1])
        sheet = headless.build_contact_sheet([(r["name"], r["images"][r["modes"][0]], r["compiled"]) for r in results],
                                             out / "sheet.png", 2)
        self.assertTrue((out / "sheet.png").is_file())
        with Image.open(out / "sheet.png") as im:
            self.assertEqual(im.format, "PNG")
            self.assertGreater(im.width, 500)
        self.assertEqual(sheet["shots"], 2)

    def test_headless_errors_timeout_and_cleanup(self):
        import signal
        class BadSession:
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def load_scene(self, spec): pass
            def compile(self, w, h): return {"camera": {}}
            def render_data_url(self, opts): raise TimeoutError("boom")
        job = {"name": "bad", "spec": {}, "raw_spec": {}, "width": 64, "height": 64,
               "primary_out": str(self.tmp_path / "bad.png"), "out_json": None, "modes": ["standard"], "bbox": True, "grid": True}
        with self.assertRaises(PrevizError) as err:
            headless.render_jobs([job], self.svc.catalog(), session_factory=lambda: BadSession())
        self.assertEqual(err.exception.code, "render_failed")
        class SlowSession(BadSession):
            def render_data_url(self, opts):
                time.sleep(0.08)
                return "data:image/png;base64,iVBORw0KGgo="
        with self.assertRaises(PrevizError) as err:
            headless.render_jobs([job], self.svc.catalog(), session_factory=lambda: SlowSession(), job_timeout=0.02)
        self.assertEqual(err.exception.code, "render_failed")
        self.assertIn("超时", err.exception.message)
        # default factory closes harness server when browser startup fails
        f = headless._DefaultSessionFactory(self.svc.catalog())
        with patch.object(headless.cdp, "BrowserContext") as bc:
            bc.return_value.__enter__.side_effect = PrevizError("browser_unavailable", "no browser")
            with self.assertRaises(PrevizError):
                f.__enter__()
        self.assertIsNone(f.server.httpd)
        self.assertIsNone(f.server.thread)
        # _kill_tree Windows / POSIX process tree cleanup
        class FakeProc:
            pid = 424242
            def __init__(self): self.alive = True
            def poll(self): return None if self.alive else 0
            def wait(self, timeout=None): raise TimeoutError()
            def terminate(self): pass
            def kill(self): self.alive = False
        fp = FakeProc()
        with patch.object(cdp.os, "name", "nt"), patch.object(cdp.subprocess, "run") as run:
            cdp._kill_tree(fp, None, None)
            self.assertTrue(any("taskkill" in str(c) for c in run.call_args_list))
        fp = FakeProc()
        with patch.object(cdp.os, "name", "posix"), patch.object(cdp.os, "getpgid", return_value=424242, create=True), patch.object(cdp.os, "killpg", create=True) as killpg:
            cdp._kill_tree(fp, None, None)
            self.assertTrue(killpg.called)
            self.assertTrue(any(c[0][1] == signal.SIGTERM for c in killpg.call_args_list))

    def test_harness_server_token_routes(self):
        srv = headless.HarnessServer({"schema_version": 1})
        try:
            url = srv.start()
            with urllib.request.urlopen(url, timeout=5) as r:
                self.assertEqual(r.status, 200)
                self.assertIn(b'Content-Security-Policy', r.read())
            boot = urllib.request.urlopen(srv.url("boot.json"), timeout=5).read()
            self.assertEqual(json.loads(boot)["schema_version"], 1)
            base = url.rsplit("/", 1)[0]
            for bad in (base + "/../boot.json", base.rsplit("/", 1)[0] + "/boot.json"):
                with self.assertRaises(Exception) as caught:
                    urllib.request.urlopen(bad, timeout=5)
                if hasattr(caught.exception, "close"):
                    caught.exception.close()
        finally:
            srv.close()

    def test_browser_discovery_and_ws_frames(self):
        with self.assertRaises(PrevizError) as err:
            cdp.find_browser(str(self.tmp_path / "missing.exe"))
        self.assertEqual(err.exception.code, "browser_unavailable")
        with patch.dict(os.environ, {"PREVIZ_BROWSER": sys.executable}):
            path, fam = cdp.find_browser(None)
            self.assertEqual(path, sys.executable)
        # basic client frame encode/decode round-trip using a local socket server
        import socket, struct, hashlib, base64
        srv = socket.socket(); srv.bind(("127.0.0.1", 0)); srv.listen(1)
        port = srv.getsockname()[1]
        received = {}
        def fake_server():
            conn, _ = srv.accept()
            req = b""
            while b"\r\n\r\n" not in req:
                req += conn.recv(4096)
            key = [l.split(":",1)[1].strip() for l in req.decode().split("\r\n") if l.lower().startswith("sec-websocket-key")][0]
            acc = base64.b64encode(hashlib.sha1((key + cdp.WS_GUID).encode()).digest()).decode()
            conn.sendall(("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Accept: " + acc + "\r\n\r\n").encode())
            data = conn.recv(4096)
            received["first"] = data
            payload = json.dumps({"id": 1, "result": {"ok": True}}).encode()
            conn.sendall(bytes([0x81, len(payload)]) + payload)
            conn.close()
            srv.close()
        t = threading.Thread(target=fake_server, daemon=True); t.start()
        c = cdp.WSClient("127.0.0.1", port, "/x", timeout=5)
        c.send_text(json.dumps({"id": 1, "method": "Test", "params": {}}))
        msg = json.loads(c.recv_text(5))
        self.assertEqual(msg["result"]["ok"], True)
        self.assertTrue(received["first"][0] & 0x80 and received["first"][1] & 0x80, "client frame must be masked")
        c.close(); t.join(2)

    def test_capability_gateway_not_exposed(self):
        names = {c["name"] for c in plugins.capabilities() if c["plugin"] == "previz"}
        self.assertEqual(names, {"previz.catalog", "previz.scene.validate"})
        gw = CONTEXTS["agent_gateway"]
        mod = sys.modules.get(f"agentbridge_plugin_{gw.plugin_id}")
        if mod is None:
            import importlib
            mod = importlib.import_module(f"agentbridge_plugin_{gw.plugin_id}")
        with patch.object(mod.plugins, "discover", return_value=plugins.discover()):
            info = mod.describe()
        rows = {(r["provider"], r["name"]): r for r in info["capabilities"]}
        self.assertFalse(rows[("previz", "previz.catalog")]["exposed"])
        self.assertFalse(rows[("previz", "previz.scene.validate")]["exposed"])
        self.assertFalse(any(p == "previz" for p, _n in mod.POLICY))


class HttpCliTests(Base):
    @classmethod
    def setUpClass(cls):
        cls.admin = "a" * 32
        cls.viewer = "v" * 32
        cls.tokens = {cls.admin: "admin", cls.viewer: "viewer"}

    def setUp(self):
        super().setUp()
        handler = type("PrevizHTTP", (server.Handler,), {"tokens": dict(self.tokens)})
        self.http = server.BoundedThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.port = self.http.server_port
        self.origin = "http://127.0.0.1:" + str(self.port)
        self.thread = threading.Thread(target=self.http.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.http.server_close); self.addCleanup(self.http.shutdown); self.addCleanup(self.thread.join, 2)

    def request(self, method, path, *, role="admin", body=None, headers=None):
        token = self.admin if role == "admin" else (self.viewer if role == "viewer" else "")
        conn = HTTPConnection("127.0.0.1", self.port, timeout=10)
        hdrs = {"Host": f"127.0.0.1:{self.port}"}
        if token:
            hdrs["Cookie"] = "ab_token=" + token
        if method == "POST":
            hdrs["Origin"] = self.origin
            hdrs["Sec-Fetch-Site"] = "same-origin"
            hdrs["Content-Type"] = "application/json"
        if headers:
            hdrs.update(headers)
        try:
            conn.request(method, path, body=json.dumps(body).encode("utf-8") if body is not None else None, headers=hdrs)
            res = conn.getresponse(); raw = res.read()
            return res.status, dict(res.getheaders()), raw
        finally:
            conn.close()

    def test_http_roles_and_ref_flow(self):
        status, _, raw = self.request("GET", "/api/previz/v1/status", role="viewer")
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(raw)["ok"])
        status, _, raw = self.request("GET", "/api/previz/v1/catalog", role=None)
        self.assertEqual(status, 401)
        self.assertEqual(self.request("GET", "/api/previz/v1/catalog", role="viewer")[0], 200)
        self.assertEqual(self.request("GET", "/api/previz/v1/refs/galleries", role="viewer")[0], 200)
        # viewer POST blocked by host layer
        status, _, raw = self.request("POST", "/api/previz/v1/validate", role="viewer", body={"kind": "scene", "data": {"objects": []}})
        self.assertEqual(status, 403)
        self.assertEqual(json.loads(raw)["error"]["code"], "forbidden")
        status, _, raw = self.request("POST", "/api/previz/v1/validate", body={"kind": "scene", "data": {"objects": []}})
        self.assertEqual(status, 200, raw)
        self.assertTrue(json.loads(raw)["data"]["normalized"]["objects"] == [])
        # bad body
        status, _, raw = self.request("POST", "/api/previz/v1/validate", body=[1, 2])
        self.assertIn(status, (400, 403))
        # project save/get over HTTP
        saved = self.request("POST", "/api/previz/v1/projects/save", body={"name": "HTTP工程", "scene": {"objects": []}})
        self.assertEqual(saved[0], 200, saved[2])
        pid = json.loads(saved[2])["data"]["id"]
        got = self.request("GET", "/api/previz/v1/projects/get?id=" + pid, role="viewer")
        self.assertEqual(got[0], 200)
        self.assertEqual(json.loads(got[2])["data"]["name"], "HTTP工程")
        # refs register via local admin browser, image via viewer GET
        root = self.tmp_path / "refs"
        (root / "data").mkdir(parents=True); (root / "thumbs").mkdir(); (root / "img").mkdir()
        from PIL import Image
        with Image.new("RGB", (20, 20), (10, 20, 30)) as im:
            im.save(root / "thumbs" / "a.jpg"); im.save(root / "img" / "a.jpg")
        (root / "data" / "pose-zh.json").write_text(json.dumps([
            {"id": "g_a", "体系": "站", "姿势编号": "P1", "分类": "站", "姿势名称": "测", "角度": "正面", "缩略图": "thumbs/a.jpg", "原图": "img/a.jpg"}
        ], ensure_ascii=False), encoding="utf-8")
        reg = self.request("POST", "/api/previz/v1/refs/register", body={"path": str(root)})
        self.assertEqual(reg[0], 200, reg[2])
        gid = json.loads(reg[2])["data"]["id"]
        # non-local admin (proxy header) must be rejected by local_browser_only
        bad = self.request("POST", "/api/previz/v1/refs/register", body={"path": str(root)}, headers={"X-Forwarded-For": "127.0.0.1"})
        self.assertEqual(bad[0], 403)
        img = self.request("GET", f"/api/previz/v1/refs/image?gallery={gid}&item=g_a&size=thumb", role="viewer")
        self.assertEqual(img[0], 200)
        self.assertEqual(img[1].get("Content-Type"), "image/jpeg")
        self.assertTrue(img[2].startswith(b"\xff\xd8"))
        rm = self.request("POST", "/api/previz/v1/refs/remove", role="viewer", body={"id": gid})
        self.assertEqual(rm[0], 403)
        self.assertEqual(self.request("POST", "/api/previz/v1/refs/remove", body={"id": gid})[0], 200)

    def test_cli_status_catalog_validate_and_errors(self):
        env = {k: v for k, v in os.environ.items() if not k.upper().startswith(("AGENT_BRIDGE_", "INTAKE_", "EXTRACTOR_", "TAG_LIBRARY_", "COMFY", "PREVIZ_"))}
        env.update(AGENT_BRIDGE_HOME=str(self.tmp_path / "cli-home"), AGENT_BRIDGE_ROOT=str(ROOT), PYTHONIOENCODING="utf-8")
        def run(*args):
            p = subprocess.run([sys.executable, "-I", "-B", "-X", "utf8", str(ROOT / "py/main.py"), "previz", *args], cwd=str(ROOT), env=env, capture_output=True, text=True, encoding="utf-8", timeout=60)
            return p.returncode, p.stdout, p.stderr
        rc, out, err = run("status")
        self.assertEqual(rc, 0, err)
        data = json.loads(out)["data"]
        self.assertEqual(data["projections"], 27)
        rc, out, err = run("catalog", "--kind", "views")
        self.assertEqual(len(json.loads(out)["data"]["views"]["items"]), 21)
        sample = str(ROOT / "plugins/previz/data/sample_spec.json")
        rc, out, err = run("validate", sample, "--kind", "scene")
        self.assertEqual(rc, 0, err)
        self.assertEqual(json.loads(out)["data"]["kind"], "scene")
        rc, out, err = run("validate", sample, "--kind", "project")
        self.assertEqual(rc, 0, err)
        # --html explicit error
        rc, out, err = run("render", "--spec", sample, "--out", str(self.tmp_path / "x.png"), "--html", "foo.html")
        self.assertNotEqual(rc, 0)
        self.assertEqual(json.loads(out)["error"]["code"], "bad_param")
        # missing browser error
        rc, out, err = run("render", "--spec", sample, "--out", str(self.tmp_path / "x.png"), "--browser", str(self.tmp_path / "nope.exe"))
        self.assertNotEqual(rc, 0)
        self.assertEqual(json.loads(out)["error"]["code"], "browser_unavailable")
        # param scope errors
        rc, out, err = run("render", "--spec", sample, "--out", str(self.tmp_path / "x.png"), "--html", "x")
        self.assertNotEqual(rc, 0)
        rc, out, err = run("render", "--batch", sample, "--out", "x.png", "--out-dir", str(self.tmp_path))
        self.assertNotEqual(rc, 0)
        self.assertEqual(json.loads(out)["error"]["code"], "bad_param")
        rc, out, err = run("render", "--spec", sample, "--out", str(self.tmp_path / "y.png"), "--out-dir", str(self.tmp_path))
        self.assertNotEqual(rc, 0)
        rc, out, err = run("render", "--spec", sample, "--out", str(self.tmp_path / "z.png"), "--html", "")
        self.assertNotEqual(rc, 0)
        self.assertEqual(json.loads(out)["error"]["code"], "bad_param")


if __name__ == "__main__":
    unittest.main()
