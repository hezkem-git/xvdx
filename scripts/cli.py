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

