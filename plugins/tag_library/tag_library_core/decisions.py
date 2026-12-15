"""校对路由与 review-states / decision 精确语义。"""
from __future__ import annotations

import re
import sqlite3

from . import taxonomy
from .text import evidence_fingerprint, trim_shared

DECISION_STATUS = {
    "PENDING": "pending",
    "ADOPTED": "adopted",
    "KEPT": "kept",
    "REJECTED": "rejected",
    "UNDECIDED": "undecided",
    "CANCELLED": "cancelled",
    "EXPIRED": "expired",
    "CONFLICT": "conflict",
}
ALL_DECISION_STATUSES = frozenset(DECISION_STATUS.values())
TERMINAL_STATUSES = frozenset({
    "adopted", "kept", "rejected", "undecided", "cancelled", "expired", "conflict",
})
DISMISSIBLE_STATUSES = frozenset({"rejected", "undecided", "cancelled"})
CLASSIFICATION_RULES_VERSION = 3

REVIEW_PRIORITY = {
    "AUTHORITY_CONFLICT": 0,
    "NEW_OR_CHANGED": 1,
    "STALE_DECISION": 2,
    "SAMPLED": 3,
}

HAIR_EXCLUSION_RES = (
    re.compile(r"(?:^|_)(body|arm|leg|chest|armpit|pubic|facial)_hair(?:_|$)", re.I),
    re.compile(r"(?:^|_)(beard|mustache|moustache|sideburns|stubble)(?:_|$)", re.I),
    re.compile(r"(?:^|_)fur(?:_|$)", re.I),
    re.compile(r"(?:^|_)furry(?:_|$)", re.I),
)


def exclusion_hit(tag_name, category) -> bool:
    if category != "hair" or not isinstance(tag_name, str) or not tag_name:
        return False
    return any(rx.search(tag_name) for rx in HAIR_EXCLUSION_RES)


def fallback_value_used(category: str, card_group: str) -> bool:
    return category == "general" or f"{category}/{card_group}" in taxonomy.FALLBACK_PAIRS


def structurally_valid(category: str) -> bool:
    return category == "general" or category in taxonomy.category_set()


def _is_artist_authority(allowed) -> bool:
    return allowed is not None and len(allowed) == 1 and "artist" in allowed


def _versions_match(existing: dict, current: dict) -> bool:
    return (
        existing.get("rulesVersion") == current.get("rulesVersion")
        and existing.get("evidenceFingerprint") == current.get("evidenceFingerprint")
        and existing.get("baseRevision") == current.get("baseRevision")
    )


def route_review(inp: dict) -> dict:
    allowed = None
    authority = inp.get("authorityCategory")
    if authority is not None:
        allowed = taxonomy.allowed_categories_for(authority)
    decision = inp.get("existingDecision")
    current = inp.get("current") or {}
    authority_conflict = allowed is not None and inp.get("category") not in allowed
    artist_authority = _is_artist_authority(allowed)
    decision_intact = decision is not None and _versions_match(decision, current)
    decision_stale = decision is not None and not _versions_match(decision, current)
    risk_signal = bool(inp.get("evidenceMissing") or inp.get("fallbackValueUsed") or inp.get("modelUncertain"))

    rules = (
        ("artist-authority", None, lambda: artist_authority),
        ("structurally-invalid", None, lambda: not inp.get("structurallyValid")),
        ("authority-conflict", REVIEW_PRIORITY["AUTHORITY_CONFLICT"], lambda: authority_conflict),
        ("conflicting-rules", REVIEW_PRIORITY["AUTHORITY_CONFLICT"],
         lambda: bool(inp.get("conflictingRuleIds"))),
        ("exclusion-hit", REVIEW_PRIORITY["AUTHORITY_CONFLICT"], lambda: bool(inp.get("exclusionHit"))),
        ("new-card-key", REVIEW_PRIORITY["NEW_OR_CHANGED"], lambda: bool(inp.get("isNewCardKey"))),
        ("cross-category-move", REVIEW_PRIORITY["NEW_OR_CHANGED"], lambda: bool(inp.get("crossCategoryMove"))),
        ("alias-inconsistent", REVIEW_PRIORITY["NEW_OR_CHANGED"], lambda: bool(inp.get("aliasInconsistent"))),
        ("new-or-changed", REVIEW_PRIORITY["NEW_OR_CHANGED"], lambda: bool(inp.get("changed"))),
        ("decision-intact", None, lambda: decision_intact and not risk_signal),
        ("stale-decision", REVIEW_PRIORITY["STALE_DECISION"], lambda: decision_stale),
        ("missing-evidence", REVIEW_PRIORITY["STALE_DECISION"], lambda: bool(inp.get("evidenceMissing"))),
        ("fallback-value-used", REVIEW_PRIORITY["STALE_DECISION"], lambda: bool(inp.get("fallbackValueUsed"))),
        ("model-uncertain", REVIEW_PRIORITY["STALE_DECISION"], lambda: bool(inp.get("modelUncertain"))),
    )
    for reason, priority, matches in rules:
        if matches():
            return {"needsReview": priority is not None, "priority": priority, "reason": reason}
    return {
        "needsReview": True,
        "priority": REVIEW_PRIORITY["SAMPLED"],
        "reason": "sampled" if inp.get("sampled") else "unreviewed",
    }


def _js_str(value) -> str:
    if value is None:
        return ""
    if value is True:
        return "true"
    if value is False:
        return "false"
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def _stored_pair(stored_category, stored_card_group):
    category = trim_shared(stored_category)
    card_group = trim_shared(stored_card_group)
    if category == "" or category == "general" or card_group == "":
        return None
    return {"category": category, "cardGroup": card_group}


def _base_revision(category: str, card_group, character_work, revision):
    if isinstance(revision, int) and not isinstance(revision, bool) and revision >= 0:
        return revision
    fields = [
        category if isinstance(category, str) else "",
        card_group if isinstance(card_group, str) else "",
        character_work if isinstance(character_work, str) else "",
    ]
    if any(value != "" for value in fields):
        return None
    return 0


def _decision_from_row(row) -> dict | None:
    status = row["decisionStatus"] if "decisionStatus" in row.keys() else None
    rules_version = row["decisionRulesVersion"] if "decisionRulesVersion" in row.keys() else None
    fingerprint = row["decisionFingerprint"] if "decisionFingerprint" in row.keys() else None
    base_revision = row["decisionBaseRevision"] if "decisionBaseRevision" in row.keys() else None
    if status is None or rules_version is None or fingerprint is None or base_revision is None:
        return None
    if status not in ("kept", "adopted"):
        return None
    return {
        "rulesVersion": rules_version,
        "evidenceFingerprint": fingerprint,
        "baseRevision": int(base_revision) + 1,
    }


def _normalize_review_row(row) -> dict | None:
    category = trim_shared(row["category"] if "category" in row.keys() else None) or "general"
    raw_card_group = row["cardGroup"] if "cardGroup" in row.keys() else None
    card_group = raw_card_group if isinstance(raw_card_group, str) else ""
    character_work = row["characterWork"] if "characterWork" in row.keys() else None
    if not isinstance(character_work, str):
        character_work = ""
    revision_raw = row["classificationRevision"] if "classificationRevision" in row.keys() else None
    base_revision = _base_revision(category, card_group, character_work, revision_raw)
    decision_id = row["decisionId"] if "decisionId" in row.keys() else None
    decision_status = row["decisionStatus"] if "decisionStatus" in row.keys() else None
    decision_rules = row["decisionRulesVersion"] if "decisionRulesVersion" in row.keys() else None
    decision_reason = row["decisionReason"] if "decisionReason" in row.keys() else None
    decision_resolved = row["decisionResolvedAt"] if "decisionResolvedAt" in row.keys() else None
    tag_name = row["tagName"] if "tagName" in row.keys() else ""
    authority = row["danbooruCategory"] if "danbooruCategory" in row.keys() else None
    out = {
        "tagName": tag_name,
        "danbooruCategory": authority,
        "category": row["category"] if "category" in row.keys() else None,
        "cardGroup": row["cardGroup"] if "cardGroup" in row.keys() else None,
        "classificationRevision": revision_raw,
        "characterWork": row["characterWork"] if "characterWork" in row.keys() else None,
        "translated": row["translated"] if "translated" in row.keys() else None,
        "decisionId": decision_id,
        "decisionStatus": decision_status,
        "decisionRulesVersion": decision_rules,
        "decisionFingerprint": row["decisionFingerprint"] if "decisionFingerprint" in row.keys() else None,
        "decisionBaseRevision": row["decisionBaseRevision"] if "decisionBaseRevision" in row.keys() else None,
        "decisionReason": decision_reason,
        "decisionResolvedAt": decision_resolved,
        "reviewed": False,
        "status": decision_status,
        "rulesVersion": decision_rules,
        "reason": decision_reason,
        "resolvedAt": decision_resolved,
        "routeReason": None,
    }
    if base_revision is None:
        return out
    kind = "no-kind" if authority is None else _js_str(authority)
    fingerprint = evidence_fingerprint(kind, character_work)
    stored = {
        "category": category,
        "cardGroup": card_group,
        "classificationRevision": base_revision,
        "characterWork": character_work,
    }
    stored_pair = _stored_pair(stored["category"], stored["cardGroup"])
    changed = (
        stored_pair is None
        or stored_pair["category"] != category
        or stored_pair["cardGroup"] != card_group
    )
    cross_category_move = stored_pair is not None and stored_pair["category"] != category
    existing = _decision_from_row(row)
    current = {
        "rulesVersion": CLASSIFICATION_RULES_VERSION,
        "evidenceFingerprint": fingerprint,
        "baseRevision": base_revision,
    }
    evidence_missing = authority is None
    fallback_used = fallback_value_used(category, card_group)
    route = route_review({
        "tagName": tag_name,
        "category": category,
        "cardGroup": card_group,
        "translated": row["translated"] if "translated" in row.keys() else "",
        "changed": changed,
        "authorityCategory": authority,
        "conflictingRuleIds": [],
        "exclusionHit": exclusion_hit(tag_name, category),
        "isNewCardKey": False,
        "crossCategoryMove": cross_category_move,
        "aliasInconsistent": False,
        "existingDecision": existing,
        "current": current,
        "evidenceMissing": evidence_missing,
        "fallbackValueUsed": fallback_used,
        "modelUncertain": False,
        "structurallyValid": structurally_valid(category),
        "sampled": False,
    })
    out["reviewed"] = route["reason"] == "decision-intact"
    out["routeReason"] = route["reason"]
    return out


_REVIEW_SQL = """
SELECT
  t.name AS tagName,
  t.category AS danbooruCategory,
  tr.category AS category,
  tr.card_group AS cardGroup,
  tr.classification_revision AS classificationRevision,
  tr.character_work AS characterWork,
  tr.translated AS translated,
  d.id AS decisionId,
  d.status AS decisionStatus,
  d.rules_version AS decisionRulesVersion,
  d.evidence_fingerprint AS decisionFingerprint,
  d.base_classification_revision AS decisionBaseRevision,
  d.reason AS decisionReason,
  d.resolved_at AS decisionResolvedAt
FROM tags t
JOIN tag_translations tr ON tr.tag_name = t.name
LEFT JOIN tag_classification_decisions d ON d.id = (
  SELECT id FROM tag_classification_decisions
  WHERE tag_name = t.name
  ORDER BY COALESCE(resolved_at, created_at) DESC, rowid DESC
  LIMIT 1
)
WHERE t.name COLLATE NOCASE IN ({placeholders})
"""


def review_states(db: sqlite3.Connection, names: list) -> list:
    if not names:
        return []
    placeholders = ",".join("?" for _ in names)
    rows = db.execute(_REVIEW_SQL.format(placeholders=placeholders), tuple(names)).fetchall()
    out = []
    for row in rows:
        state = _normalize_review_row(row)
        if state is not None:
            out.append(state)
    return out


def decision_row_to_dict(row) -> dict:
    return {key: row[key] for key in row.keys()}


def get_decision(db: sqlite3.Connection, decision_id: str) -> dict:
    row = db.execute("SELECT * FROM tag_classification_decisions WHERE id = ?", (decision_id,)).fetchone()
    if not row:
        return {"found": False, "decision": None}
    return {"found": True, "decision": decision_row_to_dict(row)}


def parse_timestamp_ms(value):
    return value
