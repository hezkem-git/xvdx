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


