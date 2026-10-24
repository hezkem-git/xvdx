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


def collect_existing_records(
    root: Path,
    rules: dict[str, Any],
    prior_by_path: dict[str, dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Collect manifest entries from already-migrated archive files."""
    prior_by_path = prior_by_path or {}
    records: list[dict[str, Any]] = []
    for bucket in sorted(ARCHIVE_BUCKETS):
        directory = root / "content" / "archive" / bucket
        if not directory.is_dir():
            continue
        for path in sorted(directory.glob("*.md")):
            destination = f"content/archive/{bucket}/{path.name}"
            record = build_record(path, rules, root=root, original_path=path.name)
            prior = prior_by_path.get(destination)
            if prior and prior.get("id"):
                record["id"] = prior["id"]
                record["status"] = prior.get("status", "migrated")
            records.append(record)
    return records


def migrate(root: Path = REPO_ROOT, rules: dict[str, Any] | None = None, dry_run: bool = False) -> dict[str, Any]:
    """Move candidate files and regenerate the manifest.

    Idempotent: re-running on an already migrated tree preserves prior IDs
    from the existing manifest and verifies byte integrity of every entry.
    """
    rules = rules or load_rules()
    root = root.resolve()
    content_dir = root / "content"
    manifest_path = content_dir / "manifest.json"
    existing = load_existing_manifest(manifest_path)
    prior_by_path = {e["path"]: e for e in (existing or {}).get("entries", []) if isinstance(e, dict) and "path" in e}
