"""Phase 1.5 governance release artifact checks."""

from __future__ import annotations

from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]


def test_phase15_governance_release_evidence_template_is_machine_verifiable() -> None:
    from scripts.verify_governance_release import (
        GovernanceReleaseEvidenceError,
        load_evidence,
        validate_governance_release_evidence,
    )

    evidence = load_evidence(
        ROOT / "docs" / "deployment" / "governance-release-v1.1.0-evidence.example.json"
    )

    report = validate_governance_release_evidence(evidence)

    assert report["passed"] is True
    assert report["release"] == "v1.1.0"
    assert report["governance_demo"] == "governance_demo_20_min"

    broken = dict(evidence)
    broken["release_tag"] = "v1.0.0"
    with pytest.raises(GovernanceReleaseEvidenceError, match="release_tag"):
        validate_governance_release_evidence(broken)

    broken_commit = dict(evidence)
    broken_commit["commit"] = "replace-with-release-commit"
    with pytest.raises(GovernanceReleaseEvidenceError, match="commit"):
        validate_governance_release_evidence(broken_commit)

    zero_commit = dict(evidence)
    zero_commit["commit"] = "0000000000000000000000000000000000000000"
    with pytest.raises(GovernanceReleaseEvidenceError, match="commit"):
        validate_governance_release_evidence(zero_commit)

    missing_tag_evidence = dict(evidence)
    missing_tag_evidence["release_commands"] = [
        command
        for command in evidence["release_commands"]
        if command.get("name") != "git_tag"
    ]
    with pytest.raises(GovernanceReleaseEvidenceError, match="git_tag"):
        validate_governance_release_evidence(missing_tag_evidence)

    duplicate_release_command = dict(evidence)
    duplicate_release_command["release_commands"] = [
        *evidence["release_commands"],
        evidence["release_commands"][0],
    ]
    with pytest.raises(GovernanceReleaseEvidenceError, match="duplicate release command"):
        validate_governance_release_evidence(duplicate_release_command)

    duplicate_demo_section = dict(evidence)
    duplicate_demo_section["governance_demo"] = {
        **evidence["governance_demo"],
        "sections": [
            *evidence["governance_demo"]["sections"],
            evidence["governance_demo"]["sections"][0],
        ],
    }
    with pytest.raises(GovernanceReleaseEvidenceError, match="duplicate governance demo section"):
        validate_governance_release_evidence(duplicate_demo_section)
