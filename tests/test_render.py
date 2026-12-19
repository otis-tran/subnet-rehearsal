"""Unit tests for self-contained HTML and Markdown report rendering."""

from __future__ import annotations

import json
from pathlib import Path

from subnet_rehearsal import cli, render

PASS_REPORT = {
    "schema_version": "2.0",
    "run_id": "abc123def456",
    "scenario": "slow-miner",
    "stage": "completed",
    "status": "pass",
    "exit_code": 0,
    "netuid": 2,
    "validator_uid": 0,
    "extrinsic_id": "147-0002",
    "tx_block": 147,
    "finalized_block": 153,
    "reveal_round": 34757005,
    "latency_budget_ms": 1000.0,
    "expected_weights": {"1": 0.9, "2": 0.1},
    "observed_weights": {"1": 0.8999958800829476, "2": 0.10000411991705234},
    "weight_tolerance": 3.0518043793392844e-05,
    "miners": [
        {"name": "miner-a", "uid": 1, "ok": True, "latency_ms": 1.17, "injected_delay_ms": 0, "status_code": 200},
        {"name": "miner-b", "uid": 2, "ok": True, "latency_ms": 1502.78, "injected_delay_ms": 1500, "status_code": 200},
    ],
    "attempts": 14,
    "retry_count": 9,
    "carrier_fee_rao": 1246278,
    "duration_ms": 80775.662,
    "peak_ram_bytes": 1794060288,
    "peak_ram_method": "cgroup:memory.peak",
    "mnemonic": "should never leak",
}

FAIL_REPORT = {
    **PASS_REPORT,
    "status": "fail",
    "exit_code": 1,
    "stage": "verify_outcome",
    "observed_weights": {"1": 0.10000411991705234, "2": 0.8999958800829476},
    "error": "Weight mismatch <script>alert(1)</script> //Bob",
}


def test_render_html_pass_is_human_readable_and_offline():
    out = render.render_html(PASS_REPORT)
    assert "<!DOCTYPE html>" in out
    assert "Slow miner latency check passed" in out
    assert "Miner B was intentionally delayed" in out
    assert "Block 153" in out
    assert "9 retries" in out
    assert "Across 14 tx attempts" in out
    assert "Copy PR summary" in out
    assert "should never leak" not in out
    assert "https://" not in out
    assert "http://" not in out


def test_render_html_fail_escapes_error_and_counts_mismatches():
    out = render.render_html(FAIL_REPORT)
    assert "Regression detected — 2 of 2 miners received wrong finalized weights" in out
    assert "Suggested next step:" in out
    assert "MISMATCH" in out
    assert "<script>alert(1)</script>" not in out
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in out
    assert "//Bob" not in out


def test_render_markdown_contains_table_and_evidence():
    md = render.render_markdown(FAIL_REPORT)
    assert "### SubnetRehearsal · `FAIL` (exit `1`)" in md
    assert "| `miner-a` |" in md
    assert "**MISMATCH**" in md
    assert "147" in md and "153" in md
    assert "//Bob" not in md
    assert "should never leak" not in md


def test_cli_report_subcommand_writes_files(tmp_path: Path):
    src = tmp_path / "report.json"
    html_out = tmp_path / "report.html"
    md_out = tmp_path / "report.md"
    src.write_text(json.dumps(PASS_REPORT), encoding="utf-8")

    rc = cli.main(["report", "--input", str(src), "--html", str(html_out), "--markdown", str(md_out), "--json"])
    assert rc == 0
    assert html_out.is_file() and "PASS · exit 0" in html_out.read_text(encoding="utf-8")
    assert md_out.is_file() and "### SubnetRehearsal" in md_out.read_text(encoding="utf-8")


def test_render_html_escapes_latency_budget_xss_and_no_double_escape():
    payload = {
        **PASS_REPORT,
        "latency_budget_ms": "<img src=x onerror=alert(1)>",
        "tx_block": "10<7>",
        "finalized_block": "11&4",
    }
    out = render.render_html(payload)
    assert "<img src=x onerror=alert(1)>" not in out
    assert "&lt;img src=x onerror=alert(1)&gt;" in out
    assert "TX 10&lt;7&gt; → FIN 11&amp;4" in out
    assert "&amp;lt;" not in out
    assert "&amp;amp;" not in out


def test_render_dropped_zero_uid_and_bool_rejection():
    dropped_zero = {
        **PASS_REPORT,
        "expected_weights": {"1": 1.0, "2": 0.0},
        "observed_weights": {"1": 1.0},
    }
    rows = render._weight_rows(dropped_zero)
    by_uid = {r["uid"]: r for r in rows}
    assert by_uid["2"]["observed"] == 0.0
    assert by_uid["2"]["delta"] == 0.0
    assert by_uid["2"]["state"] == "ok"

    out = render.render_html(dropped_zero)
    assert "2/2 miners matched finalized weights" in out
    assert "UNKNOWN" not in out

    bool_report = {
        **PASS_REPORT,
        "expected_weights": {"1": True, "2": False},
        "observed_weights": {"1": 1.0, "2": 0.0},
    }
    bool_rows = render._weight_rows(bool_report)
    assert all(r["state"] == "unknown" for r in bool_rows)


def test_render_svg_widens_label_column_and_clips_long_names():
    long_report = {
        **PASS_REPORT,
        "miners": [
            {"name": "template-miner-alpha-extra-long-name", "uid": 1, "ok": True, "latency_ms": 5.0, "injected_delay_ms": 0, "status_code": 200},
            {"name": "miner-b", "uid": 2, "ok": True, "latency_ms": 15.0, "injected_delay_ms": 0, "status_code": 200},
        ],
    }
    out = render.render_html(long_report)
    svg_weight = render._build_weight_svg(render._weight_rows(long_report))
    assert "template-miner-alpha-extra-long-name" not in svg_weight
    assert "…" in svg_weight
    assert 'x="200"' in svg_weight
    assert 'x="200"' in out


def test_render_markdown_escapes_table_special_chars():
    tricky = {
        **PASS_REPORT,
        "scenario": "bad|scen`ario\nline2",
        "miners": [
            {"name": "miner|a`1\nx", "uid": 1, "ok": True, "latency_ms": 1.0, "injected_delay_ms": 0, "status_code": 200},
            {"name": "miner-b", "uid": 2, "ok": True, "latency_ms": 2.0, "injected_delay_ms": 0, "status_code": 200},
        ],
    }
    md = render.render_markdown(tricky)
    assert "`bad\\|scen'ario line2`" in md
    assert "`miner\\|a'1 x`" in md


def test_report_redaction_and_sensitive_key_matching():
    from subnet_rehearsal import report as report_mod

    text = (
        "mnemonic: abandon ability able about above absent absorb abstract absurd abuse access accident, "
        "password=my-secret-pw token=tok_12345 api_key=ak_999 Authorization: Bearer eyJhbGciOiJIUzI1NiJ9 "
        "key://Bob http://127.0.0.1:9944 ws://localhost:9944"
    )
    redacted = report_mod.redact_text(text)
    assert "abandon" not in redacted
    assert "accident" not in redacted
    assert "my-secret-pw" not in redacted
    assert "tok_12345" not in redacted
    assert "ak_999" not in redacted
    assert "eyJhbGciOiJIUzI1NiJ9" not in redacted
    assert "//Bob" not in redacted
    assert "http://127.0.0.1:9944" in redacted
    assert "ws://localhost:9944" in redacted

    serialized = report_mod.serialize_report(
        {
            "status": "fail",
            "exit_code": 1,
            "dispatch_error": {
                "security": "ok",
                "during": "reveal",
                "environment": "localnet",
                "Token": "FundsUnavailable",
                "token": "secret-val",
                "mnemonic": "word1 word2",
            },
        }
    )
    de = serialized["dispatch_error"]
    assert de["security"] == "ok"
    assert de["during"] == "reveal"
    assert de["environment"] == "localnet"
    assert de["Token"] == "FundsUnavailable"
    assert "token" not in de
    assert "mnemonic" not in de
