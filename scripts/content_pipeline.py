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
