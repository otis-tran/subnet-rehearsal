"""Markdown rendering for sanitized reports and shared text-formatting helpers."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from . import report as report_mod

_SCENARIO_TITLES = {
    "healthy": "Healthy baseline",
    "slow-miner": "Slow miner latency check",
    "role-swap": "Role-swap fairness check",
    "stale-version": "Stale version_key regression",
    "uid-reuse": "UID reuse / hotkey drift regression",
    "swap-hotkey-trap": "swap_hotkey pending-commit trap",
}

_SCENARIO_EXPLANATIONS = {
    "healthy": "Both miners answered within the latency budget, so finalized weights split evenly (50% / 50%).",
    "slow-miner": "Miner B was intentionally delayed past the latency budget. Passing proves the validator penalized the slow miner on-chain.",
    "role-swap": "Miner A and Miner B swapped delay roles to rule out UID or ordering bias. Passing proves whichever miner is slow gets penalized.",
    "stale-version": "Verifies that the validator submits the chain's required weights_version so finalized weights actually reveal.",
    "uid-reuse": "Verifies finalized weights land on the scored hotkeys even after pruning reassigns a cached UID.",
    "swap-hotkey-trap": "Submits a pending weight commit and swaps the validator hotkey before reveal to catch RaoFoundation/subtensor#3368.",
}


def _is_num(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _md_cell(value: Any) -> str:
    text = str(value)
    text = text.replace("\r\n", " ").replace("\r", " ").replace("\n", " ")
    text = text.replace("|", "\\|").replace("`", "'")
    return text


def _fmt_num(value: Any, decimals: int = 2) -> str:
    if isinstance(value, bool) or value is None:
        return "—"
    if isinstance(value, (int, float)):
        return f"{value:.{decimals}f}"
    return str(value)


def _fmt_weight(value: Any) -> str:
    if isinstance(value, bool) or value is None:
        return "—"
    if isinstance(value, (int, float)):
        return f"{value:.4f}"
    return str(value)


def _fmt_weight_exact(value: Any) -> str:
    if isinstance(value, bool) or value is None:
        return "—"
    if isinstance(value, (int, float)):
        return f"{value:.6f}"
    return str(value)


def _fmt_duration(duration_ms: Any) -> str:
    if not isinstance(duration_ms, (int, float)) or isinstance(duration_ms, bool):
        return "—"
    if duration_ms >= 1000:
        return f"{duration_ms / 1000:.2f}s"
    return f"{duration_ms:.1f} ms"


def _fmt_ram(peak_bytes: Any) -> str:
    if not isinstance(peak_bytes, (int, float)) or isinstance(peak_bytes, bool):
        return "—"
    return f"{peak_bytes / (1024**3):.2f} GiB"


def _fmt_fee(fee_rao: Any) -> str:
    if not isinstance(fee_rao, (int, float)) or isinstance(fee_rao, bool):
        return "—"
    tao = fee_rao / 1_000_000_000
    return f"{int(fee_rao):,} rao ({tao:.6f} τ)"


def _weight_rows(data: Mapping[str, Any]) -> list[dict[str, Any]]:
    expected = data.get("expected_weights")
    observed = data.get("observed_weights")
    miners = data.get("miners") or []
    tolerance = data.get("weight_tolerance")
    exp_map = expected if isinstance(expected, Mapping) else {}
    obs_map = observed if isinstance(observed, Mapping) else {}

    miner_by_uid: dict[str, Mapping[str, Any]] = {}
    for miner in miners:
        if isinstance(miner, Mapping) and miner.get("uid") is not None:
            miner_by_uid[str(miner["uid"])] = miner

    uids = sorted(
        {str(k) for k in exp_map} | {str(k) for k in obs_map} | set(miner_by_uid),
        key=lambda x: (0, int(x)) if x.isdigit() else (1, x),
    )
    rows: list[dict[str, Any]] = []
    for uid in uids:
        miner = miner_by_uid.get(uid, {})
        exp_val = exp_map.get(uid)
        obs_val = obs_map.get(uid)
        if (
            isinstance(observed, Mapping)
            and obs_val is None
            and data.get("status") != "error"
            and _is_num(exp_val)
            and float(exp_val) == 0.0
        ):
            obs_val = 0.0
        delta: float | None = None
        state = "unknown"
        if _is_num(exp_val) and _is_num(obs_val):
            delta = float(obs_val) - float(exp_val)
            tol = float(tolerance) if _is_num(tolerance) else 1e-4
            state = "ok" if abs(delta) <= tol else "mismatch"
        elif data.get("status") == "error":
            state = "missing"
        rows.append(
            {
                "uid": uid,
                "name": str(miner.get("name") or f"uid-{uid}"),
                "latency_ms": miner.get("latency_ms"),
                "injected_delay_ms": miner.get("injected_delay_ms"),
                "status_code": miner.get("status_code"),
                "expected": exp_val,
                "observed": obs_val,
                "delta": delta,
                "state": state,
                "error": miner.get("error"),
            }
        )
    return rows


def _human_summary(data: Mapping[str, Any], rows: list[dict[str, Any]]) -> tuple[str, str, str]:
    """Return (headline, explanation, next_step) in plain human language."""
    status = str(data.get("status", "unknown")).lower()
    scenario = str(data.get("scenario", "rehearsal"))
    mismatch_rows = [r for r in rows if r["state"] == "mismatch"]
    total = len(rows)

    if status == "pass":
        headline = _SCENARIO_TITLES.get(scenario, scenario) + " passed"
        explanation = _SCENARIO_EXPLANATIONS.get(
            scenario,
            "All observed miner latencies and finalized on-chain weights matched expectations.",
        )
        return headline, explanation, ""

    if status == "fail":
        if mismatch_rows:
            headline = f"Regression detected — {len(mismatch_rows)} of {total} miners received wrong finalized weights"
            explanation = (
                "The validator's finalized on-chain weights did not match the expected policy "
                "for this scenario. Inspect the breakdown below to see which miner was mis-scored."
            )
            next_step = (
                f"Review validator scoring logic for {scenario}, fix the weight assignment, "
                f"and re-run `sr run {scenario} --json` to confirm exit 0."
            )
        else:
            headline = "Scenario assertion failed"
            explanation = str(data.get("error") or "One or more expected scenario invariants failed.")
            next_step = f"Inspect the error details below and re-run `sr run {scenario} --json`."
        return headline, explanation, next_step

    headline = "Rehearsal could not complete (operational error)"
    explanation = str(data.get("error") or "An infrastructure, RPC, or setup error stopped this run before verification finished.")
    next_step = "Run `sr doctor --json` and `sr reset --json` to verify Docker, port 9944, and clean state before retrying."
    return headline, explanation, next_step


def render_markdown(
    raw_report: Mapping[str, Any],
    *,
    compare_diff: Mapping[str, Any] | None = None,
) -> str:
    """Render a concise Markdown summary suitable for PR comments and Job Summary."""
    data = report_mod.serialize_report(raw_report)
    status = str(data.get("status", "unknown")).upper()
    exit_code = data.get("exit_code", "—")
    scenario = data.get("scenario", "—")

    lines = [
        f"### SubnetRehearsal · `{_md_cell(status)}` (exit `{_md_cell(exit_code)}`)",
        "",
        "| Field | Value |",
        "| --- | --- |",
        f"| Scenario | `{_md_cell(scenario)}` |",
        f"| Run ID | `{_md_cell(data.get('run_id', '—'))}` |",
        f"| Stage | `{_md_cell(data.get('stage', '—'))}` |",
        f"| NetUID / Validator UID | `{_md_cell(data.get('netuid', '—'))}` / `{_md_cell(data.get('validator_uid', '—'))}` |",
        f"| Extrinsic ID | `{_md_cell(data.get('extrinsic_id', '—'))}` |",
        f"| Blocks (`tx / finalized`) | `{_md_cell(data.get('tx_block', '—'))}` / `{_md_cell(data.get('finalized_block', '—'))}` |",
        f"| Reveal round | `{_md_cell(data.get('reveal_round', '—'))}` |",
        f"| Latency budget | `{_md_cell(_fmt_num(data.get('latency_budget_ms'), 1))} ms` |",
        f"| Retries / Attempts | `{_md_cell(data.get('retry_count', 0))}` / `{_md_cell(data.get('attempts', 0))}` |",
        f"| Carrier fee | `{_md_cell(_fmt_fee(data.get('carrier_fee_rao')))}` |",
        f"| Duration | `{_md_cell(_fmt_duration(data.get('duration_ms')))}` |",
        f"| Peak RAM | `{_md_cell(_fmt_ram(data.get('peak_ram_bytes')))}` (`{_md_cell(data.get('peak_ram_method', '—'))}`) |",
    ]
    adapter = data.get("adapter")
    integration_type = data.get("integration_type")
    if adapter:
        adapter_label = f"{_md_cell(adapter)} ({_md_cell(integration_type)})" if integration_type else _md_cell(adapter)
        lines.append(f"| Adapter | `{adapter_label}` |")
    if data.get("payload_source"):
        lines.append(f"| Payload source | `{_md_cell(data.get('payload_source'))}` |")
    if "retryable" in data:
        lines.append(f"| Retryable | `{_md_cell(str(bool(data.get('retryable'))).lower())}` |")
    manifest = data.get("evidence_manifest")
    if isinstance(manifest, Mapping) and manifest.get("report_sha256"):
        lines.append(
            f"| Evidence SHA-256 | `{_md_cell(manifest.get('report_sha256'))}` |"
        )
    lines.append("")

    divergence = data.get("divergence_summary")
    if isinstance(divergence, Mapping):
        offline_label = str(divergence.get("offline_status", "—")).upper()
        localnet_label = str(divergence.get("localnet_status", "—")).upper()
        diag_code = divergence.get("diagnostic_code") or "—"
        lines.extend(
            [
                "#### Mock-vs-Chain Divergence Card",
                "",
                "| Offline (mock scoring) | Localnet finalized | Divergent | Diagnostic |",
                "| --- | --- | --- | --- |",
                (
                    f"| **Mock/Offline: {_md_cell(offline_label)}** | "
                    f"**Localnet: {_md_cell(localnet_label)}** | "
                    f"**{'YES' if divergence.get('divergent') else 'NO'}** | `{_md_cell(diag_code)}` |"
                ),
                "",
                f"> Source: {_md_cell(divergence.get('offline_source', '—'))}",
                "",
            ]
        )

    timeline = data.get("timeline")
    if isinstance(timeline, Mapping):
        reveal = timeline.get("reveal_window")
        reveal_map = reveal if isinstance(reveal, Mapping) else {}
        tx_block = timeline.get("tx_block", "—")
        finalized_block = reveal_map.get("finalized_block", "—")
        finalized_state = "filled" if reveal_map.get("weights_finalized") else "empty"
        lines.extend(
            [
                "#### Silent-drop timeline",
                "",
                (
                    f"`tx_block={_md_cell(tx_block)}` → `reveal_block={_md_cell(finalized_block)}` → "
                    f"`finalized: {_md_cell(finalized_state)}`"
                ),
                "",
                "| Field | Value |",
                "| --- | --- |",
                f"| tx_block | `{_md_cell(tx_block)}` |",
                f"| chain_weights_version | `{_md_cell(timeline.get('chain_weights_version', '—'))}` |",
                f"| submitted_version_key | `{_md_cell(timeline.get('submitted_version_key', '—'))}` |",
                f"| reveal_round | `{_md_cell(reveal_map.get('reveal_round', '—'))}` |",
                f"| finalized_block | `{_md_cell(finalized_block)}` |",
                f"| commit_reveal_enabled | `{_md_cell(str(reveal_map.get('commit_reveal_enabled', '—')).lower())}` |",
                f"| weights_finalized | `{_md_cell(str(reveal_map.get('weights_finalized', False)).lower())}` |",
                "",
            ]
        )

    drift = data.get("drift")
    if isinstance(drift, list) and drift:
        lines.extend(
            [
                "#### UID reuse / hotkey drift",
                "",
                "| UID | Hotkey at score | Hotkey at finalized | Expected weight | Observed weight | Misassigned |",
                "| ---: | --- | --- | ---: | ---: | ---: |",
            ]
        )
        has_misassigned = False
        for row in drift:
            if not isinstance(row, Mapping):
                continue
            misassigned = row.get("misassigned_weight", 0.0)
            if _is_num(misassigned) and float(misassigned) > 1e-6:
                has_misassigned = True
            lines.append(
                f"| `{_md_cell(row.get('uid', '—'))}` | "
                f"`{_md_cell(report_mod.redact_text(str(row.get('hotkey_at_score') or '—')))}` | "
                f"`{_md_cell(report_mod.redact_text(str(row.get('hotkey_at_finalized') or '—')))}` | "
                f"`{_md_cell(_fmt_weight(row.get('expected_hotkey_weight')))}` | "
                f"`{_md_cell(_fmt_weight(row.get('observed_weight')))}` | "
                f"**{_md_cell(_fmt_weight(misassigned))}** |"
            )
        if has_misassigned:
            lines.append(
                "\n> **Recommended action: HOLD** — Do not submit cached UIDs when hotkey drift is "
                "detected; hold submission and re-map scores through the current UID-to-hotkey view."
            )
        lines.append("")

    diags = data.get("diagnostics")
    if isinstance(diags, list) and diags:
        lines.extend(["#### Diagnostics", ""])
        for item in diags:
            if not isinstance(item, Mapping):
                continue
            lines.append(
                f"- **`{_md_cell(item.get('code', '—'))}`** "
                f"(`retryable: {_md_cell(str(bool(item.get('retryable'))).lower())}`): "
                f"{_md_cell(item.get('title', ''))} — {_md_cell(item.get('fix', ''))}"
            )
        lines.append("")

    if data.get("error"):
        err_txt = str(data["error"]).replace("\r\n", "\n").replace("\n", "\n> ")
        lines.extend([f"> **Error:** {err_txt}", ""])
    if data.get("cleanup_error"):
        clean_txt = str(data["cleanup_error"]).replace("\r\n", "\n").replace("\n", "\n> ")
        lines.extend([f"> **Cleanup error:** {clean_txt}", ""])
    if data.get("dispatch_error"):
        lines.extend([f"> **Dispatch error:** `{_md_cell(data['dispatch_error'])}`", ""])

    rows = _weight_rows(data)
    if rows:
        lines.extend(
            [
                "#### Miner latency & finalized weight reconciliation",
                "",
                "| Miner | UID | Latency | Delay | HTTP | Expected | Observed | Delta | Check |",
                "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |",
            ]
        )
        for row in rows:
            delta_str = f"{row['delta']:+.6f}" if row["delta"] is not None else "—"
            delay_str = f"{row['injected_delay_ms']} ms" if row["injected_delay_ms"] is not None else "—"
            lat_str = f"{_fmt_num(row['latency_ms'], 2)} ms" if row["latency_ms"] is not None else "—"
            http_str = str(row["status_code"]) if row["status_code"] is not None else "—"
            check = row["state"].upper()
            lines.append(
                f"| `{_md_cell(row['name'])}` | `{_md_cell(row['uid'])}` | `{_md_cell(lat_str)}` | `{_md_cell(delay_str)}` | `{_md_cell(http_str)}` | "
                f"`{_md_cell(_fmt_weight_exact(row['expected']))}` | `{_md_cell(_fmt_weight_exact(row['observed']))}` | `{_md_cell(delta_str)}` | **{check}** |"
            )
        lines.append("")

    tol = data.get("weight_tolerance")
    if _is_num(tol):
        lines.append(f"Weight quantization tolerance (u16): `{tol:.6e}`.")
        lines.append("")

    if compare_diff is not None:
        from .render_compare import render_compare_markdown

        lines.append(render_compare_markdown(compare_diff).rstrip())
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def format_attribution_md(diff: Mapping[str, Any]) -> str:
    """Render the ``Likely drivers`` line shared by compare Markdown output."""
    attribution = diff.get("attribution")
    if not isinstance(attribution, list) or not attribution:
        return ""
    drivers = ", ".join(
        f"`{_md_cell(report_mod.redact_text(str(d)))}`" for d in attribution
    )
    return f"- **Likely drivers:** {drivers}"
