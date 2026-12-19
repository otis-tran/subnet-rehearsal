"""Unit tests for diagnostics, SHA-256 evidence manifest, lifecycle recovery, and pytest plugin."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from subnet_rehearsal import diagnostics, evidence, scenarios
from subnet_rehearsal.cli import main


def test_diagnostics_matches_mev_shield_and_weight_mismatch():
    findings = diagnostics.diagnose_error(
        "ShieldInnerExpired while submitting SetWeights; Weight mismatch for UID 1: observed=0.1, expected=0.9"
    )
    codes = {f["code"] for f in findings}
    assert "MEV_SHIELD_EXPIRED" in codes
    assert "WEIGHT_MISMATCH" in codes


def test_diagnostics_notes_recovered_retries():
    findings = diagnostics.diagnose_error(None, retry_count=4)
    assert len(findings) == 1
    assert findings[0]["code"] == "MEV_SHIELD_RETRIES_RECOVERED"
    assert findings[0]["severity"] == "info"


def test_evidence_manifest_verifies_intact_and_catches_tampering(tmp_path: Path):
    payload = {
        "schema_version": "2.0",
        "scenario": "healthy",
        "status": "pass",
        "exit_code": 0,
        "observed_weights": {"1": 0.5, "2": 0.5},
    }
    manifest = evidence.build_evidence_manifest(tmp_path, payload, sdk_version="11.3.11")
    payload["evidence_manifest"] = manifest

    report_path = tmp_path / "report.json"
    report_path.write_text(json.dumps(payload), encoding="utf-8")

    ok = evidence.verify_evidence_file(report_path)
    assert ok["status"] == "pass"
    assert ok["exit_code"] == 0
    assert ok["intact"] is True

    # Tamper with observed_weights after signing manifest.
    payload["observed_weights"]["1"] = 0.99
    report_path.write_text(json.dumps(payload), encoding="utf-8")

    bad = evidence.verify_evidence_file(report_path)
    assert bad["status"] == "fail"
    assert bad["exit_code"] == 1
    assert bad["intact"] is False


def test_lifecycle_verification_passes_and_catches_bugged_validator():
    passed = asyncio.run(scenarios.run_lifecycle_verification())
    assert passed["status"] == "pass"
    assert passed["exit_code"] == 0
    assert len(passed["rounds"]) == 3
    assert passed["rounds"][1]["observed_weights"]["1"] == 0.9
    assert passed["rounds"][2]["observed_weights"]["1"] == 0.5

    failed = asyncio.run(
        scenarios.run_lifecycle_verification(validator=scenarios.BuggedLatencyValidator())
    )
    assert failed["status"] == "fail"
    assert failed["exit_code"] == 1
    assert "round-2-degraded" in failed["failed_rounds"]


def test_cli_verify_evidence_and_lifecycle(tmp_path: Path, capsys):
    rc = main(["lifecycle", "--json"])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["status"] == "pass"
    assert len(out["rounds"]) == 3

    payload = {"schema_version": "2.0", "status": "pass", "exit_code": 0}
    payload["evidence_manifest"] = evidence.build_evidence_manifest(tmp_path, payload)
    report_file = tmp_path / "report.json"
    report_file.write_text(json.dumps(payload), encoding="utf-8")

    rc2 = main(["verify-evidence", str(report_file), "--json"])
    assert rc2 == 0
    out2 = json.loads(capsys.readouterr().out)
    assert out2["intact"] is True


def test_pytest_plugin_fixtures_work(sr_audit, sr_compare):
    audit_res = sr_audit("http-latency", checks=["nan-inf-guard", "tie-fairness"])
    assert audit_res["status"] == "pass"

    base = {"schema_version": "2.0", "status": "pass", "observed_weights": {"1": 0.9, "2": 0.1}}
    curr = {"schema_version": "2.0", "status": "pass", "observed_weights": {"1": 0.1, "2": 0.9}}
    diff_res = sr_compare(base, curr, max_weight_drift=0.05)
    assert diff_res["status"] == "fail"
    assert diff_res["exit_code"] == 1
