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

    records: list[dict[str, Any]] = collect_existing_records(root, rules, prior_by_path)
    root_files = sorted(p for p in root.iterdir() if is_migration_candidate(p, root))
    moved = 0
    for path in root_files:
        record = build_record(path, rules, root=root)
        destination = root / record["path"]
        if destination.exists():
            raise MigrationError(
                f"destination already exists for root file {path.name}: {record['path']}"
            )
        if not dry_run:
            destination.parent.mkdir(parents=True, exist_ok=True)
            os.replace(path, destination)
        moved += 1
        records.append(record)

    manifest = build_manifest(
        records,
        generated_at=dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).isoformat(timespec="seconds"),
    )
    if not dry_run:
        write_manifest(manifest, manifest_path)
        problems = validate_manifest(manifest, root)
        if problems:
            raise MigrationError("manifest validation failed: " + "; ".join(problems[:5]))
    return {"manifest": manifest, "moved": moved, "dry_run": dry_run}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Migrate root Markdown files into content/archive/<year>/.")
    parser.add_argument("--root", type=Path, default=REPO_ROOT, help="repository root")
    parser.add_argument("--config", type=Path, default=None, help="path to content_rules.json")
    parser.add_argument("--dry-run", action="store_true", help="compute manifest without moving files")
    parser.add_argument("--check", action="store_true", help="only validate existing manifest and archived files")
    parser.add_argument("--quiet", action="store_true", help="suppress console summary")
    args = parser.parse_args(argv)

    try:
        rules = load_rules(args.config) if args.config else load_rules()
        if args.check:
            manifest = load_existing_manifest(args.root / "content" / "manifest.json")
            if manifest is None:
                raise MigrationError("manifest not found; run migration first")
            problems = validate_manifest(manifest, args.root)
            if problems:
                for problem in problems[:20]:
                    print(f"error: {problem}", file=sys.stderr)
                return 1
            if not args.quiet:
                print(f"manifest OK: {len(manifest['entries'])} entries verified")
            return 0
        result = migrate(args.root, rules, dry_run=args.dry_run)
    except (InventoryError, MigrationError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    if not args.quiet:
        summary = result["manifest"]["summary"]
        verb = "would move" if result["dry_run"] else "moved"
        print(
            f"{verb} {result['moved']} root Markdown files; "
            f"manifest total {summary['total']} "
            f"(2025: {summary['by_year']['2025']}, 2026: {summary['by_year']['2026']})"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
