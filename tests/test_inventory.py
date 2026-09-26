"""Unit tests for the baseline inventory scanner and its rule validation."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import inventory  # noqa: E402

SAMPLE_BODY = (
    "极速快3怎么顺规律 信誉平台\n"
    "<strong><h1>导师带赚，两期必中: WWW.95HF.VIP 点击注册即可</h1></strong>\n"
    "更新时间：2026年09月06日15时28分20秒\n"
)
SAMPLE_NAME = "2026百度规则：大小单双如何盈利大小单双的骗局--昌邦财经.md"


def make_file(directory: Path, name: str, body: str = SAMPLE_BODY, bom: bool = False, crlf: bool = True) -> Path:
    text = body.replace("\n", "\r\n") if crlf else body
    raw = text.encode("utf-8-sig" if bom else "utf-8")
    path = directory / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(raw)
    return path


class RulesTest(unittest.TestCase):
    def test_default_rules_load(self) -> None:
        rules = inventory.load_rules()
        self.assertEqual(rules["file_extension"], ".md")
        self.assertIn("快3玩法与技巧", rules["themes"])

    def test_missing_config_raises_config_error(self) -> None:
        with self.assertRaises(inventory.ConfigError):
            inventory.load_rules(Path("nonexistent-rules.json"))
