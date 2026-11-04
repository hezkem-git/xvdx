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


def emit(payload: str, output: Path | None, suffix: str = ".txt") -> None:
    """Print payload and optionally write it to a file."""
    if output is not None:
        try:
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_text(payload, encoding="utf-8", newline="\n")
        except OSError as exc:
            raise PipelineError("E011", f"无法写入 {output}: {exc}", str(output)) from exc
    sys.stdout.write(payload)


def cmd_inventory(args: argparse.Namespace) -> int:
    try:
        rules = load_json(args.config)
        report = build_inventory(args.root, rules)
    except (InventoryError, PipelineError) as exc:
        code = getattr(exc, "code", "E012")
        print(f"ERROR [{code}] {exc}", file=sys.stderr)
        return 2
    if args.output is not None:
        write_report(report, args.output, args.format)
    if not args.quiet and args.output is None:
        if args.format == "markdown":
            # render_markdown is imported lazily to keep CLI startup lean.
            from inventory import render_markdown
            emit(render_markdown(report), None)
        else:
            emit(json.dumps(report, ensure_ascii=False, indent=2) + "\n", None)
    elif not args.quiet:
        emit(render_summary(report), None)
    return 1 if args.strict and report["summary"]["anomaly_count"] > 0 else 0


def cmd_lint(args: argparse.Namespace) -> int:
    index = build_index(args.root, args.config, args.error_codes)
    diagnostics = index["errors"] + index["warnings"] + index["info"]
    if args.format == "json":
        payload = json.dumps(
            {
                "summary": index["summary"],
                "diagnostics": diagnostics,
            },
            ensure_ascii=False,
            indent=2,
        ) + "\n"
    else:
        payload = "".join(format_diagnostic(d) + "\n" for d in diagnostics)
        if not diagnostics:
            payload = "OK: 未发现诊断问题\n"
        payload += (
            f"共检查 {index['summary']['documents']} 篇文档："
            f"{index['summary']['errors']} 错误，"
            f"{index['summary']['warnings']} 警告，"
            f"{index['summary']['info']} 提示。\n"
        )
    emit(payload, args.output)
    return 1 if args.strict and index["summary"]["errors"] > 0 else 0


def cmd_index(args: argparse.Namespace) -> int:
    index = build_index(args.root, args.config, args.error_codes)
    write_json(args.output, index)
    if not args.quiet:
        emit(render_report(index, "markdown"), None)
    return 1 if args.strict and index["summary"]["errors"] > 0 else 0


def cmd_report(args: argparse.Namespace) -> int:
    try:
        data = load_json(args.index, code="E011")
    except PipelineError as exc:
        print(f"ERROR [{exc.code}] {exc.message}", file=sys.stderr)
        return 2
    if "summary" not in data or "documents" not in data:
        print("ERROR [E011] 索引文件格式无效，缺少 summary 或 documents", file=sys.stderr)
        return 2
    emit(render_report(data, args.format), args.output)
    return 1 if args.strict and data["summary"].get("errors", 0) > 0 else 0


COMMANDS: dict[str, Any] = {
    "inventory": cmd_inventory,
    "lint": cmd_lint,
    "index": cmd_index,
    "report": cmd_report,
}


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return COMMANDS[args.command](args)
    except PipelineError as exc:
        print(f"ERROR [{exc.code}] {exc.message} ({exc.location})", file=sys.stderr)
        return 3
    except KeyboardInterrupt:
        print("interrupted", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
