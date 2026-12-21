"""Validate the repository compatibility policy against live sources."""

from __future__ import annotations

from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
POLICY_PATH = REPO_ROOT / "COMPATIBILITY.md"


def test_policy_file_exists() -> None:
    assert POLICY_PATH.is_file()
    text = POLICY_PATH.read_text(encoding="utf-8")
    assert "backward compatible" in text.lower() or "Compatibility" in text


def test_removed_surfaces_stay_removed() -> None:
    protocol_root = REPO_ROOT / "source" / "03-protocol-builder" / "fluent_pipeline"
    for path in protocol_root.rglob("*.py"):
        source = path.read_text(encoding="utf-8")
        assert "obsidian_vault_root" not in source
        assert "discover_vault_root_zeia" not in source
    assert list(REPO_ROOT.rglob("AGENTS.md.orig")) == []
