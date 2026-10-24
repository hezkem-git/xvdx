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


def classify_year(name: str, rules: dict[str, Any] | None = None) -> int:
    """Determine the archive year bucket from a filename.

    Validated years in `rules.filename.year_min..year_max` are used verbatim.
    Known typo years (e.g. 2926) are normalized to their intended year; files
    without a usable year token fall back to 2026 without altering the filename.
    """
    rules = rules or load_rules()
    fn = rules["filename"]
    year_min, year_max = int(fn["year_min"]), int(fn["year_max"])
    match = YEAR_TOKEN_RE.match(name)
    if not match:
        return max(SUPPORTED_YEARS)
    year = int(match.group("year"))
    if year in TYPO_YEAR_CORRECTIONS:
        return TYPO_YEAR_CORRECTIONS[year]
    if year_min <= year <= year_max:
        return year
    return max(SUPPORTED_YEARS)


def stable_id(original_path: str) -> str:
    """Derive a stable, immutable identifier from the original relative path.

    Because later milestones may annotate or transform file bodies, the ID is
    intentionally independent of file content. The hash disambiguates filenames
    that normalize to the same ASCII slug.
    """
    if not original_path:
        raise MigrationError("stable_id requires a non-empty original_path")
    stem = Path(original_path).stem
    slug = ID_SAFE_RE.sub("-", stem.lower()).strip("-")[:48].strip("-") or "document"
    digest = hashlib.sha256(f"{ID_NAMESPACE}:{original_path}".encode("utf-8")).hexdigest()[:12]
    return f"{slug}-{digest}"


def is_migration_candidate(path: Path, root: Path = REPO_ROOT) -> bool:
    """True for root-level Markdown content files (excluding project docs)."""
    return (
        path.is_file()
        and path.parent.resolve() == root.resolve()
        and path.suffix.lower() == ".md"
        and path.name not in EXCLUDED_ROOT_MD
    )


def extract_source(name: str, rules: dict[str, Any] | None = None) -> str:
    """Extract the publication/source field from `<topic>--<source>.md`."""
    rules = rules or load_rules()
    sep = rules["filename"]["separator"]
    stem = Path(name).stem
    if sep in stem:
        source = stem.rsplit(sep, 1)[1].strip()
        if source:
            return source
    return "未标注来源"


def build_record(
    path: Path,
    rules: dict[str, Any] | None = None,
    root: Path = REPO_ROOT,
    original_path: str | None = None,
) -> dict[str, Any]:
    """Build one manifest entry from a root or archived file without modifying it."""
    rules = rules or load_rules()
    if not path.is_file() or path.suffix.lower() != ".md":
        raise MigrationError(f"not a Markdown file: {path}")
    original_path = original_path or path.name
    year = classify_year(original_path, rules)
    analysis = analyze_file(path, rules)
    title = analysis["title"] or Path(original_path).stem
    destination_name = original_path if "/" not in original_path else path.name
    return {
        "id": stable_id(original_path),
        "original_path": original_path,
        "path": archive_relative_path(year, destination_name),
        "year": year,
        "title": title,
        "source": analysis["source"] or extract_source(original_path, rules),
        "status": "migrated",
        "sha256": analysis["sha256"],
        "bytes": analysis["bytes"],
    }


def build_manifest(records: list[dict[str, Any]], generated_at: str | None = None) -> dict[str, Any]:
    """Assemble the manifest document from sorted records."""
    ordered = sorted(records, key=lambda r: (r["year"], r["original_path"]))
    ids = [r["id"] for r in ordered]
    paths = [r["original_path"] for r in ordered]
    destinations = [r["path"] for r in ordered]
    if len(set(ids)) != len(ids):
        raise MigrationError("duplicate stable ID detected in manifest")
    if len(set(paths)) != len(paths):
        raise MigrationError("duplicate original_path detected in manifest")
    if len(set(destinations)) != len(destinations):
        raise MigrationError("duplicate destination path detected in manifest")
    for record in ordered:
        if record["status"] not in ("migrated", "pending", "quarantined"):
            raise MigrationError(f"invalid status: {record['status']}")
    return {
        "schema_version": "2.0.0",
        "generated_at": generated_at
        or dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).isoformat(timespec="seconds"),
        "summary": {
            "total": len(ordered),
            "by_year": {
                str(year): sum(1 for r in ordered if r["year"] == year) for year in SUPPORTED_YEARS
            },
            "by_status": {
                status: sum(1 for r in ordered if r["status"] == status)
                for status in ("migrated", "pending", "quarantined")
            },
        },
        "entries": ordered,
    }


def validate_manifest(manifest: dict[str, Any], root: Path = REPO_ROOT) -> list[str]:
    """Validate manifest structure and verify migrated files exist with exact bytes.

    Returns a list of human-readable problems (empty when valid).
    """
    problems: list[str] = []
    if not isinstance(manifest, dict) or not isinstance(manifest.get("entries"), list):
        return ["manifest must be an object containing an 'entries' array"]
    seen_ids: set[str] = set()
    seen_originals: set[str] = set()
    seen_paths: set[str] = set()
    required = ("id", "original_path", "path", "year", "title", "source", "status", "sha256", "bytes")
    for index, entry in enumerate(manifest["entries"]):
        label = f"entry[{index}]"
        if not isinstance(entry, dict):
            problems.append(f"{label}: expected object")
            continue
        for key in required:
            if key not in entry or entry[key] in (None, ""):
                problems.append(f"{label}: missing required field '{key}'")
        if any(problem.startswith(label) for problem in problems[-len(required) :]):
            continue
        if entry["id"] in seen_ids:
            problems.append(f"{label}: duplicate id {entry['id']}")
        seen_ids.add(entry["id"])
        if entry["original_path"] in seen_originals:
            problems.append(f"{label}: duplicate original_path {entry['original_path']}")
        seen_originals.add(entry["original_path"])
        if entry["path"] in seen_paths:
            problems.append(f"{label}: duplicate destination path {entry['path']}")
        seen_paths.add(entry["path"])
        if entry["year"] not in SUPPORTED_YEARS:
            problems.append(f"{label}: unsupported year {entry['year']}")
        if entry["status"] not in ("migrated", "pending", "quarantined"):
            problems.append(f"{label}: invalid status {entry['status']}")
        if entry["status"] != "migrated":
            continue
        expected_rel = archive_relative_path(entry["year"], Path(entry["original_path"]).name)
        if entry["path"] != expected_rel:
            problems.append(f"{label}: path {entry['path']} does not match expected {expected_rel}")
        target = root / entry["path"]
        if not target.is_file():
            problems.append(f"{label}: missing migrated file {entry['path']}")
            continue
        raw = target.read_bytes()
        digest = hashlib.sha256(raw).hexdigest()
        if digest != entry["sha256"] or len(raw) != entry["bytes"]:
            problems.append(f"{label}: content checksum mismatch for {entry['path']}")
        if stable_id(entry["original_path"]) != entry["id"]:
            problems.append(f"{label}: stable ID does not match original_path")
    return problems
