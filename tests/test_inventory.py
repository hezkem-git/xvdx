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

    def test_invalid_json_raises_config_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "rules.json"
            path.write_text("{bad json", encoding="utf-8")
            with self.assertRaises(inventory.ConfigError):
                inventory.load_rules(path)

    def test_incomplete_config_raises_config_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "rules.json"
            path.write_text(json.dumps({"version": "1.0.0"}), encoding="utf-8")
            with self.assertRaises(inventory.ConfigError):
                inventory.load_rules(path)

    def test_invalid_regex_raises_config_error(self) -> None:
        rules = inventory.load_rules()
        rules["title_regex"] = "[unterminated"
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "rules.json"
            path.write_text(json.dumps(rules, ensure_ascii=False), encoding="utf-8")
            with self.assertRaises(inventory.ConfigError):
                inventory.load_rules(path)


class FilenameParsingTest(unittest.TestCase):
    def setUp(self) -> None:
        self.rules = inventory.load_rules()

    def test_parse_delimited_filename(self) -> None:
        meta = inventory.parse_filename(SAMPLE_NAME, self.rules)
        self.assertEqual(meta["year"], 2026)
        self.assertEqual(meta["label"], "2026百度规则")
        self.assertEqual(meta["topic"], "大小单双如何盈利大小单双的骗局")
        self.assertEqual(meta["source"], "昌邦财经")
        self.assertTrue(meta["year_valid"])

    def test_parse_filename_without_delimiter(self) -> None:
        meta = inventory.parse_filename("2026 标准科普榜单大发导师--赛场内外.md", self.rules)
        self.assertEqual(meta["label"], "2026标准科普榜单")
        self.assertEqual(meta["topic"], "大发导师")
        self.assertEqual(meta["source"], "赛场内外")

    def test_parse_invalid_separator_count(self) -> None:
        with self.assertRaises(inventory.InventoryError):
            inventory.parse_filename("2026无分隔线.md", self.rules)
        with self.assertRaises(inventory.InventoryError):
            inventory.parse_filename("2026双--分隔--来源.md", self.rules)

    def test_parse_wrong_extension(self) -> None:
        with self.assertRaises(inventory.InventoryError):
            inventory.parse_filename("2026说明--来源.txt", self.rules)

    def test_invalid_year_flagged(self) -> None:
        for name in ("202秒懂实战版：快3--来源.md", "2926科普红利：快3--来源.md", "一分钟了解：快3--来源.md"):
            with self.subTest(name=name):
                meta = inventory.parse_filename(name, self.rules)
                self.assertFalse(meta["year_valid"])


class AnalysisTest(unittest.TestCase):
    def setUp(self) -> None:
        self.rules = inventory.load_rules()

    def test_extract_title(self) -> None:
        self.assertEqual(
            inventory.extract_title(SAMPLE_BODY, self.rules),
            "导师带赚，两期必中: WWW.95HF.VIP 点击注册即可",
        )
        self.assertIsNone(inventory.extract_title("no headline here", self.rules))

    def test_detect_encoding_and_bom(self) -> None:
        self.assertEqual(inventory.detect_encoding("你好".encode("utf-8")), ("utf-8-sig", False))
        self.assertEqual(inventory.detect_encoding("你好".encode("utf-8-sig")), ("utf-8-sig", True))
        self.assertEqual(inventory.detect_encoding("你好".encode("gb18030")), ("gb18030", False))
        self.assertEqual(inventory.detect_encoding(b"\xff\xfe\x00"), ("unknown", False))

    def test_detect_line_ending(self) -> None:
        self.assertEqual(inventory.detect_line_ending(b"a\r\nb"), "CRLF")
        self.assertEqual(inventory.detect_line_ending(b"a\nb"), "LF")
        self.assertEqual(inventory.detect_line_ending(b"abc"), "NONE")

    def test_classify_themes(self) -> None:
        self.assertIn("快3玩法与技巧", inventory.classify_themes("2026快3大小单双和值", self.rules))
        self.assertIn("合规与风险", inventory.classify_themes("2026快3骗局合法吗", self.rules))
        self.assertEqual(inventory.classify_themes("2026无关主题", self.rules), ["其他资讯"])

    def test_analyze_file_metadata_and_warnings(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = make_file(Path(tmp), SAMPLE_NAME, bom=True)
            rec = inventory.analyze_file(path, self.rules)
            self.assertEqual(rec["source"], "昌邦财经")
            self.assertEqual(rec["year"], 2026)
            self.assertEqual(rec["line_ending"], "CRLF")
            self.assertTrue(rec["has_bom"])
            self.assertIn("utf8_bom_present", rec["warnings"])
            self.assertEqual(len(rec["sha256"]), 64)

    def test_analyze_file_missing_title_and_lf(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = make_file(Path(tmp), SAMPLE_NAME, body="plain text", crlf=False)
            rec = inventory.analyze_file(path, self.rules)
            self.assertIsNone(rec["title"])
            self.assertIn("missing_expected_title", rec["warnings"])
            self.assertIn("unexpected_line_ending", rec["warnings"])

    def test_analyze_file_size_limits(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            small = make_file(Path(tmp), SAMPLE_NAME, body="x")
            rec = inventory.analyze_file(small, self.rules)
            self.assertIn("file_smaller_than_minimum", rec["warnings"])

    def test_build_inventory_aggregates_and_duplicates(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            make_file(root, SAMPLE_NAME)
            make_file(root, "2026百科新知：大小单双如何盈利大小单双的骗局--焦点财经.md")
            make_file(root, "202秒懂实战版：快3--包装财经.md", bom=True)
            (root / "notes.txt").write_text("ignored", encoding="utf-8")
            report = inventory.build_inventory(root, self.rules)
            self.assertEqual(report["summary"]["file_count"], 3)
            self.assertEqual(report["summary"]["unique_sources"], 3)
            self.assertEqual(report["summary"]["bom_files"], 1)
            self.assertEqual(report["summary"]["anomaly_count"], 1)
            self.assertTrue(any(d["count"] == 2 for d in report["duplicate_topics"]))
            self.assertIn("utf8_bom_present", report["warning_counts"])

    def test_build_inventory_rejects_missing_root(self) -> None:
        with self.assertRaises(inventory.InventoryError):
            inventory.build_inventory(Path("definitely-not-a-directory-xyz"), self.rules)

    def test_render_and_write_report(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "docs"
            make_file(root, SAMPLE_NAME)
            report = inventory.build_inventory(root, self.rules)
            self.assertIn("500" if False else "1 files", inventory.render_summary(report))
            md = inventory.render_markdown(report)
            self.assertIn("## 汇总", md)
            out = root / "out" / "report.json"
            inventory.write_report(report, out, "json")
            self.assertEqual(json.loads(out.read_text(encoding="utf-8"))["summary"]["file_count"], 1)
            md_out = root / "out" / "report.md"
            inventory.write_report(report, md_out, "markdown")
            self.assertIn("## 年份分布", md_out.read_text(encoding="utf-8"))


class CliTest(unittest.TestCase):
    def test_cli_json_and_strict_failure(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "corpus"
            out = Path(tmp) / "report.json"
            make_file(root, "2926科普红利：快3--衡水财经.md")
            self.assertEqual(inventory.main(["--root", str(root), "--output", str(out), "--quiet"]), 0)
            self.assertTrue(out.is_file())
            self.assertEqual(inventory.main(["--root", str(root), "--strict", "--quiet"]), 1)

    def test_cli_missing_config_returns_two(self) -> None:
        self.assertEqual(inventory.main(["--config", "missing.json", "--quiet"]), 2)


if __name__ == "__main__":
    unittest.main()
