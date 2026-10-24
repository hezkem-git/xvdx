#!/usr/bin/env python3
"""One-time, idempotent flat-file migration into content/archive/<year>/.

Moves root-level Markdown content byte-for-byte (no encoding conversion, no
line-ending conversion, no body edits) and generates content/manifest.json.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
from pathlib import Path
from typing import Any

from archive_layout import (
    ARCHIVE_BUCKETS,
    CONTENT_DIR,
    MANIFEST_PATH,
    REPO_ROOT,
    MigrationError,
    archive_relative_path,
    build_manifest,
    build_record,
    is_migration_candidate,
    validate_manifest,
)
from inventory import InventoryError, load_rules


def manifest_text(manifest: dict[str, Any]) -> str:
    """Serialize the manifest with stable key order and UTF-8 text."""
    return json.dumps(manifest, ensure_ascii=False, indent=2) + "\n"


def write_manifest(manifest: dict[str, Any], path: Path = MANIFEST_PATH) -> None:
    """Write content/manifest.json atomically."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(manifest_text(manifest), encoding="utf-8", newline="\n")
        os.replace(tmp, path)
    except OSError as exc:
        raise MigrationError(f"cannot write manifest {path}: {exc}") from exc


def load_existing_manifest(path: Path = MANIFEST_PATH) -> dict[str, Any] | None:
    """Load an existing manifest, returning None when absent."""
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as exc:
        raise MigrationError(f"cannot parse manifest {path}: {exc}") from exc


