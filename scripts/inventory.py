#!/usr/bin/env python3
"""Baseline inventory and content checker for the Markdown archive.

Reads rules from config/content_rules.json, scans the archive root, and emits
a structured report covering counts, encodings, titles, years, sources, theme
clusters and duplicate topic signatures. No third-party dependencies.
"""

from __future__ import annotations

import argparse
import collections
import datetime as dt
import hashlib
import json
import re
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG = REPO_ROOT / "config" / "content_rules.json"
REQUIRED_CONFIG_KEYS = ("version", "content_root", "file_extension", "filename", "title_regex", "themes", "limits")


class InventoryError(Exception):
    """Base error for configuration and input validation failures."""


class ConfigError(InventoryError):
    """Raised when the rules file is missing, malformed or incomplete."""


def load_rules(config_path: Path = DEFAULT_CONFIG) -> dict[str, Any]:
    """Load and validate the JSON rule set."""
    try:
        raw = config_path.read_text(encoding="utf-8-sig")
    except OSError as exc:
        raise ConfigError(f"cannot read config {config_path}: {exc}") from exc
    try:
        rules = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ConfigError(f"invalid JSON in {config_path}: {exc}") from exc
    if not isinstance(rules, dict):
        raise ConfigError("config root must be a JSON object")
    missing = [key for key in REQUIRED_CONFIG_KEYS if key not in rules]
    if missing:
        raise ConfigError(f"config missing required keys: {', '.join(missing)}")
    for key in ("title_regex",):
        try:
            re.compile(rules[key])
        except (TypeError, re.error) as exc:
            raise ConfigError(f"invalid regex for '{key}': {exc}") from exc
    fn = rules["filename"]
    if not isinstance(fn, dict) or not fn.get("separator"):
        raise ConfigError("config.filename.separator must be a non-empty string")
    try:
        re.compile(fn["year_regex"])
    except (KeyError, TypeError, re.error) as exc:
        raise ConfigError(f"invalid filename.year_regex: {exc}") from exc
    limits = rules["limits"]
    if not isinstance(limits, dict) or limits.get("max_file_bytes", 0) <= 0:
        raise ConfigError("config.limits.max_file_bytes must be positive")
    if not isinstance(rules["themes"], dict):
        raise ConfigError("config.themes must be an object")
    return rules


def detect_encoding(raw: bytes) -> tuple[str, bool]:
    """Return (encoding label, has_utf8_bom) without failing on unknown bytes."""
    has_bom = raw.startswith(b"\xef\xbb\xbf")
    for label, codec in (("utf-8-sig", "utf-8-sig"), ("gb18030", "gb18030")):
        try:
            raw.decode(codec)
            return label, has_bom
        except UnicodeDecodeError:
            continue
    return "unknown", has_bom


def detect_line_ending(raw: bytes) -> str:
    if b"\r\n" in raw:
        return "CRLF"
    if b"\n" in raw:
        return "LF"
    return "NONE"


def split_label_and_topic(topic: str, delimiters: list[str], max_label_chars: int) -> tuple[str, str]:
    """Split the editorial label prefix from the actual topic body.

    Some filenames omit the delimiter after the year/edition label, e.g.
    '2026 标准科普榜单大发导师--来源.md'. A short leading textual prefix
    followed by a known keyword marks the label boundary in that case.
    """
    cut = len(topic)
    for delim in delimiters:
        idx = topic.find(delim)
        if idx != -1:
            cut = min(cut, idx)
    if cut < len(topic):
        return topic[:cut].strip(), topic[cut + 1 :].strip()
    words = ["快3", "大发", "大小单双", "和值", "倍投", "彩票", "平台", "导师", "app", "官网"]
    for pos in range(1, min(max_label_chars, len(topic)) + 1):
        if any(topic[pos:].lower().startswith(w.lower()) for w in words):
            return topic[:pos].strip(), topic[pos:].strip()
    return "", topic.strip()


def normalize_topic(text: str) -> str:
    """Normalize punctuation and whitespace for topic-signature comparison."""
    core = re.sub(r"[\s\u3000\-_.·,，。!！?？\[\]（）()]+", "", text)
    return core or text.strip()


def parse_filename(name: str, rules: dict[str, Any]) -> dict[str, Any]:
    """Split '<year+label><topic>--<source>.md' into structured fields."""
    ext = rules["file_extension"]
    fn = rules["filename"]
    sep = fn["separator"]
    if not name.endswith(ext):
        raise InventoryError(f"unexpected extension: {name}")
    stem = name[: -len(ext)]
    parts = stem.split(sep)
    if len(parts) != 2 or not parts[0].strip() or not parts[1].strip():
        raise InventoryError(f"filename must contain exactly one '{sep}' separating prefix and source: {name}")

    prefix, source = parts[0].strip(), parts[1].strip()
    match = re.match(fn["year_regex"], prefix)
    year: int | None = int(match.group("year")) if match and "year" in match.groupdict() else None
    label = prefix[: match.end()] if match else ""
    rest = prefix[match.end() :].strip() if match else prefix
    editorial_label, topic_body = split_label_and_topic(
        rest, fn.get("label_delimiters", []), fn.get("max_label_chars", 16)
    )
    if editorial_label:
        label = f"{label}{editorial_label}".strip()
    year_min, year_max = fn["year_min"], fn["year_max"]
    year_valid = year is not None and year_min <= year <= year_max
    return {
        "prefix": prefix,
        "label": label,
        "topic": topic_body,
        "topic_signature": normalize_topic(topic_body),
        "source": source,
        "year": year,
        "year_valid": year_valid,
    }


def extract_title(text: str, rules: dict[str, Any]) -> str | None:
    """Extract the embedded HTML-style headline used by this corpus."""
    pattern = re.compile(rules["title_regex"], re.MULTILINE)
    for line in text.splitlines():
        match = pattern.match(line)
        if match:
            return (match.groupdict().get("title") or match.group(1)).strip()
    return None

