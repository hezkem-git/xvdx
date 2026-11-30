#!/usr/bin/env python3
"""High-risk expression detection, manual review queue and publication gate.

The classifier reads rules from config/risk_terms.json (never generates
promotional copy), tags documents with deterministic risk flags, produces a
human review queue at content/review-queue.json, and enforces a publication
gate on indexed documents.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import sys
import unicodedata
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_RULES = REPO_ROOT / "config" / "risk_terms.json"
DEFAULT_INDEX = REPO_ROOT / "content" / "index.json"
DEFAULT_QUEUE = REPO_ROOT / "content" / "review-queue.json"

ZERO_WIDTH_RE = re.compile(r"[\u200b-\u200f\u202a-\u202e\u2060-\u206f\ufeff]")
COMBINING_RE = re.compile(r"[\u0300-\u036f\u1ab0-\u1aff\u20d0-\u20ff]")
WHITESPACE_RE = re.compile(r"\s+")
TOKEN_RE = re.compile(r"(?P<prefix>[^\u4e00-\u9fffA-Za-z0-9]{0,2})(?P<body>[\u4e00-\u9fff]+|[0-9]+%?|[A-Za-z]+)")
ALLOWED_STATUSES = frozenset({"archived", "migrated", "pending", "quarantined", "review", "archived-review"})


class RiskConfigError(ValueError):
    """Raised when config/risk_terms.json is invalid or incomplete."""


class RiskInputError(ValueError):
    """Raised when an input payload (index, queue, text) is invalid."""


def load_json(path: Path, code: str = "E012") -> dict[str, Any]:
    """Load a UTF-8 JSON object with strict error reporting."""
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RiskConfigError(f"无法读取 JSON {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise RiskConfigError(f"JSON 根节点必须为对象: {path}")
    return data


def normalize_text(text: str) -> str:
    """Fold lookalike obfuscation (fullwidth, mathematical digits, combining marks, zero-width chars)."""
    if not isinstance(text, str):
        raise RiskInputError("待检测文本必须为字符串")
    nfkc = unicodedata.normalize("NFKC", text).casefold()
    no_zw = ZERO_WIDTH_RE.sub("", nfkc)
    no_marks = COMBINING_RE.sub("", no_zw)
    return WHITESPACE_RE.sub("", no_marks)


def compile_term(term: str) -> str:
    """Compile a literal term into a regex allowing whitespace/obfuscation separators."""
    return r"[\s\W_]{0,3}".join(re.escape(ch) for ch in normalize_text(term))


def validate_rules(spec: dict[str, Any]) -> dict[str, Any]:
    """Validate rule schema, severity ordering and regex syntax."""
    for key in ("schema_version", "categories", "severity_order", "gate", "index_status"):
        if key not in spec:
            raise RiskConfigError(f"risk_terms.json 缺少必填字段: {key}")
    if not isinstance(spec["categories"], list) or not spec["categories"]:
        raise RiskConfigError("categories 必须为非空数组")
    if not isinstance(spec["severity_order"], list) or not spec["severity_order"]:
        raise RiskConfigError("severity_order 必须为非空数组")
    order = spec["severity_order"]
    if spec["gate"].get("auto_generate_promotional_copy") is not False:
        raise RiskConfigError("gate.auto_generate_promotional_copy 必须为 false")
    seen_ids: set[str] = set()
    for index, category in enumerate(spec["categories"]):
        if not isinstance(category, dict):
            raise RiskConfigError(f"categories[{index}] 必须为对象")
        cid = category.get("id")
        label = category.get("label")
        severity = category.get("severity")
        terms = category.get("terms")
        patterns = category.get("patterns", [])
        if not isinstance(cid, str) or not cid or cid in seen_ids:
            raise RiskConfigError(f"categories[{index}].id 缺失或重复: {cid!r}")
        seen_ids.add(cid)
        if not isinstance(label, str) or not label:
            raise RiskConfigError(f"categories[{index}].label 缺失")
        if severity not in order:
            raise RiskConfigError(f"categories[{index}].severity 不在 severity_order 中: {severity!r}")
        if not isinstance(terms, list) or not terms or not all(isinstance(t, str) and t for t in terms):
            raise RiskConfigError(f"categories[{index}].terms 必须为非空字符串数组")
        if not isinstance(patterns, list) or not all(isinstance(p, str) for p in patterns):
            raise RiskConfigError(f"categories[{index}].patterns 必须为字符串数组")
        for raw in patterns:
            try:
                re.compile(normalize_text(raw))
            except re.error as exc:
                raise RiskConfigError(f"categories[{index}] 正则非法 {raw!r}: {exc}") from exc
    return spec


def load_rules(path: Path = DEFAULT_RULES) -> dict[str, Any]:
    """Load and validate the risk term configuration."""
    return validate_rules(load_json(path))


def compile_rules(spec: dict[str, Any]) -> list[dict[str, Any]]:
    """Return deterministic matching rules ordered by severity (critical first)."""
    severity_rank = {name: i for i, name in enumerate(spec["severity_order"])}
    compiled: list[dict[str, Any]] = []
    for category in spec["categories"]:
        sources: list[tuple[str, str]] = [("term", term) for term in category["terms"]]
        sources.extend(("pattern", pat) for pat in category.get("patterns", []))
        regexes: list[re.Pattern[str]] = []
        literals: list[str] = []
        for kind, raw in sources:
            norm = normalize_text(raw)
            if not norm:
                continue
            expr = compile_term(raw) if kind == "term" else norm
            try:
                regexes.append(re.compile(expr))
            except re.error as exc:
                raise RiskConfigError(f"无法编译规则 {category['id']} 中的 {raw!r}: {exc}") from exc
            if kind == "term":
                literals.append(norm)
        compiled.append(
            {
                "id": category["id"],
                "label": category["label"],
                "severity": category["severity"],
                "rank": severity_rank[category["severity"]],
                "disposition": category.get("disposition", ""),
                "literals": sorted(set(literals), key=lambda s: (-len(s), s)),
                "regexes": regexes,
            }
        )
    compiled.sort(key=lambda rule: (-rule["rank"], rule["id"]))
    return compiled


def assess_text(text: str, rules: dict[str, Any] | None = None) -> dict[str, Any]:
    """Assess raw text (title + body) and return flags, severity, matches and disposition.

    Returns a JSON-serializable assessment; no promotional copy is generated.
    """
    spec = rules or load_rules()
    compiled = compile_rules(spec)
    normalized = normalize_text(text)
    matches: list[dict[str, Any]] = []
    flags: list[str] = []
    dispositions: list[str] = []
    severity: str | None = None
    rank = -1
    for rule in compiled:
        hits: list[str] = []
        for literal in rule["literals"]:
            if literal in normalized and literal not in hits:
                hits.append(literal)
        for regex in rule["regexes"]:
            for found in regex.findall(normalized):
                token = found if isinstance(found, str) else str(found)
                if token and token not in hits:
                    hits.append(token)
        if hits:
            flags.append(rule["id"])
            matches.append(
                {
                    "category": rule["id"],
                    "label": rule["label"],
                    "severity": rule["severity"],
                    "terms": sorted(hits, key=lambda s: (-len(s), s))[:12],
                }
            )
            if rule["disposition"] and rule["disposition"] not in dispositions:
                dispositions.append(rule["disposition"])
            if rule["rank"] > rank:
                rank = rule["rank"]
                severity = rule["severity"]
    flags.sort()
    return {
        "risk_flags": flags,
        "severity": severity or "none",
        "review_required": bool(flags),
        "matches": matches,
        "disposition": " ".join(dispositions) if dispositions else spec["default_disposition"],
    }


def assess_document(doc: dict[str, Any], rules: dict[str, Any]) -> dict[str, Any]:
    """Assess an index document using its filename, title and frontmatter metadata."""
    path = doc.get("path")
    if not isinstance(path, str) or not path:
        raise RiskInputError("索引文档缺少有效的 path 字段")
    parts = [Path(path).name, str(doc.get("title") or ""), str(doc.get("source") or "")]
    existing_flags = doc.get("risk_flags")
    if isinstance(existing_flags, list):
        parts.extend(str(flag) for flag in existing_flags)
    assessment = assess_text(" ".join(parts), rules)
    assessment.update(
        {
            "id": doc.get("id"),
            "path": path,
            "year": doc.get("year"),
            "title": doc.get("title"),
            "source": doc.get("source"),
            "current_status": doc.get("status"),
        }
    )
    return assessment


def build_review_queue(
    index: dict[str, Any],
    rules: dict[str, Any],
    generated_at: str | None = None,
) -> dict[str, Any]:
    """Build the manual review queue from an index document collection."""
    documents = index.get("documents")
    if not isinstance(documents, list):
        raise RiskInputError("索引缺少 documents 数组")
    gate = rules["gate"]
    severity_rank = {name: i for i, name in enumerate(rules["severity_order"])}
    block_rank = min((severity_rank[s] for s in gate["block_on_severity"] if s in severity_rank), default=0)
    reviewed_flags = set(gate.get("review_state_flags") or ["archived-review", "review", "quarantined"])

    items: list[dict[str, Any]] = []
    blocked = 0
    flagged = 0
    for doc in documents:
        if not isinstance(doc, dict):
            raise RiskInputError("索引 documents 中存在非对象条目")
        result = assess_document(doc, rules)
        if not result["review_required"]:
            continue
        flagged += 1
        severity = result["severity"]
        current_status = result["current_status"]
        is_reviewed = current_status in reviewed_flags
        gate_blocked = (
            severity_rank.get(severity, -1) >= block_rank
            or current_status in gate["block_on_status"]
        )
        if gate_blocked:
            blocked += 1
        items.append(
            {
                "id": result["id"],
                "path": result["path"],
                "year": result["year"],
                "title": result["title"],
                "source": result["source"],
                "risk_flags": result["risk_flags"],
                "severity": severity,
                "matches": result["matches"],
                "index_status": rules["index_status"],
                "previous_status": current_status,
                "review_state": "completed" if is_reviewed else rules["review_state"],
                "publication_allowed": False,
                "gate_reason": gate["diagnostic_code"] if gate_blocked else None,
                "disposition": result["disposition"],
            }
        )

    def item_key(item: dict[str, Any]) -> tuple[int, str, str]:
        return (-severity_rank.get(item["severity"], -1), item["path"], str(item["id"] or ""))

    items.sort(key=item_key)
    by_severity = {name: sum(1 for i in items if i["severity"] == name) for name in rules["severity_order"]}
    by_flag: dict[str, int] = {}
    for item in items:
        for flag in item["risk_flags"]:
            by_flag[flag] = by_flag.get(flag, 0) + 1
    return {
        "schema_version": "1.0.0",
        "generated_at": generated_at
        or dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).isoformat(timespec="seconds"),
        "rules_version": rules["schema_version"],
        "policy": {
            "index_status": rules["index_status"],
            "review_state": rules["review_state"],
            "block_on_severity": gate["block_on_severity"],
            "block_on_status": gate["block_on_status"],
            "diagnostic_code": gate["diagnostic_code"],
            "auto_generate_promotional_copy": gate["auto_generate_promotional_copy"],
        },
        "summary": {
            "documents_scanned": len(documents),
            "flagged_documents": flagged,
            "review_queue_size": len(items),
            "publication_blocked": blocked,
            "by_severity": by_severity,
            "by_flag": dict(sorted(by_flag.items())),
        },
        "items": items,
    }


def apply_index_status(index: dict[str, Any], rules: dict[str, Any]) -> dict[str, Any]:
    """Return a copy of the index with flagged documents marked archived-review."""
    updated = json.loads(json.dumps(index, ensure_ascii=False))
    gate = rules["gate"]
    status = rules["index_status"]
    code = gate["diagnostic_code"]
    for doc in updated.get("documents", []):
        result = assess_document(doc, rules)
        if result["review_required"]:
            doc["status"] = status
            doc["risk_flags"] = result["risk_flags"]
            doc["risk_severity"] = result["severity"]
            doc["review_required"] = True
            doc["publication_allowed"] = False
            doc["gate_code"] = code
    by_status: dict[str, int] = {}
    blocked = 0
    for doc in updated["documents"]:
        key = str(doc.get("status") or "unknown")
        by_status[key] = by_status.get(key, 0) + 1
        if not doc.get("publication_allowed", True):
            blocked += 1
    updated["summary"]["by_status"] = dict(sorted(by_status.items()))
    updated["summary"]["publication_blocked"] = blocked
    updated["summary"]["review_status"] = status
    return updated


def check_publication_gate(
    index_or_queue: dict[str, Any],
    rules: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Evaluate the publication gate for an index or review queue.

    Returns a structured decision with allowed/blocked document lists and
    diagnostics carrying the configured gate code.
    """
    spec = rules or load_rules()
    gate = spec["gate"]
    severity_rank = {name: i for i, name in enumerate(spec["severity_order"])}
    block_rank = min((severity_rank[s] for s in gate["block_on_severity"] if s in severity_rank), default=0)
    candidates = index_or_queue.get("documents")
    if candidates is None:
        candidates = index_or_queue.get("items", [])
    if not isinstance(candidates, list):
        raise RiskInputError("发布门禁输入缺少 documents 或 items 数组")

    allowed: list[str] = []
    blocked: list[dict[str, Any]] = []
    for doc in candidates:
        if not isinstance(doc, dict):
            raise RiskInputError("门禁输入条目必须为对象")
        path = doc.get("path")
        if not isinstance(path, str) or not path:
            raise RiskInputError("门禁输入条目缺少 path")
        status = doc.get("status") or doc.get("index_status")
        severity = doc.get("risk_severity") or doc.get("severity")
        reasons: list[str] = []
        if status in gate["block_on_status"]:
            reasons.append(f"status={status}")
        if severity_rank.get(str(severity), -1) >= block_rank:
            reasons.append(f"severity={severity}")
        if doc.get("review_required") is True:
            reasons.append("review_required=true")
        if doc.get("publication_allowed") is False:
            reasons.append("publication_allowed=false")
        if reasons:
            blocked.append(
                {
                    "path": path,
                    "diagnostic_code": gate["diagnostic_code"],
                    "reasons": reasons,
                    "index_status": spec["index_status"],
                    "disposition": doc.get("disposition") or spec["default_disposition"],
                }
            )
        else:
            allowed.append(path)
    return {
        "allowed_count": len(allowed),
        "blocked_count": len(blocked),
        "allowed_paths": allowed,
        "blocked": blocked,
        "publication_allowed": len(blocked) == 0,
        "diagnostic_code": gate["diagnostic_code"],
        "auto_generate_promotional_copy": gate["auto_generate_promotional_copy"],
    }


def write_json(path: Path, payload: dict[str, Any]) -> None:
    """Atomically write UTF-8 JSON with LF endings."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
        os.replace(tmp, path)
    except OSError as exc:
        raise RiskInputError(f"无法写入 {path}: {exc}") from exc


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Compliance risk classification and publication gate.")
    parser.add_argument("--version", action="version", version="xvdx risk classifier 1.0.0")
    sub = parser.add_subparsers(dest="command", required=True)
    for name, help_text in (
        ("assess", "assess a text snippet or document file"),
        ("queue", "generate content/review-queue.json from an index"),
        ("gate", "evaluate the publication gate on an index or review queue"),
        ("apply", "write a risk-annotated index with archived-review statuses"),
    ):
        p = sub.add_parser(name, help=help_text)
        p.add_argument("--rules", type=Path, default=DEFAULT_RULES, help="path to risk_terms.json")
        p.add_argument("--index", type=Path, default=DEFAULT_INDEX, help="path to index.json")
        p.add_argument("--output", type=Path, default=None, help="optional output file")
        if name == "assess":
            p.add_argument("--text", type=str, default=None, help="inline text to assess")
            p.add_argument("--file", type=Path, default=None, help="file to assess")
        if name == "queue":
            p.add_argument("--queue-output", type=Path, default=DEFAULT_QUEUE)
        if name == "gate":
            p.add_argument("--strict", action="store_true", help="exit 1 when publication is blocked")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        rules = load_rules(args.rules)
        if args.command == "assess":
            if args.text is not None and args.file is not None:
                raise RiskInputError("--text 与 --file 不能同时使用")
            if args.file is not None:
                try:
                    text = args.file.read_text(encoding="utf-8-sig")
                except OSError as exc:
                    raise RiskInputError(f"无法读取 {args.file}: {exc}") from exc
            elif args.text is not None:
                text = args.text
            else:
                raise RiskInputError("必须提供 --text 或 --file")
            result = assess_text(text, rules)
        elif args.command == "queue":
            result = build_review_queue(load_json(args.index), rules)
            write_json(args.queue_output, result)
        elif args.command == "apply":
            result = apply_index_status(load_json(args.index), rules)
            write_json(args.output or args.index, result)
        else:
            result = check_publication_gate(load_json(args.index), rules)
    except (RiskConfigError, RiskInputError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    payload = json.dumps(result, ensure_ascii=False, indent=2) + "\n"
    if args.output is not None and args.command not in ("queue", "apply"):
        write_json(args.output, result)
    elif args.output is None:
        sys.stdout.write(payload)
    if args.command == "gate" and args.strict and not result["publication_allowed"]:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
