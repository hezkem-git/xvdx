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


