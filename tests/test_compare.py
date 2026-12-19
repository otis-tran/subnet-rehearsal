"""Unit tests for baseline comparison and HTML/Markdown diff rendering."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from subnet_rehearsal import compare, diagnostics, render
from subnet_rehearsal.cli import main


def _sample_report(weights: dict[str, float], *, status: str = "pass", retries: int = 1) -> dict:
    return {
        "schema_version": "2.0",
        "scenario": "slow-miner",
        "status": status,
        "exit_code": 0 if status == "pass" else 1,
        "observed_weights": weights,
        "latency_ms": 1505.0,
        "retry_count": retries,
        "carrier_fee_rao": 1000,
        "tx_block": 100,
        "finalized_block": 106,
    }


def test_compare_identical_reports_passes():
    base = _sample_report({"1": 0.9, "2": 0.1})
    diff = compare.compare_reports(base, base)
    assert diff["status"] == "pass"
    assert diff["exit_code"] == 0
    assert diff["max_abs_drift"] == 0.0


def test_compare_detects_weight_drift_regression():
    base = _sample_report({"1": 0.9, "2": 0.1})
    curr = _sample_report({"1": 0.1, "2": 0.9})
    diff = compare.compare_reports(base, curr, max_weight_drift=0.05)
    assert diff["status"] == "fail"
    assert diff["exit_code"] == 1
    assert diff["max_abs_drift"] == pytest.approx(0.8)
    assert len(diff["reasons"]) == 2


def test_compare_detects_retry_spike():
    base = _sample_report({"1": 0.9, "2": 0.1}, retries=1)
    curr = _sample_report({"1": 0.9, "2": 0.1}, retries=5)
    diff = compare.compare_reports(base, curr, max_retry_delta=2)
    assert diff["status"] == "fail"
    assert diff["exit_code"] == 1
    assert diff["retry_delta"] == 4


def test_compare_rejects_missing_observed_weights():
    with pytest.raises(ValueError, match="observed_weights"):
        compare.compare_reports({"scenario": "healthy"}, {"scenario": "healthy"})


def test_compare_renderers_escape_and_redact():
    base = _sample_report({"1": 0.9, "2": 0.1})
    curr = _sample_report({"1": 0.1, "2": 0.9})
    curr["scenario"] = "<script>alert(1)</script> //Bob"
    diff = compare.compare_reports(base, curr)

    md = render.render_compare_markdown(diff)
    assert "FAIL" in md
    assert "//Bob" not in md
    assert "[REDACTED_URI]" in md

    html_out = render.render_compare_html(diff)
    assert "<script>alert(1)</script>" not in html_out
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html_out
    assert "//Bob" not in html_out


def test_cli_compare_writes_markdown_and_html(tmp_path: Path, capsys):
    base_path = tmp_path / "base.json"
    curr_path = tmp_path / "curr.json"
    md_path = tmp_path / "diff.md"
    html_path = tmp_path / "diff.html"
    base_path.write_text(json.dumps(_sample_report({"1": 0.9, "2": 0.1})), encoding="utf-8")
    curr_path.write_text(json.dumps(_sample_report({"1": 0.1, "2": 0.9})), encoding="utf-8")

    rc = main(
        [
            "compare",
            "--baseline",
            str(base_path),
            "--current",
            str(curr_path),
            "--markdown",
            str(md_path),
            "--html",
            str(html_path),
            "--json",
        ]
    )
    assert rc == 1
    out = json.loads(capsys.readouterr().out)
    assert out["status"] == "fail"
    assert md_path.is_file()
    assert html_path.is_file()


def test_compare_attribution_includes_diagnostics_and_weight_drift():
    base = _sample_report({"1": 0.9, "2": 0.1}, status="pass", retries=1)
    curr = _sample_report({"1": 0.1, "2": 0.9}, status="fail", retries=5)
    curr["diagnostics"] = [{"code": "UID_HOTKEY_DRIFT", "severity": "error"}]

    diff = compare.compare_reports(base, curr, max_weight_drift=0.05, max_retry_delta=2)
    assert diff["status"] == "fail"
    assert "diagnostic:UID_HOTKEY_DRIFT" in diff["attribution"]
    assert any(d.startswith("weight_drift (UID 1") for d in diff["attribution"])
    assert any(d.startswith("mev_retries (+4") for d in diff["attribution"])

    md = render.render_compare_markdown(diff)
    assert "Likely drivers:" in md
    assert "diagnostic:UID_HOTKEY_DRIFT" in md

    html_out = render.render_compare_html(diff)
    assert "Likely drivers:" in html_out
    assert "diagnostic:UID_HOTKEY_DRIFT" in html_out


def test_uid_hotkey_drift_renders_hold_recommendation():
    report = {
        "schema_version": "2.1",
        "scenario": "uid-reuse",
        "status": "fail",
        "exit_code": 1,
        "observed_weights": {"1": 0.1, "2": 0.9},
        "expected_weights": {"2": 0.9, "3": 0.1},
        "drift": [
            {
                "uid": 1,
                "hotkey_at_score": "5Old",
                "hotkey_at_finalized": "5Stranger",
                "expected_hotkey_weight": 0.0,
                "observed_weight": 0.1,
                "misassigned_weight": 0.1,
            }
        ],
        "diagnostics": [
            {
                "code": "UID_HOTKEY_DRIFT",
                "severity": "error",
                "title": "Finalized weights landed on a different hotkey than scored",
                "cause": "drift",
                "fix": "HOLD submission for drifted UIDs.",
                "retryable": False,
            }
        ],
    }
    md = render.render_markdown(report)
    assert "Recommended action: HOLD" in md
    html_out = render.render_html(report)
    assert "Recommended action: HOLD" in html_out


def test_compare_pass_and_info_diagnostics_produce_no_attribution():
    base = _sample_report({"1": 0.9, "2": 0.1}, status="pass", retries=1)
    curr = _sample_report({"1": 0.9, "2": 0.1}, status="pass", retries=2)
    curr["diagnostics"] = [
        {"code": "MEV_SHIELD_RETRIES_RECOVERED", "severity": "info"}
    ]
    diff = compare.compare_reports(base, curr)
    assert diff["status"] == "pass"
    assert diff["attribution"] == []
    assert "Likely drivers:" not in render.render_compare_markdown(diff)
    assert "Likely drivers:" not in render.render_compare_html(diff)
    assert "Likely drivers:" not in render.render_html(curr, compare_diff=diff)

    curr_fail = _sample_report({"1": 0.9, "2": 0.1}, status="fail", retries=2)
    curr_fail["diagnostics"] = [
        {"code": "MEV_SHIELD_RETRIES_RECOVERED", "severity": "info"}
    ]
    fail_diff = compare.compare_reports(base, curr_fail)
    assert fail_diff["status"] == "fail"
    assert "MEV_SHIELD_RETRIES_RECOVERED" not in " ".join(fail_diff["attribution"])
    assert not any(
        driver.startswith("diagnostic:") for driver in fail_diff["attribution"]
    )


def test_compare_attribution_covers_latency_ratio_and_finality_lag():
    base = _sample_report({"1": 0.9, "2": 0.1})
    curr = _sample_report({"1": 0.9, "2": 0.1}, status="fail")
    base["latency_ms"] = 100.0
    curr["latency_ms"] = 300.0
    base["tx_block"] = 100
    base["finalized_block"] = 106
    curr["tx_block"] = 100
    curr["finalized_block"] = 120

    diff = compare.compare_reports(base, curr, max_latency_ratio=2.0)
    assert diff["status"] == "fail"
    assert "latency_ratio (3.00x > 2.00x)" in diff["attribution"]
    assert "finality_lag (+14 blocks)" in diff["attribution"]


def test_weight_drift_format_and_render_html_compare_section_xss():
    base = _sample_report({"1": 0.9, "2": 0.1})
    curr = _sample_report({"1": 0.1, "2": 0.9}, status="fail")
    curr["diagnostics"] = [{"code": "<script>alert(1)</script>", "severity": "error"}]

    diff = compare.compare_reports(base, curr, max_weight_drift=0.05)
    drivers = " ".join(diff["attribution"])
    assert "weight_drift (UID 1 -0.8000, limit 0.0500)" in diff["attribution"]
    assert "-0.8000 > 0.0500" not in drivers

    html_out = render.render_html(curr, compare_diff=diff)
    assert "Likely drivers:" in html_out
    assert "<script>alert(1)</script>" not in html_out
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html_out


def test_uid_reuse_zero_misassigned_does_not_render_hold():
    report = {
        "schema_version": "2.1",
        "scenario": "uid-reuse",
        "status": "pass",
        "exit_code": 0,
        "observed_weights": {"2": 0.9, "3": 0.1},
        "expected_weights": {"2": 0.9, "3": 0.1},
        "drift": [
            {
                "uid": 1,
                "hotkey_at_score": "5Old",
                "hotkey_at_finalized": "5Stranger",
                "expected_hotkey_weight": 0.0,
                "observed_weight": 0.0,
                "misassigned_weight": 0.0,
            }
        ],
    }
    assert "Recommended action: HOLD" not in render.render_markdown(report)
    assert "Recommended action: HOLD" not in render.render_html(report)


def test_diagnose_uid_hotkey_drift_recommends_hold():
    findings = diagnostics.diagnose_error(
        "UID_HOTKEY_DRIFT: stranger hotkey received weight", status="error"
    )
    assert findings[0]["code"] == "UID_HOTKEY_DRIFT"
    assert "HOLD" in findings[0]["fix"]


def test_compare_markdown_sanitizes_attribution_cells():
    diff = {
        "status": "fail",
        "baseline_scenario": "a",
        "current_scenario": "b",
        "max_abs_drift": 0.8,
        "max_weight_drift_threshold": 0.05,
        "weights": [],
        "attribution": ["diag`x\ny | z //Bob"],
    }
    md = render.render_compare_markdown(diff)
    assert "diag'x y \\| z [REDACTED_URI]" in md
    assert "diag`x" not in md
    assert "//Bob" not in md
