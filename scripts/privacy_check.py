#!/usr/bin/env python3
"""Repository-wide privacy & open-source compliance scanner.

Scans tracked/workspace files for:
- Real secrets, API keys, private key headers, cookies, bearer tokens
- Non-placeholder Feishu/Lark IDs (real cli_ / oc_ / ou_ / om_ identifiers)
- Non-example email addresses
- Intranet/corporate domains or private IP URLs
- Optional custom denylist patterns via --extra-deny or PRIVACY_DENY_PATTERNS env var
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path

SKIP_DIRS = {
    ".git",
    ".venv",
    "venv",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    "dist",
    "build",
    "node_modules",
}

SKIP_EXTS = {
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".webp",
    ".ico",
    ".pdf",
    ".zip",
    ".tar",
    ".gz",
    ".pyc",
    ".sqlite",
    ".db",
}


@dataclass(frozen=True)
class Finding:
    path: str
    line_no: int
    rule: str
    snippet: str


# Patterns that must never appear in an open-source repository
SCAN_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("private_key", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----")),
    ("openai_secret", re.compile(r"\bsk-(?:proj-|live-)?[A-Za-z0-9_-]{20,}\b")),
    ("anthropic_secret", re.compile(r"\bsk-ant-[A-Za-z0-9_-]{20,}\b")),
    ("github_token", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b")),
    ("google_api_key", re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b")),
    ("aws_access_key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("bearer_token", re.compile(r"Authorization\s*:\s*Bearer\s+(?!\$\{)[A-Za-z0-9._-]{24,}", re.IGNORECASE)),
    ("cookie_header", re.compile(r"\b(?:sessionid|sid_tt|passport_csrf_token)\s*=\s*[A-Za-z0-9._-]{12,}", re.IGNORECASE)),
    ("real_feishu_app_id", re.compile(r"\bcli_[0-9a-f]{16,}\b")),
    ("real_feishu_chat_id", re.compile(r"\boc_[0-9a-f]{20,}\b")),
    ("real_feishu_open_id", re.compile(r"\bou_[0-9a-f]{20,}\b")),
    ("real_feishu_msg_id", re.compile(r"\bom_[0-9a-f]{20,}\b")),
    (
        "intranet_url",
        re.compile(
            r"https?://(?:10\.\d+\.\d+\.\d+|172\.(?:1[6-9]|2\d|3[01])\.\d+\.\d+|192\.168\.\d+\.\d+|"
            r"[a-zA-Z0-9.-]+\.(?:corp|internal|intranet|lan))\b",
            re.IGNORECASE,
        ),
    ),
    (
        "non_example_email",
        re.compile(
            r"\b[A-Za-z0-9._%+-]+@(?!example\.com\b|example\.org\b|users\.noreply\.github\.com\b)"
            r"[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"
        ),
    ),
)

# Paths allowed to contain synthetic test fixtures for privacy_check itself
SELF_TEST_MARKER = "privacy-check: ignore-line"


def _is_binary(data: bytes) -> bool:
    return b"\x00" in data[:4096]


def scan_directory(
    root: Path,
    extra_patterns: list[re.Pattern[str]] | None = None,
) -> list[Finding]:
    findings: list[Finding] = []
    all_rules: list[tuple[str, re.Pattern[str]]] = list(SCAN_RULES)
    for idx, pat in enumerate(extra_patterns or [], start=1):
        all_rules.append((f"extra_deny_{idx}", pat))

    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS)
        for fname in sorted(filenames):
            fpath = Path(dirpath) / fname
            if fpath.suffix.lower() in SKIP_EXTS:
                continue
            try:
                raw = fpath.read_bytes()
            except OSError:
                continue
            if _is_binary(raw):
                continue
            text = raw.decode("utf-8", errors="ignore")
            rel = str(fpath.relative_to(root))
            for line_no, line in enumerate(text.splitlines(), start=1):
                if SELF_TEST_MARKER in line:
                    continue
                for rule_name, regex in all_rules:
                    m = regex.search(line)
                    if m:
                        snippet = line.strip()[:120]
                        findings.append(
                            Finding(path=rel, line_no=line_no, rule=rule_name, snippet=snippet)
                        )
    return findings


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Scan repository for privacy and secret leaks.")
    parser.add_argument(
        "--root",
        default=str(Path(__file__).resolve().parent.parent),
        help="Repository root directory to scan",
    )
    parser.add_argument(
        "--extra-deny",
        action="append",
        default=[],
        help="Additional regex pattern(s) forbidden in repository files",
    )
    args = parser.parse_args(argv)

    env_extra = [p.strip() for p in os.environ.get("PRIVACY_DENY_PATTERNS", "").split(",") if p.strip()]
    compiled_extra = [re.compile(p, re.IGNORECASE) for p in [*args.extra_deny, *env_extra]]

    root = Path(args.root).resolve()
    findings = scan_directory(root, extra_patterns=compiled_extra)
    if findings:
        print(f"PRIVACY CHECK FAILED: {len(findings)} issue(s) found under {root}:", file=sys.stderr)
        for f in findings:
            print(f"  - {f.path}:{f.line_no} [{f.rule}] {f.snippet}", file=sys.stderr)
        return 1

    print(f"PRIVACY CHECK PASSED: 0 issues found under {root}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
