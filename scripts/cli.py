#!/usr/bin/env python3
"""Unified CLI for the archival content pipeline.

Subcommands:
  inventory  Scan the raw Markdown corpus and emit baseline statistics.
  lint       Validate parsed documents and emit structured error codes/locations.
  index      Parse headings/references and generate content/index.json.
  report     Render a human-readable report from the generated index.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from content_pipeline import (
    DEFAULT_CONTENT_ROOT,
    DEFAULT_ERROR_CODES,
    DEFAULT_INDEX,
    DEFAULT_RULES,
    PipelineError,
    build_index,
    format_diagnostic,
    load_error_catalog,
    load_json,
    render_report,
    write_json,
)
from inventory import InventoryError, build_inventory, render_summary, write_report

REPO_ROOT = Path(__file__).resolve().parent.parent


def add_common_args(parser: argparse.ArgumentParser, with_root: bool = True) -> None:
    if with_root:
        parser.add_argument("--root", type=Path, default=DEFAULT_CONTENT_ROOT, help="content root directory")
    parser.add_argument("--config", type=Path, default=DEFAULT_RULES, help="path to content_rules.json")
    parser.add_argument("--error-codes", type=Path, default=DEFAULT_ERROR_CODES, help="path to error_codes.json")
    parser.add_argument("--output", type=Path, default=None, help="optional output file")
    parser.add_argument("--strict", action="store_true", help="exit 1 when errors are detected")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="content-cli", description="Unified content parsing and indexing CLI.")
    parser.add_argument("--version", action="version", version="xvdx content pipeline 4.0.0")
    sub = parser.add_subparsers(dest="command", required=True)

    p_inv = sub.add_parser("inventory", help="scan corpus and emit baseline inventory")
    add_common_args(p_inv)
    p_inv.add_argument("--format", choices=("json", "markdown"), default="json")
    p_inv.add_argument("--quiet", action="store_true")

    p_lint = sub.add_parser("lint", help="validate documents and print structured diagnostics")
    add_common_args(p_lint)
    p_lint.add_argument("--format", choices=("text", "json"), default="text")

    p_index = sub.add_parser("index", help="generate content/index.json")
    add_common_args(p_index)
    p_index.set_defaults(output=DEFAULT_INDEX)
    p_index.add_argument("--quiet", action="store_true")

    p_report = sub.add_parser("report", help="render a report from the index")
    add_common_args(p_report, with_root=False)
    p_report.add_argument("--index", type=Path, default=DEFAULT_INDEX, help="path to index.json")
    p_report.add_argument("--format", choices=("markdown", "json"), default="markdown")
    return parser
