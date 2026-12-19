"""Tests for rehearsal-report HTML export and JSON Schemas."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from subnet_rehearsal import cli, evidence, schemas

ROOT = Path(__file__).resolve().parents[1]


def test_cli_report_defaults_to_rehearsal_report_html(tmp_path: Path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    report_data = {
        "schema_version": "2.0",
        "scenario": "healthy",
        "status": "pass",
        "exit_code": 0,
        "observed_weights": {"1": 0.5, "2": 0.5},
        "expected_weights": {"1": 0.5, "2": 0.5},
    }
    report_data["evidence_manifest"] = evidence.build_evidence_manifest(tmp_path, report_data)
    (tmp_path / "report.json").write_text(json.dumps(report_data), encoding="utf-8")

    rc = cli.main(["report", "--input", "report.json", "--json"])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["outputs"]["html"] == "rehearsal-report.html"

    html_text = (tmp_path / "rehearsal-report.html").read_text(encoding="utf-8")
    assert "SHA-256 evidence manifest" in html_text
    assert report_data["evidence_manifest"]["report_sha256"] in html_text
    assert "INTACT" in html_text
    assert "<script src=" not in html_text
    assert "<link rel=\"stylesheet\" href=\"http" not in html_text


def test_cli_report_with_baseline_embeds_compare_diff_and_tamper_detection(
    tmp_path: Path, monkeypatch, capsys
):
    monkeypatch.chdir(tmp_path)
    baseline = {
        "schema_version": "2.0",
        "scenario": "healthy",
        "status": "pass",
        "exit_code": 0,
        "observed_weights": {"1": 0.5, "2": 0.5},
    }
    current = {
        "schema_version": "2.0",
        "scenario": "healthy",
        "status": "fail",
        "exit_code": 1,
        "observed_weights": {"1": 0.0, "2": 1.0},
        "expected_weights": {"1": 0.5, "2": 0.5},
        "error": "<script>alert(1)</script>",
    }
    current["evidence_manifest"] = evidence.build_evidence_manifest(tmp_path, current)
    # Tamper after manifest creation
    current["observed_weights"]["1"] = 0.01

    base_path = tmp_path / "baseline.json"
    curr_path = tmp_path / "current.json"
    out_html = tmp_path / "rehearsal-report.html"
    out_md = tmp_path / "rehearsal-report.md"
    base_path.write_text(json.dumps(baseline), encoding="utf-8")
    curr_path.write_text(json.dumps(current), encoding="utf-8")

    rc = cli.main(
        [
            "report",
            "--input",
            str(curr_path),
            "--baseline",
            str(base_path),
            "--html",
            str(out_html),
            "--markdown",
            str(out_md),
            "--json",
        ]
    )
    assert rc == 0
    _ = json.loads(capsys.readouterr().out)

    html_text = out_html.read_text(encoding="utf-8")
    assert "Baseline comparison (sr compare)" in html_text
    assert "TAMPERED" in html_text
    assert "<script>alert(1)</script>" not in html_text
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html_text

    md_text = out_md.read_text(encoding="utf-8")
    assert "Evidence SHA-256" in md_text
    assert "SubnetRehearsal Baseline Diff" in md_text


def test_cli_report_rejects_both_baseline_and_compare(tmp_path: Path, capsys):
    p = tmp_path / "r.json"
    p.write_text(json.dumps({"status": "pass", "exit_code": 0}), encoding="utf-8")
    rc = cli.main(
        ["report", "--input", str(p), "--baseline", str(p), "--compare", str(p), "--json"]
    )
    assert rc == 2
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "error"


def test_schema_files_match_in_memory_definitions():
    audit_file = json.loads((ROOT / "schemas" / "sr-audit.schema.json").read_text(encoding="utf-8"))
    compare_file = json.loads(
        (ROOT / "schemas" / "sr-compare.schema.json").read_text(encoding="utf-8")
    )
    assert audit_file == schemas.AUDIT_OUTPUT_SCHEMA
    assert compare_file == schemas.COMPARE_OUTPUT_SCHEMA


def test_audit_cli_outputs_match_json_schema(tmp_path: Path, capsys):
    # Pass case
    rc_pass = cli.main(["audit", "--adapter", "http-latency", "--json"])
    assert rc_pass == 0
    pass_payload = json.loads(capsys.readouterr().out)
    schemas.validate_audit_output(pass_payload)

    # Fail case (NaN weights adapter)
    bad_adapter = tmp_path / "nan_adapter.py"
    bad_adapter.write_text(
        "from subnet_rehearsal.adapter import SubnetAdapter\n"
        "class NanAdapter(SubnetAdapter):\n"
        "    name = 'nan-test'\n"
        "    def score(self, obs):\n"
        "        return {o.uid: float('nan') for o in obs}\n",
        encoding="utf-8",
    )
    rc_fail = cli.main(
        ["audit", "--adapter", f"{bad_adapter}:NanAdapter", "--checks", "nan-inf-guard", "--json"]
    )
    assert rc_fail == 1
    fail_payload = json.loads(capsys.readouterr().out)
    schemas.validate_audit_output(fail_payload)

    # Error case
    rc_err = cli.main(["audit", "--adapter", "nonexistent-adapter", "--json"])
    assert rc_err == 2
    err_payload = json.loads(capsys.readouterr().out)
    schemas.validate_audit_output(err_payload)

    with pytest.raises(schemas.SchemaValidationError):
        schemas.validate_audit_output({"status": "pass", "exit_code": True})


def test_compare_cli_outputs_match_json_schema(tmp_path: Path, capsys):
    base = tmp_path / "base.json"
    curr = tmp_path / "curr.json"
    base.write_text(
        json.dumps(
            {
                "schema_version": "2.0",
                "scenario": "healthy",
                "status": "pass",
                "observed_weights": {"1": 0.5, "2": 0.5},
                "latency_ms": 10.0,
                "retry_count": 0,
            }
        ),
        encoding="utf-8",
    )
    curr.write_text(
        json.dumps(
            {
                "schema_version": "2.0",
                "scenario": "healthy",
                "status": "pass",
                "observed_weights": {"1": 0.1, "2": 0.9},
                "latency_ms": 20.0,
                "retry_count": 1,
            }
        ),
        encoding="utf-8",
    )

    rc = cli.main(
        [
            "compare",
            "--baseline",
            str(base),
            "--current",
            str(curr),
            "--html",
            str(tmp_path / "diff.html"),
            "--json",
        ]
    )
    assert rc == 1
    diff_payload = json.loads(capsys.readouterr().out)
    schemas.validate_compare_output(diff_payload)

    rc_err = cli.main(
        ["compare", "--baseline", str(tmp_path / "missing.json"), "--current", str(curr), "--json"]
    )
    assert rc_err == 2
    err_payload = json.loads(capsys.readouterr().out)
    schemas.validate_compare_output(err_payload)

    with pytest.raises(schemas.SchemaValidationError):
        schemas.validate_compare_output({"status": "pass", "exit_code": 0, "extra": 1})
