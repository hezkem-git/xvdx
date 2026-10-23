#!/usr/bin/env python3
"""Directory layout, year classification and stable IDs for the Markdown archive.

This module owns *metadata only*: it decides where a root-level Markdown file
belongs, which year bucket it falls into, and what immutable ID it receives.
Content bytes are never rewritten by the migration.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import re
from pathlib import Path
from typing import Any

from inventory import InventoryError, analyze_file, load_rules

REPO_ROOT = Path(__file__).resolve().parent.parent
CONTENT_DIR = REPO_ROOT / "content"
ARCHIVE_DIR = CONTENT_DIR / "archive"
MANIFEST_PATH = CONTENT_DIR / "manifest.json"
SUPPORTED_YEARS = (2025, 2026)
ARCHIVE_BUCKETS = frozenset(str(year) for year in SUPPORTED_YEARS)
EXCLUDED_ROOT_MD = frozenset({"README.md", "CHANGELOG.md"})
ID_NAMESPACE = "xvdx-doc"

# Optional leading digits (including malformed typos such as 2926 or 202)
# followed by an edition label and the actual topic.
YEAR_TOKEN_RE = re.compile(r"^(?P<year>\d{3,4})(?P<rest>.*)$", re.DOTALL)
TYPO_YEAR_CORRECTIONS = {2926: 2026}
ID_SAFE_RE = re.compile(r"[^a-z0-9]+")


class MigrationError(InventoryError):
    """Raised when a migration input or manifest is invalid."""


def archive_relative_path(year: int, filename: str) -> str:
    """Return the POSIX relative path of a file in its year bucket."""
    if year not in SUPPORTED_YEARS:
        raise MigrationError(f"unsupported archive year: {year}")
    if "/" in filename or "\\" in filename or filename in (".", ".."):
        raise MigrationError(f"unsafe filename: {filename}")
    return f"content/archive/{year}/{filename}"
