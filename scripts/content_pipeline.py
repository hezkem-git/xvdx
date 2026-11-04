#!/usr/bin/env python3
"""Markdown parsing, heading extraction, internal reference resolution and indexing.

This module is the core of Milestone 4. It is dependency-free and operates on
the archived Chinese Markdown corpus, producing structured diagnostics with
stable error codes and file locations for the unified CLI.
"""

from __future__ import annotations

import argparse
import collections
import datetime as dt
import hashlib
import json
import os
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import unquote

from archive_layout import classify_year, stable_id

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_RULES = REPO_ROOT / "config" / "content_rules.json"
DEFAULT_ERROR_CODES = REPO_ROOT / "config" / "error_codes.json"
DEFAULT_CONTENT_ROOT = REPO_ROOT / "content"
DEFAULT_INDEX = DEFAULT_CONTENT_ROOT / "index.json"
EXCLUDED_DOCS = frozenset({"README.md", "CHANGELOG.md"})
EXCLUDED_PARTS = frozenset({".git", "__pycache__"})

FRONTMATTER_REQUIRED = ("id", "year", "title", "source", "status")
ALLOWED_STATUS = frozenset({"archived", "migrated", "pending", "quarantined", "review"})
REVIEW_KEYWORDS = ("必中", "稳赚", "带赚", "包赔", "回本", "包赚")

# ATX headings, with optional trailing closing hashes, ignoring fenced code blocks.
ATX_HEADING_RE = re.compile(r"^(?P<hashes>#{1,6})(?:\s+|$)(?P<text>.*?)\s*#*\s*$")
LEGACY_TITLE_RE = re.compile(r"^\s*<strong><h1>(?P<title>.*?)</h1></strong>\s*$", re.MULTILINE)
FENCE_RE = re.compile(r"^\s*(?P<ticks>`{3,}|~{3,})")
FRONTMATTER_KEY_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*):\s*(.*)$")
WIKI_LINK_RE = re.compile(r"(?<!!)\[\[(?P<target>[^\[\]|\n]+?)(?:\|(?P<label>[^\[\]\n]+?))?\]\]")
MARKDOWN_LINK_RE = re.compile(
    r"(?<!!)\[(?P<label>[^\[\]\n]*)\]\(\s*(?P<url><[^>\n]+>|[^)\s]+)\s*(?:\"[^\"]*\")?\)"
)
REFERENCE_DEF_RE = re.compile(r"^\s*\[(?P<name>[^\]]+)\]:\s*(?P<url>\S+)")
INLINE_CODE_RE = re.compile(r"`[^`\n]*`")
HTML_TAG_RE = re.compile(r"<[^>\n]+>")
ANCHOR_STRIP_RE = re.compile(r"[\s\u3000\-_.·,，。!！?？\[\]（）()【】|｜:：/\\]+", re.UNICODE)
SLUG_SAFE_RE = re.compile(r"[^a-z0-9\u4e00-\u9fff-]+")


class PipelineError(Exception):
    """Base class for configuration, parsing and IO failures."""

    def __init__(self, code: str, message: str, location: str | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.location = location

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "message": self.message,
            "location": self.location,
        }


@dataclass(frozen=True)
class SourceLocation:
    """Location of a diagnostic within a file."""

    path: str
    line: int | None = None
    column: int | None = None
    field: str | None = None

    def to_dict(self) -> dict[str, Any]:
        result: dict[str, Any] = {"path": self.path}
        if self.line is not None:
            result["line"] = self.line
        if self.column is not None:
            result["column"] = self.column
        if self.field is not None:
            result["field"] = self.field
        return result


@dataclass
class Diagnostic:
    """A structured error or warning with a machine-readable code."""

    code: str
    name: str
    severity: str
    message: str
    location: SourceLocation
    detail: str = ""
    remediation: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "name": self.name,
            "severity": self.severity,
            "message": self.message,
            "detail": self.detail,
            "location": self.location.to_dict(),
            "remediation": self.remediation,
        }


@dataclass
class Heading:
    """One extracted Markdown heading."""

    level: int
    text: str
    slug: str
    line: int
    column: int = 1

    def to_dict(self) -> dict[str, Any]:
        return {
            "level": self.level,
            "text": self.text,
            "slug": self.slug,
            "line": self.line,
            "column": self.column,
        }


@dataclass
class Reference:
    """A parsed internal or external link."""

    raw: str
    kind: str  # "wiki", "markdown", "reference"
    target: str
    label: str
    line: int
    column: int
    resolved_path: str | None = None
    resolved_id: str | None = None
    anchor: str | None = None
    status: str = "pending"  # "resolved", "broken", "external"

    def to_dict(self) -> dict[str, Any]:
        return {
            "raw": self.raw,
            "kind": self.kind,
            "target": self.target,
            "label": self.label,
            "line": self.line,
            "column": self.column,
            "resolved_path": self.resolved_path,
            "resolved_id": self.resolved_id,
            "anchor": self.anchor,
            "status": self.status,
        }


@dataclass
class ParsedDocument:
    """Full parse result for a single Markdown file."""

    path: str
    relative_path: str
    raw: bytes
    text: str
    frontmatter: dict[str, Any] | None
    body: str
    body_line_offset: int
    title: str | None
    legacy_title: str | None
    headings: list[Heading] = field(default_factory=list)
    references: list[Reference] = field(default_factory=list)
    id: str | None = None
    year: int | None = None
    source: str | None = None
    sha256: str = ""
    encoding: str = "utf-8"
    has_bom: bool = False
    size: int = 0
    diagnostics: list[Diagnostic] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not any(d.severity == "error" for d in self.diagnostics)


def load_json(path: Path, code: str = "E012") -> dict[str, Any]:
    """Load a JSON config and validate it is an object."""
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except OSError as exc:
        raise PipelineError(code, f"无法读取配置文件 {path}: {exc}", str(path)) from exc
    except json.JSONDecodeError as exc:
        raise PipelineError(code, f"配置文件 JSON 非法 {path}: {exc}", str(path)) from exc
    if not isinstance(data, dict):
        raise PipelineError(code, f"配置文件根节点必须为对象: {path}", str(path))
    return data


def load_error_catalog(path: Path = DEFAULT_ERROR_CODES) -> dict[str, Any]:
    """Load and validate config/error_codes.json."""
    catalog = load_json(path)
    if not isinstance(catalog.get("codes"), dict):
        raise PipelineError("E012", "error_codes.json 缺少 codes 对象", str(path))
    for code, spec in catalog["codes"].items():
        if not isinstance(spec, dict) or not {"name", "severity", "message"}.issubset(spec):
            raise PipelineError("E012", f"错误码 {code} 定义不完整", str(path))
    return catalog


def make_diagnostic(
    catalog: dict[str, Any],
    code: str,
    location: SourceLocation,
    detail: str = "",
) -> Diagnostic:
    """Create a Diagnostic enriched with metadata from the error catalog."""
    spec = catalog["codes"].get(code)
    if spec is None:
        raise PipelineError("E012", f"未知错误码: {code}", location.path)
    return Diagnostic(
        code=code,
        name=spec["name"],
        severity=spec["severity"],
        message=spec["message"],
        location=location,
        detail=detail,
        remediation=spec.get("remediation", ""),
    )


def decode_utf8(raw: bytes) -> tuple[str, bool]:
    """Strictly decode UTF-8 (BOM allowed). Raise PipelineError on invalid bytes."""
    has_bom = raw.startswith(b"\xef\xbb\xbf")
    try:
        return raw.decode("utf-8-sig" if has_bom else "utf-8"), has_bom
    except UnicodeDecodeError as exc:
        line = raw[: exc.start].count(b"\n") + 1
        column = exc.start - raw.rfind(b"\n", 0, exc.start)
        raise PipelineError(
            "E002",
            f"字节 0x{raw[exc.start]:02x} 无法解码为 UTF-8: {exc.reason}",
            f"line {line}, column {column}",
        ) from exc


def strip_fences(lines: list[str]) -> list[bool]:
    """Return a mask marking lines inside fenced code blocks."""
    in_fence = False
    marker = ""
    mask: list[bool] = []
    for line in lines:
        match = FENCE_RE.match(line)
        if match:
            ticks = match.group("ticks")
            char = ticks[0]
            if not in_fence:
                in_fence = True
                marker = char * min(len(ticks), 3)
                mask.append(True)
                continue
            if char == marker[0] and len(ticks) >= len(marker) and not line[match.end() :].strip():
                in_fence = False
                marker = ""
                mask.append(True)
                continue
        mask.append(in_fence)
    return mask


def slugify(text: str) -> str:
    """Build a deterministic anchor slug from heading text."""
    cleaned = HTML_TAG_RE.sub("", INLINE_CODE_RE.sub("", text))
    cleaned = unquote(cleaned.strip()).strip()
    core = ANCHOR_STRIP_RE.sub("-", cleaned).strip("-").lower()
    core = SLUG_SAFE_RE.sub("", core)
    return core or "section"


def parse_frontmatter_block(block: str, start_line: int, relative_path: str) -> dict[str, Any]:
    """Parse the supported flat YAML frontmatter subset, with line numbers."""
    result: dict[str, Any] = {}
    for offset, raw_line in enumerate(block.splitlines()):
        line_no = start_line + offset
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        match = FRONTMATTER_KEY_RE.match(line)
        if not match:
            raise PipelineError(
                "E006",
                f"不支持的 frontmatter 行: {line!r}",
                f"{relative_path}:{line_no}",
            )
        key, raw_value = match.group(1), match.group(2).strip()
        value: Any
        if raw_value == "true":
            value = True
        elif raw_value == "false":
            value = False
        elif raw_value.startswith("[") and raw_value.endswith("]"):
            inner = raw_value[1:-1].strip()
            value = (
                [item.strip().strip('"').strip("'") for item in inner.split(",") if item.strip()]
                if inner
                else []
            )
        elif re.fullmatch(r"-?\d+", raw_value):
            value = int(raw_value)
        else:
            value = raw_value.strip('"').strip("'")
        if key in result:
            raise PipelineError(
                "E006",
                f"frontmatter 字段 {key} 重复定义",
                f"{relative_path}:{line_no}",
            )
        result[key] = value
    return result


def split_frontmatter(text: str, relative_path: str) -> tuple[dict[str, Any] | None, str, int, bool]:
    """Split YAML frontmatter from body, yielding (meta, body, body_start_line, has_bom)."""
    has_bom = text.startswith("\ufeff")
    clean = text[1:] if has_bom else text
    normalized = clean.replace("\r\n", "\n").replace("\r", "\n")
    lines = normalized.split("\n")
    if not lines or lines[0].strip() != "---":
        return None, normalized, 1, has_bom
    closing = None
    for idx in range(1, len(lines)):
        if lines[idx].strip() == "---":
            closing = idx
            break
    if closing is None:
        raise PipelineError(
            "E005",
            "文档以 '---' 开头但缺少结束分隔符",
            f"{relative_path}:1",
        )
    meta = parse_frontmatter_block("\n".join(lines[1:closing]), 2, relative_path)
    body = "\n".join(lines[closing + 1 :])
    return meta, body, closing + 2, has_bom


def validate_frontmatter(
    meta: dict[str, Any] | None,
    relative_path: str,
    source_line: int,
    catalog: dict[str, Any],
) -> list[Diagnostic]:
    """Validate presence, required fields and field types."""
    diags: list[Diagnostic] = []
    if meta is None:
        return [make_diagnostic(catalog, "E004", SourceLocation(relative_path, 1))]
    for key in FRONTMATTER_REQUIRED:
        if key not in meta or meta[key] in (None, ""):
            diags.append(
                make_diagnostic(
                    catalog,
                    "E007",
                    SourceLocation(relative_path, source_line, field=key),
                    f"缺少必填字段 '{key}'",
                )
            )
    year = meta.get("year")
    if year is not None and not (isinstance(year, int) and 1900 <= year <= 2100):
        diags.append(
            make_diagnostic(
                catalog,
                "E008",
                SourceLocation(relative_path, source_line, field="year"),
                f"year 应为 1900-2100 的整数，实际为 {year!r}",
            )
        )
    status = meta.get("status")
    if status is not None and status not in ALLOWED_STATUS:
        diags.append(
            make_diagnostic(
                catalog,
                "E008",
                SourceLocation(relative_path, source_line, field="status"),
                f"status 应为 {sorted(ALLOWED_STATUS)} 之一，实际为 {status!r}",
            )
        )
    review = meta.get("review_required")
    if review is not None and not isinstance(review, bool):
        diags.append(
            make_diagnostic(
                catalog,
                "E008",
                SourceLocation(relative_path, source_line, field="review_required"),
                f"review_required 应为布尔值，实际为 {review!r}",
            )
        )
    flags = meta.get("risk_flags")
    if flags is not None and not (isinstance(flags, list) and all(isinstance(x, str) for x in flags)):
        diags.append(
            make_diagnostic(
                catalog,
                "E008",
                SourceLocation(relative_path, source_line, field="risk_flags"),
                "risk_flags 应为字符串数组",
            )
        )
    return diags


def extract_headings(body: str, body_line_offset: int, relative_path: str, catalog: dict[str, Any]) -> tuple[list[Heading], list[Diagnostic]]:
    """Extract ATX headings, compute unique slugs and report level skips."""
    lines = body.split("\n")
    fence_mask = strip_fences(lines)
    slugs: dict[str, int] = {}
    headings: list[Heading] = []
    diags: list[Diagnostic] = []
    previous_level = 0
    for idx, line in enumerate(lines):
        if fence_mask[idx]:
            continue
        match = ATX_HEADING_RE.match(line)
        if not match:
            continue
        level = len(match.group("hashes"))
        text = INLINE_CODE_RE.sub("", match.group("text")).strip()
        # Strip inline markdown links to plain label text.
        text = MARKDOWN_LINK_RE.sub(lambda m: m.group("label"), text).strip()
        text = HTML_TAG_RE.sub("", text).strip()
        if not text:
            continue
        line_no = body_line_offset + idx
        if previous_level and level > previous_level + 1:
            diags.append(
                make_diagnostic(
                    catalog,
                    "W001",
                    SourceLocation(relative_path, line_no),
                    f"标题级别从 H{previous_level} 跳至 H{level}",
                )
            )
        previous_level = level
        base = slugify(text)
        count = slugs.get(base, 0) + 1
        slugs[base] = count
        slug = base if count == 1 else f"{base}-{count}"
        if count > 1:
            diags.append(
                make_diagnostic(
                    catalog,
                    "W002",
                    SourceLocation(relative_path, line_no),
                    f"重复标题锚点 '{base}'，生成 '{slug}'",
                )
            )
        headings.append(Heading(level, text, slug, line_no))
    return headings, diags


def extract_references(body: str, body_line_offset: int, relative_path: str) -> list[Reference]:
    """Extract wiki links, inline Markdown links and reference-style definitions."""
    lines = body.split("\n")
    fence_mask = strip_fences(lines)
    refs: list[Reference] = []
    definitions: dict[str, tuple[str, int]] = {}
    for idx, line in enumerate(lines):
        if fence_mask[idx]:
            continue
        line_no = body_line_offset + idx
        for match in REFERENCE_DEF_RE.finditer(line):
            definitions[match.group("name").strip().lower()] = (
                match.group("url").strip().strip("<>"),
                line_no,
            )
        for match in WIKI_LINK_RE.finditer(line):
            target = match.group("target").strip()
            refs.append(
                Reference(
                    raw=match.group(0),
                    kind="wiki",
                    target=target,
                    label=(match.group("label") or target).strip(),
                    line=line_no,
                    column=match.start() + 1,
                )
            )
        for match in MARKDOWN_LINK_RE.finditer(line):
            url = match.group("url").strip().strip("<>")
            refs.append(
                Reference(
                    raw=match.group(0),
                    kind="markdown",
                    target=url,
                    label=match.group("label").strip(),
                    line=line_no,
                    column=match.start() + 1,
                )
            )
    used_labels: set[str] = set()
    for ref in refs:
        if ref.kind == "markdown" and re.fullmatch(r"\[[^\]]+\]", ref.target):
            used_labels.add(ref.target[1:-1].strip().lower())
    for name, (url, line_no) in sorted(definitions.items()):
        if name not in used_labels:
            continue
        refs.append(
            Reference(
                raw=f"[{name}]: {url}",
                kind="reference",
                target=url,
                label=name,
                line=line_no,
                column=1,
            )
        )
    refs.sort(key=lambda r: (r.line, r.column, r.kind))
    return refs


def is_external_url(target: str) -> bool:
    return bool(re.match(r"^(?:[a-zA-Z][a-zA-Z0-9+.-]*:|//)", target))


