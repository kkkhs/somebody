"""Tests for scripts/privacy_check.py ensuring clean repo and accurate synthetic leak detection."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT_PATH = REPO_ROOT / "scripts" / "privacy_check.py"


def _load_privacy_module():
    spec = importlib.util.spec_from_file_location("privacy_check", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def test_repo_passes_privacy_check() -> None:
    mod = _load_privacy_module()
    findings = mod.scan_directory(REPO_ROOT)
    assert findings == [], f"Unexpected privacy findings: {findings}"


def test_privacy_check_catches_synthetic_leaks(tmp_path: Path) -> None:
    mod = _load_privacy_module()
    # Construct synthetic secret & ID patterns dynamically so this test file itself stays spotless
    fake_sk = "sk-" + "a1b2c3d4e5f6g7h8i9j0k1l2"
    fake_oc = "oc_" + "0123456789abcdef01234567"
    fake_ou = "ou_" + "abcdef0123456789abcdef01"
    fake_url = "https://" + "10.24.18.99/internal"
    fake_email = "alice@" + "privatecorp.net"

    sample = tmp_path / "leaky.txt"
    sample.write_text(
        "\n".join([fake_sk, fake_oc, fake_ou, fake_url, fake_email]) + "\n",
        encoding="utf-8",
    )
    findings = mod.scan_directory(tmp_path)
    rules = {f.rule for f in findings}
    assert "openai_secret" in rules
    assert "real_feishu_chat_id" in rules
    assert "real_feishu_open_id" in rules
    assert "intranet_url" in rules
    assert "non_example_email" in rules
