"""画师与图鉴插件：数据层、查询、校对、导入、Anima、锁、HTTP 与 CLI。"""
from __future__ import annotations

import contextlib
import datetime
import hashlib
import json
import os
import re
import secrets
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from http.client import HTTPConnection
from io import StringIO
from urllib.parse import quote
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "py"), str(ROOT / "web"), str(ROOT / "plugins"), str(ROOT / "tools")]

TEMP = tempfile.TemporaryDirectory(dir=ROOT / "tests")
unittest.addModuleCleanup(TEMP.cleanup)
BASE = Path(TEMP.name)
for _key in list(os.environ):
    if _key.upper().startswith(("AGENT_BRIDGE_", "INTAKE_", "EXTRACTOR_", "TAG_LIBRARY_", "PREVIZ_", "COMFY")):
        del os.environ[_key]
USER_HOME = BASE / "userhome"
STATE_HOME = BASE / "state"
USER_HOME.mkdir()
STATE_HOME.mkdir()
os.environ.update({
    "AGENT_BRIDGE_HOME": str(STATE_HOME),
    "AGENT_BRIDGE_ROOT": str(ROOT),
    "HOME": str(USER_HOME),
    "USERPROFILE": str(USER_HOME),
    "TAG_LIBRARY_HOME": str(BASE / "tag_library"),
})
(STATE_HOME / "config.json").write_text('{"local_auto_login":false}', encoding="utf-8")

from agentbridge import plugins, sqlite_util  # noqa: E402
from agentbridge.filelock import FileLock  # noqa: E402
from agentbridge.output import CliError  # noqa: E402
import server  # noqa: E402

CONTEXTS = {c.plugin_id: c for c in plugins.discover()}
CTX = CONTEXTS["tag_library"]
SERVICE = CTX.tag_library_service
from agentbridge_plugin_tag_library.tag_library_core import anima, db as dbmod, decisions, hf_tags, importers, query, taxonomy, text  # noqa: E402
from agentbridge_plugin_tag_library.tag_library_core.errors import TagLibraryError, respond_data  # noqa: E402
from agentbridge_plugin_tag_library.tag_library_core.service import TagLibraryService  # noqa: E402
TAG_ROUTES = {(method, path): handler for method, path, handler in plugins.all_routes()
              if path.startswith("/api/tag_library/v1/")}


def wait_job(svc, job_id, timeout=8.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        job = svc.get_job(job_id)
        if job["status"] in ("done", "error", "cancelled"):
            return job
        time.sleep(0.02)
    raise AssertionError(f"job timeout: {job_id}")


def call_route(method, path, q=None, body=None, role="admin", remote="127.0.0.1"):
    with plugins.request_context(role, remote):
        return TAG_ROUTES[(method, "/api/tag_library/v1/" + path)](q or {}, body or {})


def parse_response(response):
    status, headers, raw = response
    return status, headers, json.loads(raw.decode("utf-8")), raw


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=BASE)
        self.addCleanup(self.tmp.cleanup)
        self._old_home = os.environ.get("TAG_LIBRARY_HOME")
        self.home = Path(self.tmp.name) / "tl"
        os.environ["TAG_LIBRARY_HOME"] = str(self.home)
        self.addCleanup(self._restore_home)
        sqlite_util.forget_schema()
        with SERVICE._job_lock:
            SERVICE.active_job_id = None
            SERVICE.sync_writer = False
            SERVICE._jobs.clear()
        self.svc = SERVICE

    def _restore_home(self):
        if self._old_home is None:
            os.environ.pop("TAG_LIBRARY_HOME", None)
        else:
            os.environ["TAG_LIBRARY_HOME"] = self._old_home

    def apply_snapshot(self, tags, translations=None, decisions_list=None, static=None, mode="merge"):
        payload = {"schema_version": 1, "tags": tags}
        if translations is not None:
            payload["translations"] = translations
        if decisions_list is not None:
            payload["decisions"] = decisions_list
        if static is not None:
            payload["static"] = static
        result = self.svc.import_text({
            "text": json.dumps(payload, ensure_ascii=False),
            "dry_run": False, "mode": mode,
            **({"confirm_replace": True} if mode == "replace" else {}),
        })
        if "job_id" in result:
            job = wait_job(self.svc, result["job_id"])
            self.assertEqual(job["status"], "done", job)
            return job["result"]
        return result


class CoreTests(unittest.TestCase):
    def test_taxonomy_and_seed_counts(self):
        self.assertEqual(len(taxonomy.taxonomy_groups()), 8)
        self.assertEqual(len(taxonomy.items_flat()), 40)
        self.assertEqual(len(taxonomy.taxonomy_entries()), 381)
        self.assertEqual(len(taxonomy.CATEGORY_DISPLAY), 33)
        self.assertEqual(taxonomy.CATEGORY_KEY_MAP, {0: "general", 1: "artist", 3: "copyright", 4: "character", 5: "meta"})
        self.assertEqual(taxonomy.TOP_LEVEL, frozenset({"general", "artist", "copyright", "character", "meta"}))
        seed = taxonomy.seed_data()
        self.assertEqual(len(seed["artistStyles"]), 12)
        self.assertEqual(len(seed["characterCopyrights"]), 25)
        self.assertEqual(len(seed["copyrights"]), 31)
        self.assertEqual(len(seed["localTranslations"]), 50)
        self.assertEqual(len(seed["categoryItems"]), 119)
        self.assertEqual(len(seed["searchAliases"]), 1)
        reg = taxonomy.registry_data()
        self.assertEqual((len(reg["categories"]), len(reg["keys"]), len(reg["ambiguousKeys"]), len(reg["longTails"])),
                         (34, 277, 0, 34))
        self.assertEqual(taxonomy.allowed_categories_for(1), frozenset({"artist"}))
        self.assertEqual(taxonomy.allowed_categories_for(5), frozenset({"meta_tags"}))
        self.assertIsNone(taxonomy.allowed_categories_for(9))
        self.assertNotIn("meta_tags", taxonomy.allowed_categories_for(0))
        self.assertTrue(taxonomy.is_long_tail_card_group("hair", "长尾标签 (Hair Long Tail)"))
        self.assertTrue(taxonomy.is_long_tail_card_group("hair", "hair_long_tail"))
        self.assertFalse(taxonomy.is_long_tail_card_group("hair", "长尾标签 (Eyes Long Tail)"))

    def test_text_rules_and_normalize_tag_list(self):
        self.assertEqual(text.normalize_name(" Blue_Hair "), "blue hair")
        self.assertTrue(text.is_placeholder_translation("blue_hair", "blue hair", "ai"))
        self.assertFalse(text.is_placeholder_translation("blue_hair", "blue hair", "identity"))
        self.assertFalse(text.is_placeholder_translation("blue_hair", "蓝发", "ai"))
        self.assertEqual(text.display_name("blue_hair", ""), "blue hair")
        self.assertEqual(text.display_name("blue_hair", "蓝发"), "蓝发")
        self.assertEqual(text.display_name("blue_hair", "aaaaaaaa"), "blue hair")
        self.assertFalse(text.is_gibberish("short"))
        self.assertTrue(text.is_gibberish("aaaaaaaa"))
        self.assertTrue(text.is_gibberish("ababababab"))
        self.assertFalse(text.is_gibberish("很正常的译文标签"))
        self.assertEqual(text.trim_shared("\ufeff\u3000 tag \u00a0"), "tag")
        self.assertEqual(text.trim_shared("\u0085x\u001c"), "\u0085x\u001c")
        result = text.normalize_tag_list([" a ", "a", "", "\u3000b\ufeff"])
        self.assertEqual(result, {"ok": True, "tags": ["a", "b"]})
        self.assertEqual(text.normalize_tag_list([" ", ""])["error"], "empty")
        self.assertEqual(text.normalize_tag_list(["x" * 257])["error"], "too_long_item")
        self.assertEqual(text.normalize_tag_list([str(i) for i in range(201)])["error"], "too_many")
        emoji = "😀" * 256
        self.assertTrue(text.normalize_tag_list([emoji])["ok"])
        self.assertEqual(text.normalize_tag_list([emoji + "a"])["error"], "too_long_item")
        # UTF-16 code units: emoji counts 2, JS length
        self.assertEqual(text.js_len("😀"), 2)
        self.assertEqual(len(text.fnv1a64_utf16_hex("a")), 16)
        self.assertEqual(text.fnv1a64_utf16_hex("a"), "af63dc4c8601ec8c")

    def test_route_review_all_rules(self):
        def inp(**overrides):
            base = {
                "tagName": "tag", "category": "general", "cardGroup": "", "translated": "",
                "changed": False, "authorityCategory": None, "conflictingRuleIds": [],
                "exclusionHit": False, "isNewCardKey": False, "crossCategoryMove": False,
                "aliasInconsistent": False, "existingDecision": None,
                "current": {"rulesVersion": 3, "evidenceFingerprint": "ev-x", "baseRevision": 0},
                "evidenceMissing": False, "fallbackValueUsed": False, "modelUncertain": False,
                "structurallyValid": True, "sampled": False,
            }
            base.update(overrides)
            return base

        self.assertEqual(decisions.route_review(inp(authorityCategory=1, category="artist"))["reason"], "artist-authority")
        self.assertFalse(decisions.route_review(inp(authorityCategory=1))["needsReview"])
        self.assertEqual(decisions.route_review(inp(structurallyValid=False))["reason"], "structurally-invalid")
        conflict = decisions.route_review(inp(authorityCategory=0, category="meta_tags"))
        self.assertEqual((conflict["reason"], conflict["priority"], conflict["needsReview"]), ("authority-conflict", 0, True))
        self.assertEqual(decisions.route_review(inp(conflictingRuleIds=["r1"]))["reason"], "conflicting-rules")
        self.assertEqual(decisions.route_review(inp(exclusionHit=True))["reason"], "exclusion-hit")
        self.assertEqual(decisions.route_review(inp(isNewCardKey=True))["reason"], "new-card-key")
        self.assertEqual(decisions.route_review(inp(crossCategoryMove=True))["reason"], "cross-category-move")
        self.assertEqual(decisions.route_review(inp(aliasInconsistent=True))["reason"], "alias-inconsistent")
        self.assertEqual(decisions.route_review(inp(changed=True))["reason"], "new-or-changed")
        intact = decisions.route_review(inp(existingDecision={"rulesVersion": 3, "evidenceFingerprint": "ev-x", "baseRevision": 0}))
        self.assertEqual((intact["reason"], intact["needsReview"], intact["priority"]), ("decision-intact", False, None))
        stale = decisions.route_review(inp(existingDecision={"rulesVersion": 2, "evidenceFingerprint": "ev-x", "baseRevision": 0}))
        self.assertEqual((stale["reason"], stale["priority"]), ("stale-decision", 2))
        self.assertEqual(decisions.route_review(inp(evidenceMissing=True))["reason"], "missing-evidence")
        self.assertEqual(decisions.route_review(inp(fallbackValueUsed=True))["reason"], "fallback-value-used")
        self.assertEqual(decisions.route_review(inp(modelUncertain=True))["reason"], "model-uncertain")
        unreviewed = decisions.route_review(inp())
        self.assertEqual((unreviewed["reason"], unreviewed["priority"], unreviewed["needsReview"]), ("unreviewed", 3, True))
        sampled = decisions.route_review(inp(sampled=True))
        self.assertEqual((sampled["reason"], sampled["priority"]), ("sampled", 3))
        # risk signal blocks decision-intact and falls to missing-evidence
        risky = decisions.route_review(inp(
            existingDecision={"rulesVersion": 3, "evidenceFingerprint": "ev-x", "baseRevision": 0},
            evidenceMissing=True,
        ))
        self.assertEqual(risky["reason"], "missing-evidence")
        self.assertTrue(decisions.exclusion_hit("body_hair", "hair"))
        self.assertFalse(decisions.exclusion_hit("body_hair", "eyes"))
        self.assertTrue(decisions.fallback_value_used("general", ""))
        self.assertTrue(decisions.fallback_value_used("artist", "人气总榜 (Top Popular)"))
        self.assertFalse(decisions.fallback_value_used("artist", "其他 (Other)"))

    def test_repo_has_no_upstream_anima_data_and_fts_schema_unindexed(self):
        import source_release
        files = source_release.collect()
        needles = (
            "".join(["adc4b6df", "2824a95c", "7993bbbf", "417e15f2", "55846c85", "89eb1f38", "0ab3f337", "844550b8"]),
            "".join(["7d0865fd", "9e881a85", "b6b0e31d", "9086028e", "f331c881"]),
            "".join(["口交邀请", "·", "二指开嘴"]),
            "".join(["ANIMA", "提示词", "生成器"]),
        )
        for name, data in files.items():
            if not name.startswith("plugins/tag_library/") and not name.startswith("tests/"):
                continue
            text = data.decode("utf-8-sig", "replace")
            for needle in needles:
                self.assertNotIn(needle, text, name)
        data_dir = ROOT / "plugins" / "tag_library" / "data"
        self.assertEqual(sorted(item.name for item in data_dir.iterdir()),
                         ["general_card_registry.seed.json", "static_tag_data.seed.json", "taxonomy.json"])
        # FTS schema check on fresh DB
        tmp = tempfile.TemporaryDirectory(dir=BASE)
        self.addCleanup(tmp.cleanup)
        db_path = Path(tmp.name) / "tags.sqlite"
        conn = sqlite_util.connect(db_path)
        try:
            dbmod.ensure_schema(conn, db_path)
            sql = conn.execute("SELECT sql FROM sqlite_master WHERE name='tags_fts'").fetchone()[0]
            self.assertIn("id UNINDEXED", sql)
            trigram_sql = conn.execute("SELECT sql FROM sqlite_master WHERE name='tags_fts_trigram'").fetchone()[0]
            self.assertIn("tokenize='trigram'", trigram_sql)
        finally:
            conn.close()

    def test_evidence_fingerprint_utf16_reference(self):
        kind, cw = "0", "作品😀"
        joined = f"{text.js_len(kind)}:{kind}|{text.js_len(cw)}:{cw}"
        units = []
        for ch in joined:
            cp = ord(ch)
            if cp > 0xFFFF:
                cp -= 0x10000
                units.extend([0xD800 + (cp >> 10), 0xDC00 + (cp & 0x3FF)])
            else:
                units.append(cp)
        h = 14695981039346656037
        for unit in units:
            h ^= unit
            h = (h * 1099511628211) & 0xFFFFFFFFFFFFFFFF
        self.assertEqual(text.evidence_fingerprint(kind, cw), "ev-" + format(h, "016x"))


class DataLayerTests(Base):
    def test_seed_status_and_structure(self):
        data = self.svc.status()
        self.assertTrue(data["ready"])
        self.assertEqual(data["seed_version"], 5)
        self.assertEqual(data["total_tags"], 0)
        structure = self.svc.structure()
        self.assertEqual(len(structure["groups"]), 8)
        self.assertEqual(len(structure["items"]), 40)
        self.assertEqual(len(structure["categoryDisplay"]), 33)
        game = next(item for item in structure["items"] if item["id"] == "game")
        ranking = next(sub for sub in game["subGroups"] if sub["label"] == "热门游戏总榜")
        self.assertGreater(len(ranking.get("copyrights", [])), 10)
        subs = self.svc.subcategories("hair")
        self.assertEqual(subs["scope"], {"kind": "complete", "returned": len(subs["subs"]), "limit": None})
        self.assertEqual(subs["subs"][0]["name"], "发色 (Hair Colors)")

    def test_migrate_seed_cleanup_and_legacy_split(self):
        self.svc._prepare()
        conn = sqlite3.connect(str(self.svc.db_path))
        try:
            conn.execute("INSERT INTO character_copyrights(character_tag, copyrights) VALUES('reimu_hakurei', '[\"x\"]')")
            conn.execute("INSERT INTO tag_library_category_items(item_id, sub_group_label, kind, item_name, position) VALUES('anime', ?, 'copyrights', 'x', 0)",
                         ("\u200d海贼王 (One Piece)",))
            conn.execute("INSERT INTO tag_library_category_items(item_id, sub_group_label, kind, item_name, position) VALUES('game', '热门游戏总榜', 'copyrights', 'stale_item', 9999)")
            conn.execute("INSERT INTO tags(id,name,post_count,category) VALUES(1,'old_tag',10,0)")
            conn.execute("INSERT INTO tag_translations(tag_name,translated,category,source,character_work,card_group,classification_revision) VALUES('old_tag','旧','hair/旧卡 (Old)','ai',NULL,NULL,0)")
            conn.execute("INSERT INTO metadata(key,value) VALUES('static_tag_data_version','4') ON CONFLICT(key) DO UPDATE SET value='4'")
            conn.execute("INSERT INTO metadata(key,value) VALUES('schema_version','0') ON CONFLICT(key) DO UPDATE SET value='0'")
            conn.commit()
        finally:
            conn.close()
        self.svc._prepare()
        conn = sqlite3.connect(str(self.svc.db_path))
        try:
            row = conn.execute("SELECT category, card_group FROM tag_translations WHERE tag_name='old_tag'").fetchone()
            self.assertEqual(row, ("hair", "旧卡 (Old)"))
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM character_copyrights WHERE character_tag='reimu_hakurei'").fetchone()[0], 0)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM tag_library_category_items WHERE item_name='stale_item'").fetchone()[0], 0)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM tag_library_category_items WHERE sub_group_label=?", ("\u200d海贼王 (One Piece)",)).fetchone()[0], 0)
            self.assertEqual(conn.execute("SELECT value FROM metadata WHERE key='static_tag_data_version'").fetchone()[0], "5")
            self.assertEqual(conn.execute("SELECT value FROM metadata WHERE key='schema_version'").fetchone()[0], "1")
            fts_count = conn.execute("SELECT COUNT(*) FROM tags_fts").fetchone()[0]
            self.assertEqual(fts_count, 1)
        finally:
            conn.close()

    def test_fts_repair_and_short_query_fallback(self):
        self.apply_snapshot([
            {"id": 1, "name": "blue_hair", "post_count": 500, "category": 0},
            {"id": 2, "name": "red_eyes", "post_count": 300, "category": 0},
        ], translations={"blue_hair": {"translated": "蓝色头发", "category": "hair", "source": "ai"}})
        conn = sqlite3.connect(str(self.svc.db_path))
        try:
            conn.execute("DELETE FROM tags_fts")
            conn.execute("DELETE FROM metadata WHERE key='fts_tag_count'")
            conn.commit()
        finally:
            conn.close()
        self.svc._prepare()
        conn = sqlite3.connect(str(self.svc.db_path))
        try:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM tags_fts").fetchone()[0], 2)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM tags_fts_trigram").fetchone()[0], 2)
            self.assertEqual(conn.execute("SELECT value FROM metadata WHERE key='fts_tag_count'").fetchone()[0], "2")
        finally:
            conn.close()
        # trigram-only damage is repaired even when tags_fts and stamp match
        conn = sqlite3.connect(str(self.svc.db_path))
        try:
            conn.execute("DELETE FROM tags_fts_trigram")
            conn.commit()
        finally:
            conn.close()
        self.svc._prepare()
        conn = sqlite3.connect(str(self.svc.db_path))
        try:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM tags_fts_trigram").fetchone()[0], 2)
        finally:
            conn.close()
        # 2-char query (<3) falls back to LIKE on translated
        result = self.svc.capability_search({"query": "蓝", "limit": 10})
        self.assertIn("blue_hair", [item["name"] for item in result["items"]])
        long_query = self.svc.capability_search({"query": "蓝色头发", "limit": 10})
        self.assertEqual([item["name"] for item in long_query["items"]], ["blue_hair"])
        conn = dbmod.connect(self.svc.db_path)
        try:
            self.assertEqual(query.search_tags(conn, query="blue", limit=999)["limit"], 300)
        finally:
            conn.close()


class QueryTests(Base):
    def setUp(self):
        super().setUp()
        self.apply_snapshot([
            {"id": 1, "name": "lumine", "post_count": 5000, "category": 4},
            {"id": 2, "name": "genshin_wanderer", "post_count": 4000, "category": 4},
            {"id": 3, "name": "wlop", "post_count": 3000, "category": 1},
            {"id": 4, "name": "torino_aqua", "post_count": 700, "category": 1},
            {"id": 5, "name": "blue_hair", "post_count": 500, "category": 0},
            {"id": 6, "name": "body_hair", "post_count": 300, "category": 0},
            {"id": 7, "name": "tail_thing", "post_count": 100, "category": 0},
            {"id": 8, "name": "overview_tag", "post_count": 80, "category": 0},
            {"id": 9, "name": "naruto", "post_count": 900, "category": 4},
            {"id": 10, "name": "lumine_(genshin_impact)", "post_count": 6000, "category": 4},
        ], translations={
            "lumine": {"translated": "荧", "category": "game", "card_group": "原神 (Genshin Impact)", "source": "ai"},
            "wlop": {"translated": "画师WLOP", "category": "artist", "card_group": "厚涂/半写实 (Impasto)", "source": "local", "artist_style": {"styles": ["digital_art", "thick_paint"], "confidence": "high"}},
            "torino_aqua": {"translated": "鸟野", "category": "artist", "card_group": "中国画师 (Chinese Artists)", "source": "ai"},
            "blue_hair": {"translated": "蓝发", "category": "hair", "card_group": "发色 (Hair Colors)", "source": "ai"},
            "body_hair": {"translated": "体毛", "category": "hair", "card_group": "发色 (Hair Colors)", "source": "ai"},
            "tail_thing": {"translated": "尾巴", "category": "hair", "card_group": "长尾标签 (Hair Long Tail)", "source": "ai"},
            "overview_tag": {"translated": "总览", "category": "hair", "card_group": None, "source": "ai"},
            "naruto": {"translated": "鸣人", "category": "character", "card_group": "热门角色", "source": "ai"},
        }, static={"characterCopyrights": {"lumine": ["genshin_impact"]}})

    def test_card_beats_copyrights_and_artists_priority(self):
        card = self.svc.tags("game", "原神 (Genshin Impact)", "game/原神 (Genshin Impact)", "1")
        self.assertEqual(card["scope"], {"kind": "complete", "returned": 1, "limit": None})
        self.assertEqual([item["name"] for item in card["items"]], ["lumine"])
        self.assertEqual(card["items"][0]["artistStyle"] if "artistStyle" in card["items"][0] else None, None)
        artist = self.svc.tags("artist", "中国画师 (Chinese Artists)", "artist/中国画师 (Chinese Artists)", "1")
        self.assertEqual(artist["scope"]["kind"], "complete")
        self.assertEqual([item["name"] for item in artist["items"]], ["torino_aqua"])
        wlop = self.svc.tags("artist", "厚涂/半写实 (Impasto)", "artist/厚涂/半写实 (Impasto)", "1")
        self.assertEqual([item["name"] for item in wlop["items"]], ["wlop"])
        self.assertEqual(wlop["items"][0].get("artistStyle", {}).get("styles"), ["digital_art", "thick_paint"])

    def test_ranking_cache_refresh_and_vtuber(self):
        first = self.svc.tags("game", "热门游戏总榜", "game/热门游戏总榜", "1")
        self.assertEqual(first["rankingType"], "game")
        self.assertEqual(first["scope"], {"kind": "top", "returned": 2, "limit": 100})
        self.assertEqual([item["name"] for item in first["items"]], ["lumine_(genshin_impact)", "lumine"])
        self.assertFalse(first["shouldRefreshRanking"])
        conn = sqlite3.connect(str(self.svc.db_path))
        try:
            row = conn.execute("SELECT last_update_date, last_attempt_date FROM tag_library_ranking_cache WHERE ranking_type='game'").fetchone()
            today = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d")
            self.assertEqual(row, (today, today))
            conn.execute("UPDATE tag_library_ranking_cache SET last_attempt_date='2000-01-01' WHERE ranking_type='game'")
            conn.commit()
        finally:
            conn.close()
        stale = self.svc.tags("game", "热门游戏总榜", "game/热门游戏总榜", "1")
        self.assertTrue(stale["shouldRefreshRanking"])
        refreshed = self.svc.ranking_refresh("game", "热门游戏总榜", "game/热门游戏总榜", "1")
        self.assertEqual(refreshed["rankingType"], "game")
        self.assertTrue(refreshed["scope"]["kind"], "top")
        self.assertIsNone(refreshed["scope"]["limit"])
        self.assertEqual([item["name"] for item in refreshed["items"]], ["lumine_(genshin_impact)"])
        # vtuber 总榜 has <=10 copyrights -> not ranking
        self.assertIsNone(query.get_ranking_type({"name": "VTuber总榜", "isPredefined": True, "copyrights": ["hololive"]}))
        self.assertEqual(query.get_ranking_type({"name": "热门游戏总榜", "isPredefined": True, "copyrights": ["c"] * 11}), "game")
        self.assertEqual(query.get_ranking_type({"name": "热门番剧总榜", "isPredefined": True, "copyrights": ["c"] * 11}), "anime")

    def test_hair_suffix_filter_long_tail_and_overview(self):
        hair = self.svc.tags("hair", "发色 (Hair Colors)", "hair/发色 (Hair Colors)", "1")
        self.assertEqual([item["name"] for item in hair["items"]], ["blue_hair"])
        self.assertEqual(hair["scope"]["returned"], 1)
        subs = self.svc.subcategories("hair")["subs"]
        names = [sub["name"] for sub in subs]
        self.assertIn("发型/发色总览", names)
        self.assertIn("长尾标签 (Hair Long Tail)", names)
        tail = self.svc.tags("hair", "长尾标签 (Hair Long Tail)", "hair/长尾标签 (Hair Long Tail)", "1")
        self.assertEqual([item["name"] for item in tail["items"]], ["tail_thing"])
        overview = self.svc.tags("hair", "发型/发色总览", "hair", "1")
        self.assertEqual([item["name"] for item in overview["items"]], ["overview_tag"])

    def test_dynamic_character_and_generic_search(self):
        subs = self.svc.subcategories("character")
        self.assertEqual(subs["scope"]["kind"], "top")
        self.assertEqual(subs["scope"]["limit"], 80)
        self.assertEqual(subs["subs"][0]["taxonomyCategory"], "character/热门角色")
        self.assertIn("naruto", [sub["name"] for sub in subs["subs"][1:]])
        card = self.svc.tags("character", "热门角色", "character/热门角色", "1")
        self.assertEqual([item["name"] for item in card["items"]], ["naruto"])
        dynamic = next(sub for sub in subs["subs"] if sub["name"] == "naruto")
        dynamic_result = self.svc.tags("character", dynamic["name"], "", "0")
        self.assertEqual(dynamic_result["scope"]["kind"], "top")
        self.assertEqual(dynamic_result["scope"]["limit"], 100)
        found = self.svc.capability_search({"query": "blue", "limit": 10})
        self.assertEqual([item["name"] for item in found["items"]], ["blue_hair"])
        token = self.svc.capability_search({"query": "hair", "limit": 10, "matchMode": "token"})
        self.assertIn("blue_hair", [item["name"] for item in token["items"]])
        exact_translated = self.svc.capability_search({"query": "蓝发", "limit": 10})
        self.assertEqual(exact_translated["items"][0]["name"], "blue_hair")

    def test_search_query_edge_characters_do_not_crash(self):
        # 纯 FEFF 曾产生空 FTS 查询导致 500；NUL 会触发 FTS5 语法错误。
        bom_only = self.svc.capability_search({"query": "\ufeff", "limit": 10})
        self.assertEqual(bom_only["query"], "")
        self.assertEqual(bom_only["total"], 10)
        bom_wrapped = self.svc.capability_search({"query": "\ufeff蓝发\ufeff", "limit": 10})
        self.assertEqual(bom_wrapped["query"], "蓝发")
        self.assertIn("blue_hair", [item["name"] for item in bom_wrapped["items"]])
        for mode in ("prefix", "token", "suffix"):
            for text in ("\x00", "a\x00b", "\ufeff"):
                searched = self.svc.capability_search({"query": text, "limit": 10, "matchMode": mode})
                self.assertIsInstance(searched["total"], int)
        self.assertEqual(self.svc.capability_search({"query": "a\x00b", "limit": 10})["total"], 0)

    def test_copyrights_branch_terms_alias_and_disambiguation(self):
        conn = dbmod.connect(self.svc.db_path)
        try:
            aliases = query.load_search_aliases(conn)
            terms = query.build_copyright_search_terms(["fate/grand_order_hsr_3rd", "genshin_impact"], aliases)
            self.assertIn("fate/grand_order_hsr_3rd", terms)
            self.assertIn("fate/grand_order_hsr", terms)
            tags = [
                {"name": "lumine_(genshin_impact)", "post_count": 10},
                {"name": "lumine_(other)", "post_count": 9},
                {"name": "no_paren", "post_count": 8},
            ]
            filtered = query.filter_tags_by_copyright_disambiguation(tags, ["genshin_impact"])
            self.assertEqual([t["name"] for t in filtered], ["lumine_(genshin_impact)"])
            chars = query.get_character_tags_by_copyrights(conn, ["genshin_impact"], 100, 2000)
            self.assertEqual([item["name"] for item in chars], ["lumine_(genshin_impact)", "lumine"])
            result = self.svc._load_final_tags(
                conn, {"id": "test", "category": 4},
                {"name": "custom", "query": "", "isPredefined": True, "copyrights": ["genshin_impact"]},
                False,
            )
            self.assertEqual(result["scope"], {"kind": "top", "returned": 2, "limit": 100})
            self.assertEqual([item["name"] for item in result["items"]], ["lumine_(genshin_impact)", "lumine"])
        finally:
            conn.close()


class ReviewTests(Base):
    def test_decision_review_flow_and_latest_order(self):
        self.apply_snapshot([
            {"id": 1, "name": "Good_Tag", "post_count": 10, "category": 0},
            {"id": 2, "name": "Rejected_Tag", "post_count": 9, "category": 0},
            {"id": 3, "name": "NoRevision_Tag", "post_count": 8, "category": 0},
        ], translations={
            "Good_Tag": {"translated": "好", "category": "hair", "card_group": "发色 (Hair Colors)", "source": "ai"},
            "Rejected_Tag": {"translated": "坏", "category": "hair", "card_group": "发色 (Hair Colors)", "source": "ai"},
            "NoRevision_Tag": {"translated": "无", "category": "hair", "card_group": "发色 (Hair Colors)", "source": "ai"},
        })
        fp = text.evidence_fingerprint("0", "")
        conn = sqlite3.connect(str(self.svc.db_path))
        try:
            conn.execute("UPDATE tag_translations SET classification_revision=1 WHERE tag_name='Good_Tag'")
            conn.execute("UPDATE tag_translations SET classification_revision=0 WHERE tag_name='NoRevision_Tag'")
            conn.execute(
                "INSERT INTO tag_classification_decisions(id,tag_name,status,base_category,base_card_group,base_classification_revision,proposed_category,proposed_card_group,proposed_character_work,proposed_translated,rules_version,evidence_fingerprint,reviewer,reason,attempt,created_at,resolved_at) "
                "VALUES('dec-old','Good_Tag','adopted','hair','发色 (Hair Colors)',0,'hair','发色 (Hair Colors)',NULL,'好',3,?,'r','ok',1,100,100)",
                (fp,),
            )
            conn.execute(
                "INSERT INTO tag_classification_decisions(id,tag_name,status,base_category,base_card_group,base_classification_revision,proposed_category,proposed_card_group,proposed_character_work,proposed_translated,rules_version,evidence_fingerprint,reviewer,reason,attempt,created_at,resolved_at) "
                "VALUES('dec-new','Good_Tag','adopted','hair','发色 (Hair Colors)',0,'hair','发色 (Hair Colors)',NULL,'好',3,?,'r','newer',1,200,200)",
                (fp,),
            )
            conn.execute(
                "INSERT INTO tag_classification_decisions(id,tag_name,status,base_category,base_card_group,base_classification_revision,proposed_category,proposed_card_group,proposed_character_work,proposed_translated,rules_version,evidence_fingerprint,reviewer,reason,attempt,created_at,resolved_at) "
                "VALUES('dec-rej','Rejected_Tag','rejected','hair','发色 (Hair Colors)',0,'hair','发色 (Hair Colors)',NULL,'坏',3,?,'r','no',1,100,100)",
                (fp,),
            )
            conn.commit()
        finally:
            conn.close()
        data = self.svc.review_states(["good_tag", "REJECTED_TAG", "NoRevision_Tag", "unknown"])
        items = {item["tagName"]: item for item in data["items"]}
        self.assertEqual(set(items), {"Good_Tag", "Rejected_Tag", "NoRevision_Tag"})
        good = items["Good_Tag"]
        self.assertTrue(good["reviewed"])
        self.assertEqual(good["reason"], "newer")
        self.assertEqual(good["routeReason"], "decision-intact")
        self.assertEqual(good["routeReason"], "decision-intact")
        self.assertEqual(good["decisionId"], "dec-new")
        self.assertEqual(good["decisionStatus"], "adopted")
        self.assertEqual(good["decisionReason"], "newer")
        self.assertFalse(items["Rejected_Tag"]["reviewed"])
        self.assertEqual(items["Rejected_Tag"]["decisionId"], "dec-rej")
        self.assertEqual(items["NoRevision_Tag"]["routeReason"], "unreviewed")
        self.assertFalse(items["NoRevision_Tag"]["reviewed"])
        skipped = decisions._normalize_review_row({
            "tagName": "legacy", "danbooruCategory": 0, "category": "hair", "cardGroup": "发色 (Hair Colors)",
            "classificationRevision": None, "characterWork": "", "translated": "旧",
            "decisionId": None, "decisionStatus": None, "decisionRulesVersion": None,
            "decisionFingerprint": None, "decisionBaseRevision": None, "decisionReason": None, "decisionResolvedAt": None,
        })
        self.assertIsNone(skipped["routeReason"])
        self.assertFalse(skipped["reviewed"])
        found = self.svc.decision("dec-new")
        self.assertTrue(found["found"])
        self.assertEqual(found["decision"]["rules_version"], 3)
        self.assertEqual(found["decision"]["resolved_at"], 200)
        self.assertEqual(self.svc.decision("missing-id"), {"found": False, "decision": None})
        with self.assertRaises(TagLibraryError) as caught:
            self.svc.review_states([])
        self.assertEqual(caught.exception.code, "bad_param")
        with self.assertRaises(TagLibraryError):
            self.svc.review_states(["x"] * 1001)


class ImportTests(Base):
    def test_merge_preserves_existing_columns_and_placeholder_rules(self):
        self.apply_snapshot([{"id": 1, "name": "t1", "post_count": 10, "category": 0}], translations={
            "t1": {"translated": "旧译", "category": "hair", "card_group": "旧卡", "source": "ai",
                   "classification_revision": 7, "classification_decision_id": "dec1",
                   "artist_style": {"styles": ["a"], "confidence": "high"}},
        })
        result = self.apply_snapshot([
            {"id": 1, "name": "t1", "post_count": 99, "category": 0},
            {"id": 2, "name": "t2", "post_count": 20, "category": 0},
            {"id": 3, "name": "t3", "post_count": 30, "category": 0},
            {"id": 4, "name": "t4", "post_count": 40, "category": 0},
        ], translations={
            "t1": {"translated": "新译", "category": "eyes", "card_group": "瞳色", "source": "ai"},
            "t2": {"translated": "t2", "category": "hair", "source": "ai"},
            "t3": {"translated": "t3", "category": "hair", "source": "identity"},
            "t4": {"translated": "  ", "category": "", "source": "ai"},
        }, decisions_list=[
            {"id": "dec1", "tag_name": "t1", "status": "adopted", "rules_version": 3, "evidence_fingerprint": "ev-x",
             "base_classification_revision": 0, "attempt": 1, "created_at": 1, "resolved_at": 2},
            {"id": "dec2", "tag_name": "t2", "status": "bad-status", "rules_version": 3, "evidence_fingerprint": "ev"},
        ])
        stats = result["stats"]
        self.assertEqual(stats["new_tags"], 3)
        self.assertEqual(stats["skipped_tags"], 1)
        self.assertEqual(stats["new_translations"], 1)
        self.assertEqual(stats["skipped_translations"], 1)
        self.assertEqual(stats["dropped_translations"], 1)
        self.assertEqual(stats["new_decisions"], 1)
        conn = sqlite3.connect(str(self.svc.db_path))
        try:
            self.assertEqual(conn.execute("SELECT post_count FROM tags WHERE id=1").fetchone()[0], 99)
            row = conn.execute("SELECT translated, category, card_group, classification_revision, classification_decision_id, artist_style FROM tag_translations WHERE tag_name='t1'").fetchone()
            self.assertEqual(row[:5], ("旧译", "hair", "旧卡", 7, "dec1"))
            self.assertIn("a", row[5])
            self.assertIsNone(conn.execute("SELECT 1 FROM tag_translations WHERE tag_name='t2'").fetchone())
            self.assertEqual(conn.execute("SELECT translated, source FROM tag_translations WHERE tag_name='t3'").fetchone(), ("t3", "identity"))
            self.assertIsNone(conn.execute("SELECT 1 FROM tag_translations WHERE tag_name='t4'").fetchone())
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM tag_classification_decisions WHERE id='dec1'").fetchone()[0], 1)
        finally:
            conn.close()

    def test_replace_confirm_backup_and_rollback(self):
        self.apply_snapshot([{"id": 1, "name": "old", "post_count": 1, "category": 0}])
        with self.assertRaises(TagLibraryError) as caught:
            self.svc.import_text({
                "text": json.dumps({"schema_version": 1, "tags": [{"id": 2, "name": "new", "post_count": 2, "category": 0}]}),
                "dry_run": False, "mode": "replace",
            })
        self.assertEqual(caught.exception.code, "confirmation_required")
        result = self.apply_snapshot([{"id": 2, "name": "new", "post_count": 2, "category": 0}], mode="replace")
        self.assertTrue(result["applied"])
        backups = list((self.home / "backups").glob("tags-*.sqlite"))
        self.assertEqual(len(backups), 1)
        conn = sqlite3.connect(str(self.svc.db_path))
        try:
            self.assertEqual([r[0] for r in conn.execute("SELECT name FROM tags").fetchall()], ["new"])
            self.assertEqual(conn.execute("SELECT value FROM metadata WHERE key='static_tag_data_version'").fetchone()[0], "5")
            # seed static still present after replace (补齐基线)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM local_translations").fetchone()[0], 50)
        finally:
            conn.close()
        # rollback on mid-apply failure
        original_insert = importers._insert_tags
        def boom(*args, **kwargs):
            raise RuntimeError("boom")
        with patch.object(importers, "_insert_tags", side_effect=boom):
            result2 = self.svc.import_text({
                "text": json.dumps({"schema_version": 1, "tags": [{"id": 9, "name": "bad", "post_count": 1, "category": 0}]}),
                "dry_run": False, "mode": "merge",
            })
            job = wait_job(self.svc, result2["job_id"])
        self.assertEqual(job["status"], "error")
        self.assertIsNone(self.svc.active_job_id)
        conn = sqlite3.connect(str(self.svc.db_path))
        try:
            self.assertEqual([r[0] for r in conn.execute("SELECT name FROM tags").fetchall()], ["new"])
        finally:
            conn.close()

    def _make_qianhui_db(self, path: Path):
        conn = sqlite3.connect(str(path))
        try:
            conn.executescript("""
            CREATE TABLE tags(id INTEGER PRIMARY KEY, name TEXT NOT NULL, post_count INTEGER NOT NULL DEFAULT 0, category INTEGER NOT NULL DEFAULT 0);
            CREATE TABLE tag_translations(tag_name TEXT PRIMARY KEY, translated TEXT NOT NULL, category TEXT NOT NULL, source TEXT, character_work TEXT, card_group TEXT, artist_style TEXT, classification_revision INTEGER NOT NULL DEFAULT 0, classification_decision_id TEXT);
            CREATE TABLE tag_classification_decisions(id TEXT PRIMARY KEY, tag_name TEXT NOT NULL, status TEXT NOT NULL, base_category TEXT, base_card_group TEXT, base_translated TEXT, base_classification_revision INTEGER NOT NULL DEFAULT 0, proposed_category TEXT, proposed_card_group TEXT, proposed_character_work TEXT, proposed_translated TEXT, rules_version INTEGER NOT NULL, evidence_fingerprint TEXT NOT NULL, reviewer TEXT, reason TEXT, attempt INTEGER NOT NULL DEFAULT 1, created_at INTEGER NOT NULL, resolved_at INTEGER);
            CREATE TABLE artist_styles(tag_name TEXT PRIMARY KEY, styles TEXT NOT NULL, description TEXT, confidence TEXT NOT NULL);
            CREATE TABLE character_copyrights(character_tag TEXT PRIMARY KEY, copyrights TEXT NOT NULL);
            CREATE TABLE copyrights(tag_name TEXT PRIMARY KEY, name TEXT NOT NULL, type TEXT, enhanced_type TEXT, official_name TEXT, description TEXT, studio TEXT, confidence TEXT);
            CREATE TABLE local_translations(tag_name TEXT PRIMARY KEY, translated TEXT NOT NULL);
            CREATE TABLE copyright_search_aliases(tag_name TEXT PRIMARY KEY, aliases TEXT NOT NULL);
            CREATE TABLE tag_library_category_items(item_id TEXT NOT NULL, sub_group_label TEXT NOT NULL, kind TEXT NOT NULL, item_name TEXT NOT NULL, position INTEGER NOT NULL, PRIMARY KEY(item_id, sub_group_label, item_name));
            """)
            conn.executemany("INSERT INTO tags VALUES(?,?,?,?)", [
                (1, "plain_tag", 10, 0), (2, "legacy_tag", 20, 0), (3, "id_tag", 30, 0), (4, "empty_cat", 40, 0), (5, "placeholder_tag", 50, 0),
            ])
            conn.executemany("INSERT INTO tag_translations(tag_name,translated,category,source,character_work,card_group,artist_style,classification_revision,classification_decision_id) VALUES(?,?,?,?,?,?,?,?,?)", [
                ("plain_tag", "普通", "hair", "ai", None, "发色 (Hair Colors)", '{"styles":["a"],"confidence":"high"}', 2, "d1"),
                ("legacy_tag", "旧式", "hair/旧卡 (Old)", "local", None, None, None, 0, None),
                ("id_tag", "id_tag", "hair", "identity", None, "发色 (Hair Colors)", None, 0, None),
                ("empty_cat", "空类", "", "ai", None, None, None, 0, None),
                ("placeholder_tag", "placeholder tag", "hair", "ai", None, None, None, 0, None),
            ])
            conn.executemany("INSERT INTO tag_classification_decisions(id,tag_name,status,rules_version,evidence_fingerprint,attempt,created_at,resolved_at) VALUES(?,?,?,?,?,?,?,?)", [
                ("d1", "plain_tag", "adopted", 3, "ev-1", 1, 10, 20),
                ("d-bad", "plain_tag", "weird", 3, "ev-2", 1, 10, 20),
            ])
            conn.execute("INSERT INTO artist_styles VALUES('custom_artist', '[\"a\"]', 'desc', 'high')")
            conn.execute("INSERT INTO character_copyrights VALUES('custom_char', '[\"work\"]')")
            conn.execute("INSERT INTO copyrights(tag_name,name,type,enhanced_type,official_name,description,studio,confidence) VALUES('work','作品','game',NULL,'作品','d','s','high')")
            conn.execute("INSERT INTO local_translations VALUES('x','y')")
            conn.execute("INSERT INTO copyright_search_aliases VALUES('work','[\"alias\"]')")
            conn.execute("INSERT INTO tag_library_category_items VALUES('game','热门游戏总榜','copyrights','work',0)")
            conn.commit()
        finally:
            conn.close()

    def test_qianhui_sqlite_import_full_columns_and_replace_static(self):
        imports_dir = self.home / "imports"
        imports_dir.mkdir(parents=True, exist_ok=True)
        src = imports_dir / "qianhui.db"
        self._make_qianhui_db(src)
        dry = self.svc.import_path({"path": str(src), "dry_run": True})
        self.assertTrue(dry["dry_run"])
        self.assertEqual(dry["format"], "qianhui-tags-sqlite")
        self.assertEqual(dry["stats"]["tags_processed"], 5)
        self.assertEqual(dry["stats"]["dropped_translations"], 1)
        self.assertIn("裁决状态或字段不合法，已跳过", dry["errors"])
        applied = self.svc.import_path({"path": str(src), "dry_run": False, "mode": "replace", "confirm_replace": True})
        job = wait_job(self.svc, applied["job_id"])
        self.assertEqual(job["status"], "done")
        conn = sqlite3.connect(str(self.svc.db_path))
        try:
            self.assertEqual(conn.execute("SELECT translated, category, card_group, classification_revision, classification_decision_id FROM tag_translations WHERE tag_name='plain_tag'").fetchone(), ("普通", "hair", "发色 (Hair Colors)", 2, "d1"))
            self.assertEqual(conn.execute("SELECT category, card_group FROM tag_translations WHERE tag_name='legacy_tag'").fetchone(), ("hair", "旧卡 (Old)"))
            self.assertEqual(conn.execute("SELECT source FROM tag_translations WHERE tag_name='id_tag'").fetchone()[0], "identity")
            self.assertEqual(conn.execute("SELECT category FROM tag_translations WHERE tag_name='empty_cat'").fetchone()[0], "general")
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM tag_classification_decisions").fetchone()[0], 1)
            self.assertEqual(conn.execute("SELECT styles FROM artist_styles WHERE tag_name='custom_artist'").fetchone()[0], '["a"]')
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM local_translations WHERE tag_name='x'").fetchone()[0], 1)
            # seed baseline filled in addition to source
            self.assertGreater(conn.execute("SELECT COUNT(*) FROM local_translations").fetchone()[0], 1)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM tag_library_category_items WHERE item_name='work'").fetchone()[0], 1)
        finally:
            conn.close()

    def test_danbooru_dictionary_fixture(self):
        imports_dir = self.home / "imports"
        imports_dir.mkdir(parents=True, exist_ok=True)
        src = imports_dir / "danbooru.db"
        conn = sqlite3.connect(str(src))
        try:
            conn.executescript("""
            CREATE TABLE danbooru_tags(id INTEGER PRIMARY KEY, name TEXT, post_count INTEGER, category INTEGER);
            CREATE TABLE danbooru_tag_localizations(tag_name TEXT, locale TEXT, label TEXT, kind TEXT, source TEXT, confidence REAL, manual INTEGER);
            """)
            conn.executemany("INSERT INTO danbooru_tags VALUES(?,?,?,?)", [(1, "blue_hair", 100, 0), (2, "alice", 200, 4), (3, "wlop", 300, 1)])
            conn.executemany("INSERT INTO danbooru_tag_localizations VALUES(?,?,?,?,?,?,?)", [
                ("alice", "zh-CN", "爱丽丝别名", "alias", "ai", 0.9, 0),
                ("alice", "zh-CN", "爱丽丝", "primary", "ai", 0.8, 0),
                ("alice", "zh-CN", "手动爱丽丝", "alias", "ai", 0.1, 1),
                ("alice", "ja", "アリス", "primary", "ai", 1.0, 1),
                ("blue_hair", "zh", "蓝色头发", "primary", "local", 0.5, 0),
                ("wlop", "zh-TW", "画师WLOP", "primary", "ai", 0.5, 0),
            ])
            conn.commit()
        finally:
            conn.close()
        applied = self.svc.import_path({"path": str(src), "dry_run": False, "mode": "merge"})
        job = wait_job(self.svc, applied["job_id"])
        self.assertEqual(job["status"], "done")
        conn = sqlite3.connect(str(self.svc.db_path))
        try:
            rows = dict(conn.execute("SELECT tag_name, translated FROM tag_translations").fetchall())
            self.assertEqual(rows, {"alice": "手动爱丽丝", "blue_hair": "蓝色头发", "wlop": "画师WLOP"})
            cats = dict(conn.execute("SELECT tag_name, category FROM tag_translations").fetchall())
            self.assertEqual(cats, {"alice": "character", "blue_hair": "general", "wlop": "artist"})
            sources = dict(conn.execute("SELECT tag_name, source FROM tag_translations").fetchall())
            self.assertEqual(sources["blue_hair"], "local")
            self.assertEqual(sources["alice"], "ai")
        finally:
            conn.close()

    def test_text_formats_json_csv_tsv_txt(self):
        dry_json = self.svc.import_text({"text": json.dumps([{"tag_name": "j1", "translated": "译", "translatedCategory": "hair"}]), "dry_run": True})
        self.assertEqual(dry_json["stats"]["tags_processed"], 1)
        csv_text = 'ID,Name,PostCount,Category,Translated,TranslatedCategory\n1,plain,"10",0,"译,带逗号",hair\n2,"quoted""name",5,0,,general\n'
        dry_csv = self.svc.import_text({"text": csv_text, "format": "csv", "dry_run": True})
        self.assertEqual(dry_csv["stats"]["tags_processed"], 2)
        self.assertEqual(dry_csv["format"], "csv")
        headerless = '7,noheader,3,0,无头,general\n'
        self.assertEqual(self.svc.import_text({"text": headerless, "dry_run": True})["stats"]["tags_processed"], 1)
        with self.assertRaises(TagLibraryError) as caught:
            self.svc.import_text({"text": "a\tb\n1\tx\n", "format": "tsv", "dry_run": True})
        self.assertEqual(caught.exception.code, "bad_param")
        tsv = "id\tname\tpost_count\tcategory\ttranslated\ttranslatedCategory\n1\tx\t5\t0\ttrans\tgeneral\n"
        dry_tsv = self.svc.import_text({"text": tsv, "format": "tsv", "dry_run": True})
        self.assertEqual(dry_tsv["stats"]["tags_processed"], 1)
        self.assertEqual(dry_tsv["format"], "tsv")
        txt = self.svc.import_text({"text": "a\nb\na\n", "format": "txt", "dry_run": False})
        job = wait_job(self.svc, txt["job_id"])
        self.assertEqual(job["status"], "done")
        self.assertEqual(job["result"]["stats"]["tags_processed"], 2)
        conn = sqlite3.connect(str(self.svc.db_path))
        try:
            ids = [r[0] for r in conn.execute("SELECT id FROM tags ORDER BY id").fetchall()]
            self.assertEqual(ids, [1, 2])
        finally:
            conn.close()

    def test_import_path_security(self):
        with self.assertRaises(TagLibraryError) as caught:
            self.svc.import_path({"path": "relative.db", "dry_run": True})
        self.assertEqual(caught.exception.code, "path_denied")
        outside = ROOT / "README.md"
        with self.assertRaises(TagLibraryError) as caught:
            self.svc.import_path({"path": str(outside), "dry_run": True})
        self.assertEqual(caught.exception.code, "path_denied")
        imports_dir = self.home / "imports"
        imports_dir.mkdir(parents=True, exist_ok=True)
        self.svc._prepare()
        with self.assertRaises(TagLibraryError) as caught:
            self.svc.import_path({"path": str(self.svc.db_path), "dry_run": True})
        self.assertEqual(caught.exception.code, "bad_file")
        folder = imports_dir / "sub"
        folder.mkdir()
        with self.assertRaises(TagLibraryError) as caught:
            self.svc.import_path({"path": str(folder), "dry_run": True})
        self.assertEqual(caught.exception.code, "bad_file")
        bad_db = imports_dir / "bad.db"
        sqlite3.connect(str(bad_db)).close()
        with self.assertRaises(TagLibraryError) as caught:
            self.svc.import_path({"path": str(bad_db), "dry_run": True})
        self.assertEqual(caught.exception.code, "unsupported_db")
        corrupt_db = imports_dir / "corrupt.db"
        corrupt_db.write_bytes(b"not a sqlite database at all")
        with self.assertRaises(TagLibraryError) as caught:
            self.svc.import_path({"path": str(corrupt_db), "dry_run": True})
        self.assertEqual((caught.exception.code, caught.exception.status), ("unsupported_db", 400))
        big = imports_dir / "big.txt"
        with open(big, "wb") as handle:
            handle.truncate(8 * 1024 * 1024 + 1)
        with self.assertRaises(TagLibraryError) as caught:
            self.svc.import_path({"path": str(big), "dry_run": True})
        self.assertEqual(caught.exception.code, "limit_exceeded")

    def test_job_cancel_rollback_and_concurrent_busy(self):
        # cancel while running -> rollback
        self.apply_snapshot([{"id": 1, "name": "keep", "post_count": 1, "category": 0}])
        big_tags = [{"id": 1000 + i, "name": f"bulk_{i}", "post_count": i, "category": 0} for i in range(600)]
        real_insert = importers._insert_tags
        entered = threading.Event()
        release = threading.Event()
        def slow_insert(conn, tags, *, replace):
            real_insert(conn, tags, replace=replace)
            if len(tags) >= 500:
                entered.set()
                release.wait(3)
        with patch.object(importers, "_insert_tags", side_effect=slow_insert):
            result = self.svc.import_text({"text": json.dumps({"schema_version": 1, "tags": big_tags}), "dry_run": False})
            self.assertTrue(entered.wait(3))
            self.svc.cancel_job(result["job_id"])
            release.set()
            job = wait_job(self.svc, result["job_id"])
        self.assertEqual(job["status"], "cancelled")
        self.assertIsNone(self.svc.active_job_id)
        conn = sqlite3.connect(str(self.svc.db_path))
        try:
            self.assertEqual([r[0] for r in conn.execute("SELECT name FROM tags").fetchall()], ["keep"])
        finally:
            conn.close()

        # concurrent apply + Anima conflict + recovery
        slow_entered = threading.Event()
        slow_release = threading.Event()
        def slow_merge(conn, dataset, *, progress=None, cancel=None):
            slow_entered.set()
            slow_release.wait(3)
            return {"tags_processed": 0}
        with patch.object(importers, "apply_merge", side_effect=slow_merge):
            first = self.svc.import_text({"text": json.dumps({"schema_version": 1, "tags": [{"id": 2, "name": "slow", "post_count": 1, "category": 0}]}), "dry_run": False})
            self.assertTrue(slow_entered.wait(3))
            with self.assertRaises(TagLibraryError) as caught:
                self.svc.import_text({"text": json.dumps({"schema_version": 1, "tags": [{"id": 3, "name": "second", "post_count": 1, "category": 0}]}), "dry_run": False})
            self.assertEqual(caught.exception.code, "busy")
            self.assertIsNotNone(self.svc.active_job_id)
            anima_text = json.dumps({"schema": "anima-wardrobe-v4/pools@1", "sections": [{"id": "s", "title": "S", "fields": [{"key": "k", "lab": "K", "type": "select", "opts": [["x", "v"]]}]}]})
            with self.assertRaises(TagLibraryError) as caught:
                self.svc.import_text({"text": anima_text, "format": "anima-pools", "dry_run": False})
            self.assertEqual(caught.exception.code, "busy")
            slow_release.set()
            done = wait_job(self.svc, first["job_id"])
        self.assertEqual(done["status"], "done")
        self.assertIsNone(self.svc.active_job_id)
        anima_result = self.svc.import_text({"text": anima_text, "format": "anima-pools", "dry_run": False})
        self.assertTrue(anima_result["applied"])


class HfTagsTests(Base):
    def setUp(self):
        super().setUp()
        self.svc.imports_dir.mkdir(parents=True)
        self.path = self.svc.imports_dir / "snapshot.sqlite"
        with contextlib.closing(sqlite3.connect(self.path)) as conn:
            conn.execute("CREATE TABLE tags(id INTEGER PRIMARY KEY,name TEXT,category INTEGER,post_count INTEGER)")
            conn.executemany("INSERT INTO tags VALUES(?,?,?,?)", [(1,"old",1,25),(2,"new_artist",1,42)])
            conn.commit()
        raw = self.path.read_bytes()
        fixture = patch.multiple(hf_tags, SIZE=len(raw), SHA256=hashlib.sha256(raw).hexdigest(), TOTAL=2)
        fixture.start()
        self.addCleanup(fixture.stop)
        self.apply_snapshot([dict(id=2,name="old",category=4,post_count=5)])

    def test_merge_keeps_existing_and_repeating_is_safe(self):
        for added in (1, 0):
            job = hf_tags.start(self.svc, {"path":str(self.path)})
            result = wait_job(self.svc, job["job_id"])
            self.assertEqual(result["status"], "done", result)
            self.assertEqual(result["result"]["new_tags"], added)
        self.assertEqual(self.svc.status()["total_tags"], 2)
        self.assertTrue(self.svc.status()["hf_ready"])
        self.assertEqual(self.svc.cli_search("old")["items"][0]["category"], 4)
        st, _, env, _ = parse_response(call_route("GET","search",q={"category":"1","query":"new"}))
        self.assertEqual(st, 200)
        self.assertEqual(env["data"]["items"][0]["name"], "new_artist")

    def test_cancel_with_unread_rows_releases_snapshot_on_windows(self):
        with contextlib.closing(sqlite3.connect(self.path)) as conn:
            conn.executemany("INSERT INTO tags VALUES(?,?,?,?)",
                             ((i, f"artist_{i}", 1, 0) for i in range(3, 6001)))
            conn.commit()
        raw = self.path.read_bytes()
        progress = self.svc._job_progress

        def cancel_writing(job, phase, processed, total):
            progress(job, phase, processed, total)
            if phase == "writing" and processed < total:
                self.svc.cancel_job(job["id"])

        with patch.multiple(hf_tags, SIZE=len(raw), SHA256=hashlib.sha256(raw).hexdigest(), TOTAL=6000), \
                patch.object(self.svc, "_job_progress", cancel_writing):
            job = hf_tags.start(self.svc, {"path": str(self.path)})
            result = wait_job(self.svc, job["job_id"])
        self.assertEqual(result["status"], "cancelled", result)
        self.assertEqual(self.svc.status()["total_tags"], 1)
        self.assertFalse(self.svc.status()["hf_ready"])
        self.assertFalse(list(self.home.glob("anima-*")))

    def test_bad_digest_cancel_and_access(self):
        for extra in (dict(role="viewer"), dict(remote="203.0.113.20")):
            self.assertEqual(call_route("POST","anima-tags",**extra)[0], 403)
        for body in ({"url":"https://example.org"}, {"proxy_port": -1}):
            self.assertEqual(call_route("POST","anima-tags",body=body)[0], 400)
        with self.assertRaises(TagLibraryError):
            hf_tags._checked_url("https://other.example.org/tags.sqlite")
        with patch.object(hf_tags, "SHA256", "0"*64):
            job = hf_tags.start(self.svc, {"path":str(self.path)})
            self.assertEqual(wait_job(self.svc, job["job_id"])["status"], "error")
        with patch.object(dbmod, "rebuild_fts", side_effect=importers.CancelledError()):
            job = hf_tags.start(self.svc, {"path":str(self.path)})
            self.assertEqual(wait_job(self.svc, job["job_id"])["status"], "cancelled")
        self.assertEqual(self.svc.status()["total_tags"], 1)
        self.assertFalse(self.svc.status()["hf_ready"])


class AnimaTests(Base):
    def fixture(self, **overrides):
        obj = {
            "schema": "anima-wardrobe-v4/pools@1",
            "_meta": {
                "schema": "anima-wardrobe-v4/pools@1",
                "source_file": "sub" + chr(47) + "pools.json",
                "source_path": "S" + chr(58) + "secret" + chr(92) + "pools.json",
                "source_sha256": "a" * 64,
                "generated_by": "tools/export_v3_pools.mjs",
                "counters": {"sections": 2, "bad": "x", "bool": True},
            },
            "sections": [{
                "id": "sec1", "title": "测试段", "cls": "c1",
                "fields": [
                    {"key": "k1", "lab": "选择", "type": "select", "req": True, "tail": False,
                     "opts": [["甲", "alpha"], ["不指定", ""]]},
                    {"key": "p1", "lab": "预设", "type": "preset",
                     "opts": [["预设一", "z_first"], ["缺失", "c_missing"], ["空预设", ""], ["第二预设", "a_second"]]},
                    {"key": "t1", "lab": "文本", "type": "text", "opts": [["ignored", "x"]]},
                    {"key": "bad", "lab": "", "type": "select", "opts": []},
                    {"key": "shot_size", "lab": "景别", "type": "text"},
                    {"key": "n_state", "lab": "状态", "type": "text"},
                    {"key": "posture", "lab": "姿势", "type": "text"},
                    {"key": "n_extra", "lab": "额外", "type": "text"},
                ],
            }],
            "canon": {
                "z_first": {"n_canon": "no", "shot_size": "Delta Shot", "n_state": "Alpha State, alpha state", "empty": "  "},
                "a_second": {"posture": "Kneel, kneel", "n_extra": "Epsilon Extra", "unknown_key": "ShouldNotAppear"},
            },
        }
        obj.update(overrides)
        return obj

    def test_anima_validation_normalization_meta_and_order(self):
        obj = self.fixture()
        text_in = json.dumps(obj, ensure_ascii=False)
        parsed = anima.parse_anima_payload(obj, text_in.encode("utf-8"), "fallback.json")
        view = parsed["view"]
        self.assertTrue(view["imported"])
        self.assertEqual(view["canon_count"], 2)
        meta = view["meta"]
        self.assertEqual(meta["source_file"], "pools.json")
        self.assertNotIn("source_path", meta)
        self.assertEqual(meta["generated_by"], "tools/export_v3_pools.mjs")
        self.assertEqual(meta["source_sha256"], hashlib.sha256(text_in.encode("utf-8")).hexdigest())
        self.assertEqual(meta["source_meta_sha256"], "a" * 64)
        self.assertEqual(meta["source_counters"], {"sections": 2})
        self.assertEqual(meta["counters"], {"sections": 1, "fields": 7, "options": 6, "empty_options": 2, "canon_presets": 2})
        section = view["sections"][0]
        self.assertEqual(len(section["fields"]), 7)
        opts = section["fields"][0]["options"]
        self.assertEqual(opts[0], {"label": "甲", "value": "alpha"})
        self.assertEqual(opts[1], {"label": "不指定", "value": "", "placeholder": True})
        preset_opts = section["fields"][1]["options"]
        self.assertEqual(preset_opts[0]["value"], "delta shot, alpha state")
        self.assertEqual(preset_opts[0]["raw"], "z_first")
        self.assertEqual(preset_opts[1]["value"], "c_missing")
        self.assertTrue(preset_opts[1]["preset_missing"])
        self.assertTrue(preset_opts[2]["placeholder"])
        self.assertEqual(preset_opts[3]["value"], "kneel, epsilon extra")
        self.assertNotIn("shouldnotappear", preset_opts[3]["value"])
        self.assertEqual(parsed["warnings"][0]["code"], "preset_missing")
        self.assertEqual(parsed["warnings"][0]["field_key"], "p1")
        self.assertEqual(section["fields"][2]["options"], [])
        self.assertEqual(section["fields"][2]["type"], "text")
        weird_payload = {
            "schema": "anima-wardrobe-v4/pools@1",
            "sections": [{"id": "s", "title": "T", "fields": [
                {"key": "a", "lab": "A", "type": "weird", "opts": [["x", "y"]]},
                {"key": "b", "lab": "B", "type": "select", "opts": [["x", "y"]]},
            ]}],
        }
        weird = anima.parse_anima_payload(weird_payload, b"{}")
        self.assertEqual(weird["view"]["sections"][0]["fields"][0]["type"], "text")
        self.assertEqual(weird["view"]["sections"][0]["fields"][0]["options"], [])
        self.assertIn({"code": "unknown_type", "section_id": "s", "field_key": "a", "type": "weird"}, weird["warnings"])
        # invalid source_meta_sha256 omitted; unsafe generated_by cleared
        bad_meta = {"schema": "anima-wardrobe-v4/pools@1", "generated_by": "C" + chr(58) + chr(47) + "tmp" + chr(47) + "gen.js",
                    "source_sha256": "nothex!"}
        small = {"schema": "anima-wardrobe-v4/pools@1", "_meta": bad_meta,
                 "sections": [{"id": "s", "title": "T", "fields": [{"key": "k", "lab": "L", "type": "select", "opts": [["a", "b"]]}]}]}
        view2 = anima.parse_anima_payload(small, b"{}", "x.json")["view"]
        self.assertEqual(view2["meta"]["generated_by"], "")
        self.assertNotIn("source_meta_sha256", view2["meta"])
        # ordered JSON persistence (canon key order preserved)
        with self.assertRaises(TagLibraryError) as caught:
            anima.parse_anima_payload({"schema": "bad/no", "sections": []}, b"{}")
        self.assertEqual(caught.exception.code, "bad_param")
        with self.assertRaises(TagLibraryError):
            anima.parse_anima_payload({"schema": "anima-wardrobe-v4/pools@1", "canon": [], "sections": []}, b"{}")
        with self.assertRaises(TagLibraryError):
            anima.parse_anima_payload({"sections": []}, b"{}")
        with self.assertRaises(TagLibraryError):
            anima.parse_anima_payload({"schema": "anima-wardrobe-v4/pools@1", "sections": [{"id": "s", "title": "t", "fields": []}]}, b"{}")

    def test_anima_limits_and_envelope_boundary(self):
        # 5000 options ok, 5001 rejected
        def big(n):
            return {"schema": "anima-wardrobe-v4/pools@1", "sections": [{"id": "s", "title": "T", "fields": [
                {"key": "k", "lab": "L", "type": "select", "opts": [[f"o{i}", f"v{i}"] for i in range(n)]}]}]}
        ok = anima.parse_anima_payload(big(5000), b"{}")
        self.assertEqual(ok["counters"]["options"], 5000)
        with self.assertRaises(TagLibraryError) as caught:
            anima.parse_anima_payload(big(5001), b"{}")
        self.assertEqual((caught.exception.code, caught.exception.status), ("limit_exceeded", 413))
        # input >4MB
        with self.assertRaises(TagLibraryError) as caught:
            self.svc.import_text({"text": "x" * (anima.ANIMA_MAX_INPUT_BYTES + 1), "format": "anima-pools", "dry_run": True})
        self.assertEqual(caught.exception.code, "limit_exceeded")
        # response size counts full envelope incl imported_at; patch constant
        obj = self.fixture()
        text_in = json.dumps(obj, ensure_ascii=False)
        normal = anima.parse_anima_payload(obj, text_in.encode("utf-8"), "x.json")
        exact = len(respond_data(normal["view"])[2])
        with patch.object(anima, "ANIMA_MAX_RESPONSE_BYTES", exact):
            anima.check_response_limit(normal["view"])
        with patch.object(anima, "ANIMA_MAX_RESPONSE_BYTES", exact - 1):
            with self.assertRaises(TagLibraryError) as caught:
                anima.check_response_limit(normal["view"])
            self.assertEqual(caught.exception.status, 413)
            with self.assertRaises(TagLibraryError) as caught2:
                self.svc.import_text({"text": text_in, "format": "anima-pools", "dry_run": True})
            self.assertEqual(caught2.exception.status, 413)
        self.assertEqual(anima.ANIMA_MAX_RESPONSE_BYTES, 4 * 1024 * 1024)

    def test_anima_path_bom_hash_and_ignored_mode_confirm(self):
        imports_dir = self.home / "imports"
        imports_dir.mkdir(parents=True, exist_ok=True)
        obj = {
            "schema": "anima-wardrobe-v4/pools@1",
            "canon": {"c1": {"shot": "Alpha Shot"}},
            "sections": [{"id": "s", "title": "T", "fields": [
                {"key": "shot", "lab": "镜头", "type": "preset", "opts": [["预设", "c1"]]},
            ]}],
        }
        raw = b"\xef\xbb\xbf" + json.dumps(obj, ensure_ascii=False).encode("utf-8")
        bom_file = imports_dir / "bom.json"
        bom_file.write_bytes(raw)
        dry = self.svc.import_path({"path": str(bom_file), "dry_run": True, "mode": "custom-ignored", "confirm_replace": "ignored"})
        self.assertTrue(dry["dry_run"])
        self.assertEqual(dry["counters"]["sections"], 1)
        applied = self.svc.import_path({"path": str(bom_file), "dry_run": False, "mode": "custom-ignored", "confirm_replace": "ignored"})
        self.assertTrue(applied["applied"])
        view = self.svc.get_anima()
        self.assertEqual(view["meta"]["source_file"], "bom.json")
        self.assertEqual(view["meta"]["source_sha256"], hashlib.sha256(raw).hexdigest())
        self.assertEqual(view["sections"][0]["fields"][0]["options"][0]["value"], "alpha shot")

    def test_anima_apply_get_meta_order_replace_and_limit(self):
        obj = self.fixture()
        text_in = json.dumps(obj, ensure_ascii=False)
        dry = self.svc.import_text({"text": text_in, "format": "anima-pools", "dry_run": True, "mode": "weird", "confirm_replace": "ignored"})
        self.assertTrue(dry["dry_run"])
        self.assertFalse(dry["applied"])
        self.assertEqual(dry["warnings"][0]["code"], "preset_missing")
        self.assertEqual(self.svc.get_anima(), {"imported": False, "meta": None, "sections": [], "canon_count": 0})
        applied = self.svc.import_text({"text": text_in, "format": "anima-pools", "dry_run": False, "mode": "replace"})
        self.assertTrue(applied["applied"])
        self.assertNotIn("dry_run_false_confirm", applied)
        conn = sqlite3.connect(str(self.svc.db_path))
        try:
            data_json = conn.execute("SELECT data_json FROM tag_library_anima_pack WHERE id=1").fetchone()[0]
            meta_json = conn.execute("SELECT meta_json FROM tag_library_anima_pack WHERE id=1").fetchone()[0]
        finally:
            conn.close()
        self.assertIn('"z_first"', data_json)
        self.assertLess(data_json.index('"z_first"'), data_json.index('"a_second"'))
        self.assertNotIn("secret", meta_json)
        self.assertNotIn("source_path", meta_json)
        status, headers, env, raw = parse_response(call_route("GET", "anima", role="viewer"))
        self.assertEqual(status, 200)
        self.assertTrue(env["ok"])
        self.assertIsNone(env["error"])
        self.assertEqual(headers.get("Content-Type"), "application/json; charset=utf-8")
        view = env["data"]
        self.assertTrue(view["imported"])
        self.assertEqual(view["meta"]["source_file"], "pools.json")
        raw_text = raw.decode("utf-8")
        self.assertNotIn("secret", raw_text)
        self.assertLess(raw_text.index('"imported"'), raw_text.index('"meta"'))
        self.assertLess(raw_text.index('"meta"'), raw_text.index('"sections"'))
        self.assertLess(raw_text.index('"sections"'), raw_text.index('"canon_count"'))
        self.assertIn('"label": "甲", "value": "alpha"', raw_text)
        conn = sqlite3.connect(str(self.svc.db_path))
        try:
            data_after = conn.execute("SELECT data_json FROM tag_library_anima_pack WHERE id=1").fetchone()[0]
        finally:
            conn.close()
        self.assertLess(data_after.index('"z_first"'), data_after.index('"a_second"'))
        # invalid replacement keeps old pack
        with self.assertRaises(TagLibraryError):
            self.svc.import_text({"text": json.dumps({"schema": "anima-wardrobe-v4/pools@1", "sections": []}), "format": "anima-pools", "dry_run": False})
        self.assertTrue(self.svc.get_anima()["imported"])
        # valid replacement works without confirm_replace
        obj2 = self.fixture()
        obj2["sections"][0]["title"] = "第二版"
        applied2 = self.svc.import_text({"text": json.dumps(obj2, ensure_ascii=False), "format": "anima-pools", "dry_run": False})
        self.assertTrue(applied2["applied"])
        self.assertEqual(self.svc.get_anima()["sections"][0]["title"], "第二版")
        # GET enforces limit too
        with patch.object(anima, "ANIMA_MAX_RESPONSE_BYTES", 100):
            with self.assertRaises(TagLibraryError) as caught:
                self.svc.get_anima()
            self.assertEqual(caught.exception.status, 413)
        # does not affect tags
        self.assertEqual(self.svc.status()["total_tags"], 0)


class LockTests(Base):
    def test_ranking_cache_best_effort_and_refresh_locks(self):
        self.apply_snapshot([
            {"id": 1, "name": "lumine", "post_count": 5000, "category": 4},
        ], translations={}, static={"characterCopyrights": {"lumine": ["genshin_impact"]}})
        lock = FileLock(self.svc.lock_path, timeout=1.0)
        lock.acquire()
        try:
            started = time.time()
            result = self.svc.tags("game", "热门游戏总榜", "game/热门游戏总榜", "1")
            elapsed = time.time() - started
            self.assertLess(elapsed, 1.5)
            self.assertFalse(result["shouldRefreshRanking"])
            self.assertFalse(self.svc.sync_writer)
            conn = sqlite3.connect(str(self.svc.db_path))
            try:
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM tag_library_ranking_cache").fetchone()[0], 0)
            finally:
                conn.close()
            with self.assertRaises(TagLibraryError) as caught:
                self.svc.ranking_refresh("game", "热门游戏总榜", "game/热门游戏总榜", "1")
            self.assertEqual(caught.exception.code, "busy")
            self.assertFalse(self.svc.sync_writer)
        finally:
            lock.release()
        saved = self.svc.tags("game", "热门游戏总榜", "game/热门游戏总榜", "1")
        self.assertEqual(saved["rankingType"], "game")
        conn = sqlite3.connect(str(self.svc.db_path))
        try:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM tag_library_ranking_cache").fetchone()[0], 1)
        finally:
            conn.close()
        # viewer skips cache write
        conn = sqlite3.connect(str(self.svc.db_path))
        try:
            conn.execute("DELETE FROM tag_library_ranking_cache")
            conn.commit()
        finally:
            conn.close()
        with plugins.request_context("viewer", "127.0.0.1"):
            viewer = self.svc.tags("game", "热门游戏总榜", "game/热门游戏总榜", "1")
        self.assertFalse(viewer["shouldRefreshRanking"])
        conn = sqlite3.connect(str(self.svc.db_path))
        try:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM tag_library_ranking_cache").fetchone()[0], 0)
        finally:
            conn.close()
        # refresh failure -> write_failed, sync_writer cleared, old cache unchanged
        first = self.svc.ranking_refresh("game", "热门游戏总榜", "game/热门游戏总榜", "1")
        self.assertIn("items", first)
        conn = sqlite3.connect(str(self.svc.db_path))
        before = conn.execute("SELECT tags_json, last_update_date FROM tag_library_ranking_cache").fetchone()
        conn.close()
        with patch.object(query, "save_ranking_cache_locked", side_effect=RuntimeError("disk")):
            with self.assertRaises(TagLibraryError) as caught:
                self.svc.ranking_refresh("game", "热门游戏总榜", "game/热门游戏总榜", "1")
        self.assertEqual((caught.exception.code, caught.exception.status), ("write_failed", 500))
        self.assertFalse(self.svc.sync_writer)
        conn = sqlite3.connect(str(self.svc.db_path))
        self.assertEqual(conn.execute("SELECT tags_json, last_update_date FROM tag_library_ranking_cache").fetchone(), before)
        conn.close()
        # subsequent job works after failed refresh
        applied = self.svc.import_text({"text": "after\n", "format": "txt", "dry_run": False})
        self.assertEqual(wait_job(self.svc, applied["job_id"])["status"], "done")

    def test_sync_writer_slow_anima_blocks_tag_apply_and_finally_order(self):
        anima_text = json.dumps({"schema": "anima-wardrobe-v4/pools@1", "sections": [{"id": "s", "title": "S", "fields": [{"key": "k", "lab": "K", "type": "select", "opts": [["x", "v"]]}]}]})
        entered = threading.Event()
        release = threading.Event()
        original_guard = self.svc.write_guard
        @contextlib.contextmanager
        def slow_guard(wait):
            with original_guard(wait):
                entered.set()
                release.wait(4)
                yield
        errors = []
        with patch.object(self.svc, "write_guard", side_effect=slow_guard):
            def run_anima():
                try:
                    self.svc.import_text({"text": anima_text, "format": "anima-pools", "dry_run": False})
                except Exception as exc:  # pragma: no cover
                    errors.append(exc)
            thread = threading.Thread(target=run_anima)
            thread.start()
            self.assertTrue(entered.wait(4))
            self.assertTrue(self.svc.sync_writer)
            with self.assertRaises(TagLibraryError) as caught:
                self.svc.import_text({"text": "x\n", "format": "txt", "dry_run": False})
            self.assertEqual(caught.exception.code, "busy")
            self.assertIsNone(self.svc.active_job_id)
            release.set()
            thread.join(5)
        self.assertEqual(errors, [])
        self.assertFalse(self.svc.sync_writer)
        self.assertTrue(self.svc.get_anima()["imported"])
        # subsequent apply succeeds

    def test_reserved_sync_blocks_jobs_and_anima(self):
        # simulate Anima holding sync_writer without slow disk
        self.svc._reserve_sync()
        try:
            with self.assertRaises(TagLibraryError) as caught:
                self.svc.import_text({"text": "x\n", "format": "txt", "dry_run": False})
            self.assertEqual(caught.exception.code, "busy")
            self.assertIsNone(self.svc.active_job_id)
            anima_text = json.dumps({"schema": "anima-wardrobe-v4/pools@1", "sections": [{"id": "s", "title": "S", "fields": [{"key": "k", "lab": "K", "type": "select", "opts": [["x", "v"]]}]}]})
            with self.assertRaises(TagLibraryError) as caught:
                self.svc.import_text({"text": anima_text, "format": "anima-pools", "dry_run": False})
            self.assertEqual(caught.exception.code, "busy")
        finally:
            self.svc._release_sync()
        self.assertFalse(self.svc.sync_writer)


class JobRetentionTests(Base):
    def test_job_expiry_cleanup(self):
        result = self.svc.start_job("reindex", lambda job: {"ok": True}, total=1)
        job_id = result["job_id"]
        got = wait_job(self.svc, job_id)
        self.assertEqual(got["status"], "done")
        with self.svc._job_lock:
            self.svc._jobs[job_id]["created_at"] -= self.svc.JOB_RETENTION_SECONDS + 1
        with self.assertRaises(TagLibraryError) as caught:
            self.svc.get_job(job_id)
        self.assertEqual(caught.exception.code, "not_found")


class HttpTests(Base):
    @classmethod
    def setUpClass(cls):
        cls.admin = secrets.token_hex()
        cls.viewer = secrets.token_hex()
        handler = type("TagLibraryHTTP", (server.Handler,), {"tokens": {cls.admin: "admin", cls.viewer: "viewer"}})
        service = server.BoundedThreadingHTTPServer(("127.0.0.1", 0), handler)
        cls.addClassCleanup(service.server_close)
        cls.port = service.server_port
        cls.origin = "http://127.0.0.1:" + str(cls.port)
        thread = threading.Thread(target=service.serve_forever, daemon=True)
        thread.start()
        cls.addClassCleanup(service.shutdown)

    def request(self, method, path, *, role="admin", body=None, headers=None, peer="127.0.0.1"):
        token = self.admin if role == "admin" else (self.viewer if role == "viewer" else "")
        conn = HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            hdrs = {"Host": f"127.0.0.1:{self.port}"}
            if token:
                hdrs["Cookie"] = "ab_token=" + token
            if body is not None:
                hdrs["Content-Type"] = "application/json"
                if role != "viewer" and "Origin" not in (headers or {}):
                    hdrs["Origin"] = self.origin
            if headers:
                hdrs.update(headers)
            payload = json.dumps(body).encode("utf-8") if body is not None else None
            encoded = quote(path, safe="/?&=%:+-._~")
            conn.request(method, encoded, body=payload, headers=hdrs)
            res = conn.getresponse()
            raw = res.read()
            return res.status, dict(res.getheaders()), raw
        finally:
            conn.close()

    def test_http_envelopes_roles_and_errors(self):
        status, headers, raw = self.request("GET", "/api/tag_library/v1/status", role="viewer")
        self.assertEqual(status, 200)
        body = json.loads(raw)
        self.assertTrue(body["ok"])
        self.assertIsNone(body["error"])
        self.assertEqual(headers.get("Content-Type"), "application/json; charset=utf-8")
        self.assertFalse(body["data"]["can_write"])
        self.assertFalse(body["data"]["local_admin"])
        status, _, raw = self.request("GET", "/api/tag_library/v1/status", role="admin")
        admin_data = json.loads(raw)["data"]
        self.assertTrue(admin_data["can_write"])
        self.assertTrue(admin_data["local_admin"])
        # viewer POST forbidden
        status, headers, raw = self.request("POST", "/api/tag_library/v1/import", role="viewer", body={"text": "a", "dry_run": True})
        self.assertEqual(status, 403)
        body = json.loads(raw)
        self.assertFalse(body["ok"])
        self.assertIsNone(body["data"])
        self.assertEqual(body["error"]["code"], "forbidden")
        self.assertTrue(body["error"]["message"])
        self.assertIn("hint", body["error"])
        self.assertEqual(headers.get("Content-Type"), "application/json; charset=utf-8")
        # bad param 400
        status, _, raw = self.request("GET", "/api/tag_library/v1/subcategories?primary=nope", role="viewer")
        self.assertEqual(status, 400)
        body = json.loads(raw)
        self.assertEqual((body["ok"], body["data"], body["error"]["code"]), (False, None, "bad_param"))
        status, _, raw = self.request("GET", "/api/tag_library/v1/review-states", role="viewer")
        self.assertEqual(status, 400)
        status, _, raw = self.request("GET", "/api/tag_library/v1/decision", role="viewer")
        self.assertEqual(status, 400)
        # jobs only admin; unknown 404
        status, _, raw = self.request("GET", "/api/tag_library/v1/jobs?id=x", role="viewer")
        self.assertEqual(status, 403)
        status, _, raw = self.request("GET", "/api/tag_library/v1/jobs?id=missing", role="admin")
        self.assertEqual(status, 404)
        self.assertEqual(json.loads(raw)["error"]["code"], "not_found")
        # busy 409 when sync_writer is held
        SERVICE._reserve_sync()
        try:
            small_anima = json.dumps({"schema": "anima-wardrobe-v4/pools@1", "sections": [{"id": "s", "title": "T", "fields": [{"key": "k", "lab": "L", "type": "select", "opts": [["a", "b"]]}]}]})
            status, _, raw = self.request("POST", "/api/tag_library/v1/import",
                                          body={"text": small_anima, "format": "anima-pools", "dry_run": False})
            self.assertEqual(status, 409)
            body = json.loads(raw)
            self.assertEqual((body["ok"], body["data"], body["error"]["code"]), (False, None, "busy"))
        finally:
            SERVICE._release_sync()
        # direct plugin route rejects non-loopback for local-only routes
        st, _, env, _ = parse_response(call_route("POST", "import-path", body={"path": "x", "dry_run": True}, remote="203.0.113.5"))
        self.assertEqual((st, env["ok"], env["data"], env["error"]["code"]), (403, False, None, "forbidden"))
        # limit_exceeded 413 via Anima 5001 options
        big_anima = json.dumps({"schema": "anima-wardrobe-v4/pools@1", "sections": [{"id": "s", "title": "T", "fields": [
            {"key": "k", "lab": "L", "type": "select", "opts": [[f"o{i}", f"v{i}"] for i in range(5001)]}]}]})
        status, _, raw = self.request("POST", "/api/tag_library/v1/import", body={"text": big_anima, "format": "anima-pools", "dry_run": True})
        self.assertEqual(status, 413)
        body = json.loads(raw)
        self.assertEqual((body["ok"], body["data"], body["error"]["code"]), (False, None, "limit_exceeded"))
        # send-to-extractor success/mock errors
        with patch.object(plugins, "call_capability", return_value={"plugin": "extractor", "name": "prompt.save",
                "result": {"id": "e1", "library_id": "L1", "added": True, "duplicate": False, "seq": 2, "count": 2}}) as call:
            status, _, raw = self.request("POST", "/api/tag_library/v1/send-to-extractor", body={"tags": [" a ", "a", "b"], "library_id": "L1"})
        self.assertEqual(status, 200)
        data = json.loads(raw)["data"]
        self.assertEqual(data, {"id": "e1", "library_id": "L1", "added": True, "duplicate": False, "count": 2,
                                "tag_count": 2, "text_length": 4, "seq": 2})
        payload = call.call_args[0][1]
        self.assertEqual(payload["text"], "a, b")
        self.assertEqual(payload["library_id"], "L1")
        self.assertEqual(call.call_args[1].get("plugin"), "extractor")
        status, _, raw = self.request("POST", "/api/tag_library/v1/send-to-extractor", body={"tags": [""]})
        self.assertEqual(status, 400)
        self.assertEqual(json.loads(raw)["error"]["code"], "bad_param")
        with patch.object(plugins, "call_capability", side_effect=CliError("capability_not_found", "nope")):
            status, _, raw = self.request("POST", "/api/tag_library/v1/send-to-extractor", body={"tags": ["a"]})
        self.assertEqual(status, 503)
        self.assertEqual(json.loads(raw)["error"]["code"], "extractor_unavailable")
        with patch.object(plugins, "call_capability", side_effect=CliError("bad_param", "bad")):
            status, _, raw = self.request("POST", "/api/tag_library/v1/send-to-extractor", body={"tags": ["a"]})
        self.assertEqual(status, 502)
        self.assertEqual(json.loads(raw)["error"]["code"], "extractor_failed")
        with patch.object(plugins, "call_capability", return_value={"plugin": "extractor", "name": "prompt.libraries",
                "result": {"libraries": [{"id": "L1", "name": "默认", "count": 2}]}}):
            status, _, raw = self.request("GET", "/api/tag_library/v1/extractor/libraries", role="viewer")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(raw)["data"]["libraries"][0]["id"], "L1")
        with patch.object(plugins, "call_capability", side_effect=CliError("capability_not_found", "nope")):
            status, _, raw = self.request("GET", "/api/tag_library/v1/extractor/libraries", role="viewer")
        self.assertEqual(status, 503)
        # ranking refresh route
        status, _, raw = self.request("POST", "/api/tag_library/v1/ranking/refresh", body={"primary": "hair", "sub": "发色 (Hair Colors)"})
        self.assertEqual(status, 400)
        self.assertEqual(json.loads(raw)["error"]["code"], "bad_param")

    def test_http_import_path_local_and_static_serving(self):
        imports_dir = self.home / "imports"
        imports_dir.mkdir(parents=True, exist_ok=True)
        good = imports_dir / "tags.txt"
        good.write_text("alpha\nbeta\n", encoding="utf-8")
        status, _, raw = self.request("POST", "/api/tag_library/v1/import-path", body={"path": str(good), "dry_run": True})
        self.assertEqual(status, 200, raw[:300])
        body = json.loads(raw)
        self.assertTrue(body["ok"])
        self.assertEqual(body["data"]["stats"]["tags_processed"], 2)
        # missing Origin on POST with cookie -> local_browser_only rejects
        status, _, raw = self.request("POST", "/api/tag_library/v1/import-path", body={"path": str(good), "dry_run": True},
                                      headers={"Origin": "http://example.invalid"})
        self.assertEqual(status, 403)
        # outside allowed root path denied
        outside = ROOT / "README.md"
        status, _, raw = self.request("POST", "/api/tag_library/v1/import-path", body={"path": str(outside), "dry_run": True})
        self.assertEqual(status, 403)
        self.assertEqual(json.loads(raw)["error"]["code"], "path_denied")
        # static page CSP + assets
        status, headers, raw = self.request("GET", "/plugin/tag_library/", role="viewer")
        self.assertEqual(status, 200)
        csp = headers.get("Content-Security-Policy", "")
        self.assertIn("script-src 'self'", csp)
        html = raw.decode("utf-8")
        self.assertIn("Content-Security-Policy", html)
        self.assertIn("logic.js", html)
        status, headers, raw = self.request("GET", "/plugin/tag_library/logic.js", role="viewer")
        self.assertEqual(status, 200)
        self.assertIn("javascript", headers.get("Content-Type", ""))
        self.assertNotIn(b".innerHTML =", self.request("GET", "/plugin/tag_library/app.js", role="viewer")[2])

    def test_http_import_apply_job_poll_and_ranking_cache_lock(self):
        # apply via HTTP -> queued -> poll -> done
        payload = {"text": json.dumps({"schema_version": 1, "tags": [{"id": 1, "name": "lumine_(genshin_impact)", "post_count": 5000, "category": 4}],
                                        "static": {"characterCopyrights": {"lumine_(genshin_impact)": ["genshin_impact"]}}}), "dry_run": False}
        status, _, raw = self.request("POST", "/api/tag_library/v1/import", body=payload)
        self.assertEqual(status, 200, raw[:300])
        job_id = json.loads(raw)["data"]["job_id"]
        deadline = time.time() + 8
        job = None
        while time.time() < deadline:
            status, _, raw = self.request("GET", "/api/tag_library/v1/jobs?id=" + job_id)
            job = json.loads(raw)["data"]
            if job["status"] in ("done", "error", "cancelled"):
                break
            time.sleep(0.03)
        self.assertEqual(job["status"], "done")
        self.assertTrue(job["result"]["applied"])
        # GET /tags ranking cache miss under external FileLock: returns quickly without cache write
        lock = FileLock(self.svc.lock_path, timeout=1.0)
        lock.acquire()
        try:
            started = time.time()
            status, _, raw = self.request("GET", "/api/tag_library/v1/tags?primary=game&sub=" + "热门游戏总榜" +
                                          "&taxonomyCategory=" + "game/热门游戏总榜" + "&isPredefined=1")
            elapsed = time.time() - started
            self.assertEqual(status, 200, raw[:300])
            self.assertLess(elapsed, 1.5)
            data = json.loads(raw)["data"]
            self.assertEqual(data["rankingType"], "game")
            self.assertFalse(data["shouldRefreshRanking"])
            self.assertEqual([item["name"] for item in data["items"]], ["lumine_(genshin_impact)"])
            conn = sqlite3.connect(str(self.svc.db_path))
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM tag_library_ranking_cache").fetchone()[0], 0)
            conn.close()
        finally:
            lock.release()
        # refresh route now works
        status, _, raw = self.request("POST", "/api/tag_library/v1/ranking/refresh",
                                      body={"primary": "game", "sub": "热门游戏总榜", "taxonomyCategory": "game/热门游戏总榜", "isPredefined": True})
        self.assertEqual(status, 200, raw[:300])
        data = json.loads(raw)["data"]
        self.assertEqual(data["rankingType"], "game")
        self.assertEqual([item["name"] for item in data["items"]], ["lumine_(genshin_impact)"])
        # reindex job via local route
        status, _, raw = self.request("POST", "/api/tag_library/v1/reindex", body={})
        self.assertEqual(status, 200)
        reindex_id = json.loads(raw)["data"]["job_id"]
        job = None
        deadline = time.time() + 8
        while time.time() < deadline:
            status, _, raw = self.request("GET", "/api/tag_library/v1/jobs?id=" + reindex_id)
            job = json.loads(raw)["data"]
            if job["status"] in ("done", "error", "cancelled"):
                break
            time.sleep(0.03)
        self.assertEqual(job["status"], "done")
        self.assertTrue(job["result"]["reindexed"])


class CliCapabilityTests(Base):
    def test_capabilities_cli_and_gateway_boundary(self):
        self.apply_snapshot([{"id": 1, "name": "blue_hair", "post_count": 100, "category": 0}],
                            translations={"blue_hair": {"translated": "蓝发", "category": "hair", "source": "ai"}})
        caps = [cap["name"] for cap in plugins.capabilities() if cap["plugin"] == "tag_library"]
        self.assertEqual(sorted(caps), ["tag_library.search", "tag_library.stats", "tag_library.structure"])
        self.assertNotIn("import_text", " ".join(caps))
        found = plugins.call_capability("tag_library.search", {"query": "blue", "limit": 5}, plugin="tag_library")
        self.assertEqual(found["result"]["items"][0]["name"], "blue_hair")
        stats = plugins.call_capability("tag_library.stats", {}, plugin="tag_library")["result"]
        self.assertEqual(stats["total_tags"], 1)
        self.assertEqual(stats["seed_version"], 5)
        structure = plugins.call_capability("tag_library.structure", {}, plugin="tag_library")["result"]
        self.assertEqual(len(structure["groups"]), 8)
        gateway_ctx = CONTEXTS.get("agent_gateway")
        self.assertIsNotNone(gateway_ctx)
        gateway = sys.modules[gateway_ctx._package]
        self.assertNotIn(("tag_library", "tag_library.search"), gateway.POLICY)
        self.assertFalse(any(provider == "tag_library" for provider, _name in gateway.POLICY))
        self.assertNotIn("tag_library", gateway.CHILDREN)
        # CLI status/search/import
        from agentbridge import cli
        out = StringIO()
        with contextlib.redirect_stdout(out):
            rc = cli.main(["tag_library", "status"])
        self.assertEqual(rc, 0)
        status_body = json.loads(out.getvalue())
        self.assertTrue(status_body["ok"])
        self.assertEqual(status_body["data"]["total_tags"], 1)
        out = StringIO()
        with contextlib.redirect_stdout(out):
            rc = cli.main(["tag_library", "search", "blue", "--limit", "5"])
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(out.getvalue())["data"]["items"][0]["name"], "blue_hair")
        imports_dir = self.home / "imports"
        imports_dir.mkdir(parents=True, exist_ok=True)
        txt = imports_dir / "cli.txt"
        txt.write_text("cli_tag\n", encoding="utf-8")
        out = StringIO()
        with contextlib.redirect_stdout(out):
            rc = cli.main(["tag_library", "import", str(txt)])
        self.assertEqual(rc, 0)
        dry = json.loads(out.getvalue())
        self.assertTrue(dry["ok"])
        self.assertFalse(dry["data"]["applied"])
        out = StringIO()
        with contextlib.redirect_stdout(out):
            rc = cli.main(["tag_library", "import", str(txt), "--apply"])
        self.assertEqual(rc, 0)
        applied = json.loads(out.getvalue())
        self.assertTrue(applied["data"]["applied"])
        # replace requires --confirm-replace
        out = StringIO()
        with contextlib.redirect_stdout(out):
            rc = cli.main(["tag_library", "import", str(txt), "--mode", "replace", "--apply"])
        self.assertNotEqual(rc, 0)
        self.assertEqual(json.loads(out.getvalue())["error"]["code"], "confirmation_required")
        out = StringIO()
        with contextlib.redirect_stdout(out):
            rc = cli.main(["tag_library", "import", str(txt), "--mode", "replace", "--confirm-replace", "--apply"])
        self.assertEqual(rc, 0)
        self.assertTrue(json.loads(out.getvalue())["data"]["applied"])


if __name__ == "__main__":
    unittest.main()
