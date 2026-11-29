#!/usr/bin/env python3
"""High-risk expression detection, manual review queue and publication gate.

The classifier reads rules from config/risk_terms.json (never generates
promotional copy), tags documents with deterministic risk flags, produces a
human review queue at content/review-queue.json, and enforces a publication
gate on indexed documents.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import sys
import unicodedata
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_RULES = REPO_ROOT / "config" / "risk_terms.json"
DEFAULT_INDEX = REPO_ROOT / "content" / "index.json"
DEFAULT_QUEUE = REPO_ROOT / "content" / "review-queue.json"

ZERO_WIDTH_RE = re.compile(r"[\u200b-\u200f\u202a-\u202e\u2060-\u206f\ufeff]")
COMBINING_RE = re.compile(r"[\u0300-\u036f\u1ab0-\u1aff\u20d0-\u20ff]")
WHITESPACE_RE = re.compile(r"\s+")
TOKEN_RE = re.compile(r"(?P<prefix>[^\u4e00-\u9fffA-Za-z0-9]{0,2})(?P<body>[\u4e00-\u9fff]+|[0-9]+%?|[A-Za-z]+)")
ALLOWED_STATUSES = frozenset({"archived", "migrated", "pending", "quarantined", "review", "archived-review"})


class RiskConfigError(ValueError):
    """Raised when config/risk_terms.json is invalid or incomplete."""


class RiskInputError(ValueError):
    """Raised when an input payload (index, queue, text) is invalid."""


def load_json(path: Path, code: str = "E012") -> dict[str, Any]:
    """Load a UTF-8 JSON object with strict error reporting."""
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RiskConfigError(f"无法读取 JSON {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise RiskConfigError(f"JSON 根节点必须为对象: {path}")
    return data


def normalize_text(text: str) -> str:
    """Fold lookalike obfuscation (fullwidth, mathematical digits, combining marks, zero-width chars)."""
    if not isinstance(text, str):
        raise RiskInputError("待检测文本必须为字符串")
    nfkc = unicodedata.normalize("NFKC", text).casefold()
    no_zw = ZERO_WIDTH_RE.sub("", nfkc)
    no_marks = COMBINING_RE.sub("", no_zw)
    return WHITESPACE_RE.sub("", no_marks)


def compile_term(term: str) -> str:
    """Compile a literal term into a regex allowing whitespace/obfuscation separators."""
    return r"[\s\W_]{0,3}".join(re.escape(ch) for ch in normalize_text(term))


def validate_rules(spec: dict[str, Any]) -> dict[str, Any]:
    """Validate rule schema, severity ordering and regex syntax."""
    for key in ("schema_version", "categories", "severity_order", "gate", "index_status"):
        if key not in spec:
            raise RiskConfigError(f"risk_terms.json 缺少必填字段: {key}")
    if not isinstance(spec["categories"], list) or not spec["categories"]:
        raise RiskConfigError("categories 必须为非空数组")
    if not isinstance(spec["severity_order"], list) or not spec["severity_order"]:
        raise RiskConfigError("severity_order 必须为非空数组")
    order = spec["severity_order"]
    if spec["gate"].get("auto_generate_promotional_copy") is not False:
        raise RiskConfigError("gate.auto_generate_promotional_copy 必须为 false")
    seen_ids: set[str] = set()
    for index, category in enumerate(spec["categories"]):
        if not isinstance(category, dict):
            raise RiskConfigError(f"categories[{index}] 必须为对象")
        cid = category.get("id")
        label = category.get("label")
        severity = category.get("severity")
        terms = category.get("terms")
        patterns = category.get("patterns", [])
        if not isinstance(cid, str) or not cid or cid in seen_ids:
            raise RiskConfigError(f"categories[{index}].id 缺失或重复: {cid!r}")
        seen_ids.add(cid)
        if not isinstance(label, str) or not label:
            raise RiskConfigError(f"categories[{index}].label 缺失")
        if severity not in order:
            raise RiskConfigError(f"categories[{index}].severity 不在 severity_order 中: {severity!r}")
        if not isinstance(terms, list) or not terms or not all(isinstance(t, str) and t for t in terms):
            raise RiskConfigError(f"categories[{index}].terms 必须为非空字符串数组")
        if not isinstance(patterns, list) or not all(isinstance(p, str) for p in patterns):
            raise RiskConfigError(f"categories[{index}].patterns 必须为字符串数组")
        for raw in patterns:
            try:
                re.compile(normalize_text(raw))
            except re.error as exc:
                raise RiskConfigError(f"categories[{index}] 正则非法 {raw!r}: {exc}") from exc
    return spec


def load_rules(path: Path = DEFAULT_RULES) -> dict[str, Any]:
    """Load and validate the risk term configuration."""
    return validate_rules(load_json(path))


def compile_rules(spec: dict[str, Any]) -> list[dict[str, Any]]:
    """Return deterministic matching rules ordered by severity (critical first)."""
    severity_rank = {name: i for i, name in enumerate(spec["severity_order"])}
    compiled: list[dict[str, Any]] = []
    for category in spec["categories"]:
        sources: list[tuple[str, str]] = [("term", term) for term in category["terms"]]
        sources.extend(("pattern", pat) for pat in category.get("patterns", []))
        regexes: list[re.Pattern[str]] = []
        literals: list[str] = []
        for kind, raw in sources:
            norm = normalize_text(raw)
            if not norm:
                continue
            expr = compile_term(raw) if kind == "term" else norm
            try:
                regexes.append(re.compile(expr))
            except re.error as exc:
                raise RiskConfigError(f"无法编译规则 {category['id']} 中的 {raw!r}: {exc}") from exc
            if kind == "term":
                literals.append(norm)
        compiled.append(
            {
                "id": category["id"],
                "label": category["label"],
                "severity": category["severity"],
                "rank": severity_rank[category["severity"]],
                "disposition": category.get("disposition", ""),
                "literals": sorted(set(literals), key=lambda s: (-len(s), s)),
                "regexes": regexes,
            }
        )
    compiled.sort(key=lambda rule: (-rule["rank"], rule["id"]))
    return compiled


def assess_text(text: str, rules: dict[str, Any] | None = None) -> dict[str, Any]:
    """Assess raw text (title + body) and return flags, severity, matches and disposition.

    Returns a JSON-serializable assessment; no promotional copy is generated.
    """
    spec = rules or load_rules()
    compiled = compile_rules(spec)
    normalized = normalize_text(text)
    matches: list[dict[str, Any]] = []
    flags: list[str] = []
    dispositions: list[str] = []
    severity: str | None = None
    rank = -1
    for rule in compiled:
        hits: list[str] = []
        for literal in rule["literals"]:
            if literal in normalized and literal not in hits:
                hits.append(literal)
        for regex in rule["regexes"]:
            for found in regex.findall(normalized):
                token = found if isinstance(found, str) else str(found)
                if token and token not in hits:
                    hits.append(token)
        if hits:
            flags.append(rule["id"])
            matches.append(
                {
                    "category": rule["id"],
                    "label": rule["label"],
                    "severity": rule["severity"],
                    "terms": sorted(hits, key=lambda s: (-len(s), s))[:12],
                }
            )
            if rule["disposition"] and rule["disposition"] not in dispositions:
                dispositions.append(rule["disposition"])
            if rule["rank"] > rank:
                rank = rule["rank"]
                severity = rule["severity"]
    flags.sort()
    return {
        "risk_flags": flags,
        "severity": severity or "none",
        "review_required": bool(flags),
        "matches": matches,
        "disposition": " ".join(dispositions) if dispositions else spec["default_disposition"],
    }
