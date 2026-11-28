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
from risk_classifier import assess_document, load_rules as load_risk_rules

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_RULES = REPO_ROOT / "config" / "content_rules.json"
DEFAULT_ERROR_CODES = REPO_ROOT / "config" / "error_codes.json"
DEFAULT_CONTENT_ROOT = REPO_ROOT / "content"
DEFAULT_INDEX = DEFAULT_CONTENT_ROOT / "index.json"
DEFAULT_RISK_RULES = REPO_ROOT / "config" / "risk_terms.json"
DEFAULT_REVIEW_QUEUE = DEFAULT_CONTENT_ROOT / "review-queue.json"
EXCLUDED_DOCS = frozenset({"README.md", "CHANGELOG.md"})
EXCLUDED_PARTS = frozenset({".git", "__pycache__"})

FRONTMATTER_REQUIRED = ("id", "year", "title", "source", "status")
ALLOWED_STATUS = frozenset({"archived", "migrated", "pending", "quarantined", "review", "archived-review"})
REVIEW_KEYWORDS = ("必中", "稳赚", "带赚", "包赔", "回本", "包赚", "平台官网", "合法吗")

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


def parse_document(
    path: Path,
    root: Path,
    catalog: dict[str, Any],
    rules: dict[str, Any] | None = None,
) -> ParsedDocument:
    """Read, decode, validate and parse one Markdown document."""
    try:
        relative = path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        relative = path.name
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise PipelineError("E011", f"无法读取文件 {path}: {exc}", relative) from exc

    doc = ParsedDocument(path=str(path), relative_path=relative, raw=raw, text="", frontmatter=None, body="", body_line_offset=1, size=len(raw))
    doc.sha256 = hashlib.sha256(raw).hexdigest()
    doc.encoding = "utf-8"
    doc.has_bom = raw.startswith(b"\xef\xbb\xbf")

    if not raw.strip():
        doc.diagnostics.append(make_diagnostic(catalog, "E001", SourceLocation(relative, 1)))
        return doc
    if rules and doc.size > rules.get("limits", {}).get("max_file_bytes", 10**12):
        doc.diagnostics.append(make_diagnostic(catalog, "E009", SourceLocation(relative, 1), f"{doc.size} bytes"))

    try:
        text, doc.has_bom = decode_utf8(raw)
    except PipelineError as exc:
        doc.diagnostics.append(
            make_diagnostic(catalog, "E002", SourceLocation(relative), exc.message)
        )
        return doc
    doc.text = text
    if doc.has_bom:
        doc.diagnostics.append(make_diagnostic(catalog, "W005", SourceLocation(relative, 1)))

    try:
        meta, body, offset, _ = split_frontmatter(text, relative)
    except PipelineError as exc:
        code = exc.code
        doc.diagnostics.append(make_diagnostic(catalog, code, SourceLocation(relative, 1), exc.message))
        return doc

    doc.frontmatter = meta
    doc.body = body
    doc.body_line_offset = offset
    doc.diagnostics.extend(validate_frontmatter(meta, relative, 1, catalog))
    if meta is not None:
        doc.id = str(meta.get("id")) if meta.get("id") else None
        year_value = meta.get("year")
        doc.year = year_value if isinstance(year_value, int) else None
        doc.source = str(meta.get("source")) if meta.get("source") else None

    lines = body.split("\n")
    legacy = LEGACY_TITLE_RE.search(body)
    if legacy:
        doc.legacy_title = legacy.group("title").strip()
    doc.title = str(meta.get("title")).strip() if meta and meta.get("title") else doc.legacy_title
    if doc.legacy_title is None:
        doc.diagnostics.append(make_diagnostic(catalog, "W006", SourceLocation(relative, offset)))

    headings, heading_diags = extract_headings(body, offset, relative, catalog)
    doc.headings = headings
    doc.diagnostics.extend(heading_diags)
    doc.references = extract_references(body, offset, relative)
    return doc


def discover_documents(root: Path, rules: dict[str, Any] | None = None) -> tuple[list[Path], list[Diagnostic] | None]:
    """Find all Markdown content files under root, excluding project docs."""
    if not root.is_dir():
        return [], None
    ext = (rules or {}).get("file_extension", ".md")
    paths = sorted(
        p for p in root.rglob("*")
        if p.is_file()
        and p.name.endswith(ext)
        and p.name not in EXCLUDED_DOCS
        and not (EXCLUDED_PARTS & set(p.parts))
    )
    return paths, []


def resolve_references(
    docs: list[ParsedDocument],
    catalog: dict[str, Any],
) -> list[Diagnostic]:
    """Resolve wiki links, relative paths and doc-ID references across the corpus."""
    by_id: dict[str, ParsedDocument] = {}
    by_path: dict[str, ParsedDocument] = {}
    for doc in docs:
        if doc.id and doc.ok:
            by_id[doc.id] = doc
        by_path[doc.relative_path] = doc
        by_path[doc.path] = doc

    diags: list[Diagnostic] = []
    for doc in docs:
        for ref in doc.references:
            target = ref.target.strip()
            if is_external_url(target) or target.startswith("mailto:"):
                ref.status = "external"
                continue
            raw_target, _, anchor_part = target.partition("#")
            anchor = unquote(anchor_part) if anchor_part else None
            ref.anchor = anchor
            raw_target = unquote(raw_target.strip())
            if not raw_target:
                # Same-document anchor such as [[#heading]].
                match_doc = doc
            elif raw_target.startswith("doc:"):
                match_doc = by_id.get(raw_target[4:])
            elif raw_target.startswith("id:"):
                match_doc = by_id.get(raw_target[3:])
            elif raw_target in by_id:
                match_doc = by_id[raw_target]
            else:
                base = Path(doc.relative_path).parent
                joined = (base / raw_target).as_posix() if not raw_target.startswith("/") else raw_target.lstrip("/")
                normalized = os.path.normpath(joined).replace("\\", "/")
                match_doc = by_path.get(normalized) or by_path.get(raw_target)
                if match_doc is None and raw_target.endswith(".md"):
                    match_doc = by_path.get(raw_target[:-3] + ".md")
            if match_doc is None:
                ref.status = "broken"
                diags.append(
                    make_diagnostic(
                        catalog,
                        "W003",
                        SourceLocation(doc.relative_path, ref.line, ref.column),
                        f"未找到内部引用目标 '{target}'",
                    )
                )
                continue
            ref.resolved_path = match_doc.relative_path
            ref.resolved_id = match_doc.id
            if anchor and not any(h.slug == anchor or h.text == anchor for h in match_doc.headings):
                ref.status = "broken"
                diags.append(
                    make_diagnostic(
                        catalog,
                        "W003",
                        SourceLocation(doc.relative_path, ref.line, ref.column),
                        f"标题锚点 '#{anchor}' 在 {match_doc.relative_path} 中不存在",
                    )
                )
            else:
                ref.status = "resolved"
    return diags


def check_duplicate_ids(docs: list[ParsedDocument], catalog: dict[str, Any]) -> tuple[list[Diagnostic], dict[str, str]]:
    """Report duplicate frontmatter IDs and assign collision-free index keys."""
    seen: dict[str, ParsedDocument] = {}
    diags: list[Diagnostic] = []
    assigned: dict[str, str] = {}
    for doc in docs:
        raw_id = doc.id
        if raw_id and raw_id in seen:
            first = seen[raw_id]
            diags.append(
                make_diagnostic(
                    catalog,
                    "E003",
                    SourceLocation(doc.relative_path, 1, field="id"),
                    f"ID '{raw_id}' 与 {first.relative_path} 冲突",
                )
            )
            unique = f"{raw_id}--{stable_id(doc.relative_path)[-8:]}"
            suffix = 2
            while unique in assigned.values():
                unique = f"{raw_id}--{suffix}"
                suffix += 1
            doc.id = unique
        elif raw_id:
            seen[raw_id] = doc
        else:
            doc.id = doc.id or stable_id(doc.relative_path)
        assigned[doc.relative_path] = doc.id
    return diags, assigned


def build_index(
    root: Path = DEFAULT_CONTENT_ROOT,
    rules_path: Path = DEFAULT_RULES,
    error_codes_path: Path = DEFAULT_ERROR_CODES,
) -> dict[str, Any]:
    """Scan the archive, validate documents and build the complete index report."""
    rules = load_json(rules_path)
    catalog = load_error_catalog(error_codes_path)
    if not root.is_dir():
        raise PipelineError("E011", f"内容根目录不存在: {root}", str(root))
    paths, _ = discover_documents(root, rules)
    docs = [parse_document(p, root, catalog, rules) for p in paths]
    diagnostics: list[Diagnostic] = [d for doc in docs for d in doc.diagnostics]
    dup_diags, _ = check_duplicate_ids(docs, catalog)
    diagnostics.extend(dup_diags)
    diagnostics.extend(resolve_references(docs, catalog))

    diagnostics.sort(
        key=lambda d: (
            d.location.path,
            d.location.line or 0,
            d.location.column or 0,
            d.code,
        )
    )
    errors = [d.to_dict() for d in diagnostics if d.severity == "error"]
    warnings = [d.to_dict() for d in diagnostics if d.severity == "warning"]
    info = [d.to_dict() for d in diagnostics if d.severity == "info"]

    by_year: collections.Counter[str] = collections.Counter()
    by_status: collections.Counter[str] = collections.Counter()
    slug_index: dict[str, list[dict[str, Any]]] = {}
    entries: list[dict[str, Any]] = []
    for doc in docs:
        if doc.year is not None:
            by_year[str(doc.year)] += 1
        if doc.frontmatter:
            by_status[str(doc.frontmatter.get("status", "unknown"))] += 1
        for heading in doc.headings:
            slug_index.setdefault(heading.slug, []).append(
                {
                    "id": doc.id,
                    "path": doc.relative_path,
                    "level": heading.level,
                    "text": heading.text,
                    "line": heading.line,
                }
            )
        entries.append(
            {
                "id": doc.id,
                "path": doc.relative_path,
                "year": doc.year,
                "title": doc.title,
                "source": doc.source,
                "status": doc.frontmatter.get("status") if doc.frontmatter else None,
                "sha256": doc.sha256,
                "bytes": doc.size,
                "encoding": doc.encoding,
                "has_bom": doc.has_bom,
                "legacy_title": doc.legacy_title,
                "headings": [h.to_dict() for h in doc.headings],
                "references": [r.to_dict() for r in doc.references],
                "errors": [d.code for d in doc.diagnostics if d.severity == "error"],
                "warnings": [d.code for d in doc.diagnostics if d.severity == "warning"],
                "valid": doc.ok,
            }
        )

    return {
        "schema_version": "4.0.0",
        "generated_at": dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).isoformat(timespec="seconds"),
        "root": str(root),
        "summary": {
            "documents": len(docs),
            "valid_documents": sum(1 for d in docs if d.ok),
            "headings": sum(len(d.headings) for d in docs),
            "references": sum(len(d.references) for d in docs),
            "resolved_references": sum(1 for d in docs for r in d.references if r.status == "resolved"),
            "broken_references": sum(1 for d in docs for r in d.references if r.status == "broken"),
            "external_references": sum(1 for d in docs for r in d.references if r.status == "external"),
            "errors": len(errors),
            "warnings": len(warnings),
            "info": len(info),
            "by_year": dict(sorted(by_year.items())),
            "by_status": dict(sorted(by_status.items())),
        },
        "errors": errors,
        "warnings": warnings,
        "info": info,
        "slug_index": slug_index,
        "documents": entries,
    }


def write_json(path: Path, data: dict[str, Any]) -> None:
    """Atomically write UTF-8 JSON with LF line endings."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
        os.replace(tmp, path)
    except OSError as exc:
        raise PipelineError("E011", f"无法写入 {path}: {exc}", str(path)) from exc


def format_diagnostic(diag: dict[str, Any]) -> str:
    loc = diag["location"]
    where = loc["path"]
    if "line" in loc:
        where += f":{loc['line']}"
        if "column" in loc:
            where += f":{loc['column']}"
    if "field" in loc:
        where += f" ({loc['field']})"
    detail = f" — {diag['detail']}" if diag.get("detail") else ""
    return f"{diag['severity'].upper()} [{diag['code']} {diag['name']}] {where}: {diag['message']}{detail}"


def render_report(index: dict[str, Any], fmt: str = "markdown") -> str:
    """Render a human-readable report from an index document."""
    summary = index["summary"]
    if fmt == "json":
        return json.dumps(
            {
                "schema_version": index["schema_version"],
                "generated_at": index["generated_at"],
                "summary": summary,
                "errors": index["errors"],
                "warnings": index["warnings"],
            },
            ensure_ascii=False,
            indent=2,
        )
    counts = collections.Counter(d["code"] for d in index["errors"] + index["warnings"] + index["info"])
    lines = [
        "# 内容索引与解析报告",
        "",
        f"- 生成时间：{index['generated_at']}",
        f"- 文档总数：{summary['documents']}（有效 {summary['valid_documents']}）",
        f"- 标题数：{summary['headings']}，内部引用：{summary['resolved_references']} 已解析 / {summary['broken_references']} 失效 / {summary['external_references']} 外部",
        f"- 诊断：错误 {summary['errors']}，警告 {summary['warnings']}，提示 {summary['info']}",
        "",
        "## 诊断码分布",
        "",
        "| 错误码 | 数量 |",
        "| --- | --- |",
    ]
    lines += [f"| {code} | {count} |" for code, count in sorted(counts.items())] or ["| 无 | 0 |"]
    lines += ["", "## 错误与警告明细（最多 50 条）", ""]
    details = index["errors"] + index["warnings"]
    lines += [f"- {format_diagnostic(d)}" for d in details[:50]] or ["- 无诊断问题"]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Markdown parsing and content index core.")
    parser.add_argument("--root", type=Path, default=DEFAULT_CONTENT_ROOT)
    parser.add_argument("--config", type=Path, default=DEFAULT_RULES)
    parser.add_argument("--error-codes", type=Path, default=DEFAULT_ERROR_CODES)
    parser.add_argument("--output", type=Path, default=DEFAULT_INDEX)
    parser.add_argument("--format", choices=("markdown", "json"), default="markdown")
    parser.add_argument("--strict", action="store_true")
    args = parser.parse_args(argv)
    try:
        result = build_index(args.root, args.config, args.error_codes)
        write_json(args.output, result)
    except PipelineError as exc:
        print(f"ERROR [{exc.code}] {exc.message} ({exc.location})", file=sys.stderr)
        return 2
    print(render_report(result, args.format))
    return 1 if args.strict and result["summary"]["errors"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
