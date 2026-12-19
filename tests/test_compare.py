"""Unit tests for baseline comparison and HTML/Markdown diff rendering."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from subnet_rehearsal import compare, render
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
