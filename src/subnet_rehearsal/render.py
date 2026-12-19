"""HTML rendering for sanitized SubnetRehearsal reports (re-exporting Markdown/compare helpers)."""

from __future__ import annotations

import html
import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from . import compare as compare_mod
from . import evidence as evidence_mod
from . import report as report_mod
from .render_compare import (
    format_attribution_html,
    render_compare_files,
    render_compare_html,
    render_compare_markdown,
)
from .render_markdown import (
    _fmt_duration,
    _fmt_fee,
    _fmt_num,
    _fmt_ram,
    _fmt_weight,
    _human_summary,
    _is_num,
    _weight_rows,
    format_attribution_md,
    render_markdown,
)
from .render_style import report_style_css

__all__ = [
    "_build_weight_svg",
    "_weight_rows",
    "format_attribution_html",
    "format_attribution_md",
    "render_compare_files",
    "render_compare_html",
    "render_compare_markdown",
    "render_html",
    "render_markdown",
    "render_report_files",
]


def _svg_label(name: Any, uid: Any, max_chars: int = 24) -> str:
    raw = f"{name} (UID {uid})"
    if len(raw) > max_chars:
        raw = raw[: max_chars - 1] + "…"
    return html.escape(raw)



def _build_hero_graphic(rows: list[dict[str, Any]], tx_block: str, finalized_block: str, status: str) -> str:
    """Compact offline SVG visual panel echoing technical blueprint aesthetics."""
    bars = []
    xs = (34, 72)
    for idx, row in enumerate(rows[:2]):
        x = xs[idx]
        exp_val = float(row["expected"]) if _is_num(row["expected"]) else 0.0
        obs_val = float(row["observed"]) if _is_num(row["observed"]) else 0.0
        exp_h = max(6.0, min(1.0, exp_val) * 76.0)
        obs_h = max(6.0, min(1.0, obs_val) * 76.0)
        obs_cls = "bar-mismatch" if row["state"] == "mismatch" else "bar-ok"
        bars.extend(
            [
                f'<rect x="{x}" y="{112 - exp_h:.1f}" width="12" height="{exp_h:.1f}" rx="2" class="bar-expected"/>',
                f'<rect x="{x + 15}" y="{112 - obs_h:.1f}" width="12" height="{obs_h:.1f}" rx="2" class="{obs_cls}"/>',
                f'<text x="{x + 13}" y="128" text-anchor="middle" class="svg-val">U{html.escape(row["uid"])}</text>',
            ]
        )
    status_cls = f"status-dot-{status}"
    tx_lbl = html.escape(tx_block)
    fin_lbl = html.escape(finalized_block)
    return "\n".join(
        [
            '<svg class="hero-svg" viewBox="0 0 280 156" role="img" aria-labelledby="hero-gfx-title">',
            '<title id="hero-gfx-title">On-chain verification visual summary</title>',
            '<rect x="1" y="1" width="278" height="154" rx="2" class="gfx-frame"/>',
            '<text x="16" y="22" class="svg-legend">WEIGHTS SNAPSHOT</text>',
            *bars,
            '<line x1="20" y1="112" x2="112" y2="112" class="gfx-axis"/>',
            '<rect x="128" y="34" width="134" height="44" rx="2" class="gfx-card"/>',
            f'<circle cx="248" cy="46" r="3.5" class="{status_cls}"/>',
            '<text x="140" y="52" class="svg-legend">FINALITY PATH</text>',
            f'<text x="140" y="69" class="gfx-mono">TX {tx_lbl} → FIN {fin_lbl}</text>',
            '<rect x="128" y="88" width="134" height="44" rx="2" class="gfx-card"/>',
            '<text x="140" y="106" class="svg-legend">VERDICT</text>',
            f'<text x="140" y="123" class="gfx-verdict-{html.escape(status)}">{status.upper()}</text>',
            "</svg>",
        ]
    )


def _build_weight_svg(rows: list[dict[str, Any]]) -> str:
    if not rows:
        return ""
    height = 38 + len(rows) * 58
    bar_x = 200
    bar_max = 380
    parts = [
        f'<svg class="chart-svg" viewBox="0 0 700 {height}" role="img" aria-labelledby="weights-title weights-desc">',
        '<title id="weights-title">Expected versus observed finalized weights</title>',
        '<desc id="weights-desc">Horizontal bar comparison per miner UID showing expected target weight and observed on-chain finalized weight.</desc>',
        f'<text x="{bar_x + 16}" y="18" class="svg-legend">Expected</text>',
        f'<rect x="{bar_x}" y="10" width="10" height="8" rx="1" class="bar-expected"/>',
        f'<text x="{bar_x + 110}" y="18" class="svg-legend">Observed (match)</text>',
        f'<rect x="{bar_x + 94}" y="10" width="10" height="8" rx="1" class="bar-ok"/>',
        f'<text x="{bar_x + 250}" y="18" class="svg-legend">Observed (mismatch)</text>',
        f'<rect x="{bar_x + 234}" y="10" width="10" height="8" rx="1" class="bar-mismatch"/>',
    ]
    for idx, row in enumerate(rows):
        y = 36 + idx * 58
        exp_val = float(row["expected"]) if _is_num(row["expected"]) else 0.0
        obs_val = float(row["observed"]) if _is_num(row["observed"]) else 0.0
        exp_w = max(0.0, min(1.0, exp_val)) * bar_max
        obs_w = max(0.0, min(1.0, obs_val)) * bar_max
        obs_cls = "bar-mismatch" if row["state"] == "mismatch" else "bar-ok"
        label = _svg_label(row["name"], row["uid"])
        exp_txt = html.escape(_fmt_weight(row["expected"]))
        obs_txt = html.escape(_fmt_weight(row["observed"]))
        parts.extend(
            [
                f'<text x="0" y="{y + 18}" class="svg-label">{label}</text>',
                f'<rect x="{bar_x}" y="{y}" width="{bar_max}" height="12" rx="1" class="bar-track"/>',
                f'<rect x="{bar_x}" y="{y}" width="{exp_w:.1f}" height="12" rx="1" class="bar-expected"/>',
                f'<text x="{bar_x + bar_max + 10}" y="{y + 10}" class="svg-val">{exp_txt}</text>',
                f'<rect x="{bar_x}" y="{y + 18}" width="{bar_max}" height="12" rx="1" class="bar-track"/>',
                f'<rect x="{bar_x}" y="{y + 18}" width="{obs_w:.1f}" height="12" rx="1" class="{obs_cls}"/>',
                f'<text x="{bar_x + bar_max + 10}" y="{y + 28}" class="svg-val">{obs_txt}</text>',
            ]
        )
    parts.append("</svg>")
    return "\n".join(parts)


def _build_latency_svg(rows: list[dict[str, Any]], budget_ms: Any) -> str:
    if not rows:
        return ""
    budget = float(budget_ms) if _is_num(budget_ms) and budget_ms > 0 else 1000.0
    observed_max = max(
        [float(r["latency_ms"]) for r in rows if _is_num(r["latency_ms"])] + [budget]
    )
    scale_max = max(budget * 1.2, observed_max * 1.12)
    bar_x = 200
    bar_max = 380
    budget_x = bar_x + (budget / scale_max) * bar_max
    height = 38 + len(rows) * 44
    parts = [
        f'<svg class="chart-svg" viewBox="0 0 700 {height}" role="img" aria-labelledby="latency-title latency-desc">',
        '<title id="latency-title">HTTP miner latency versus budget</title>',
        '<desc id="latency-desc">Observed response latency in milliseconds compared against the configured latency budget.</desc>',
        f'<line x1="{budget_x:.1f}" y1="22" x2="{budget_x:.1f}" y2="{height - 6}" class="budget-line"/>',
        f'<text x="{budget_x:.1f}" y="14" text-anchor="middle" class="svg-budget">Budget {_fmt_num(budget, 0)} ms</text>',
    ]
    for idx, row in enumerate(rows):
        y = 34 + idx * 44
        lat = float(row["latency_ms"]) if _is_num(row["latency_ms"]) else 0.0
        w = max(2.0 if lat > 0 else 0.0, min(1.0, lat / scale_max) * bar_max)
        cls = "bar-slow" if lat > budget else "bar-ok"
        label = _svg_label(row["name"], row["uid"])
        lat_txt = html.escape(f"{_fmt_num(row['latency_ms'], 1)} ms")
        parts.extend(
            [
                f'<text x="0" y="{y + 14}" class="svg-label">{label}</text>',
                f'<rect x="{bar_x}" y="{y + 2}" width="{bar_max}" height="14" rx="1" class="bar-track"/>',
                f'<rect x="{bar_x}" y="{y + 2}" width="{w:.1f}" height="14" rx="1" class="{cls}"/>',
                f'<text x="{bar_x + bar_max + 10}" y="{y + 13}" class="svg-val">{lat_txt}</text>',
            ]
        )
    parts.append("</svg>")
    return "\n".join(parts)


def _build_compare_section(compare_diff: Mapping[str, Any] | None) -> str:
    if compare_diff is None:
        return ""
    diff_status = str(compare_diff.get("status", "error")).lower()
    pill_cls = "pill-ok" if diff_status == "pass" else "pill-mismatch"
    badge = "PASS" if diff_status == "pass" else "FAIL"
    base_scen = html.escape(str(compare_diff.get("baseline_scenario") or "—"))
    curr_scen = html.escape(str(compare_diff.get("current_scenario") or "—"))
    max_drift = html.escape(_fmt_weight(compare_diff.get("max_abs_drift")))
    threshold = html.escape(_fmt_weight(compare_diff.get("max_weight_drift_threshold")))

    diff_rows: list[str] = []
    for row in compare_diff.get("weights", []):
        uid = html.escape(str(row.get("uid", "")))
        b_val = html.escape(_fmt_weight(row.get("baseline")))
        c_val = html.escape(_fmt_weight(row.get("current")))
        delta = row.get("delta")
        delta_s = html.escape(f"{delta:+.4f}" if _is_num(delta) else "—")
        abs_delta_s = html.escape(_fmt_weight(row.get("abs_delta")))
        row_ok = str(row.get("status", "")).lower() == "pass"
        row_cls = "pill-ok" if row_ok else "pill-mismatch"
        row_label = "PASS" if row_ok else "FAIL"
        diff_rows.append(
            "<tr>"
            f'<td class="mono">{uid}</td>'
            f'<td class="num mono">{b_val}</td>'
            f'<td class="num mono">{c_val}</td>'
            f'<td class="num mono">{delta_s}</td>'
            f'<td class="num mono">{abs_delta_s}</td>'
            f'<td><span class="pill {row_cls}">{row_label}</span></td>'
            "</tr>"
        )

    deltas: list[str] = []
    if _is_num(compare_diff.get("latency_delta_ms")):
        deltas.append(f"Latency delta: {compare_diff['latency_delta_ms']:+.1f} ms")
    if _is_num(compare_diff.get("retry_delta")):
        deltas.append(f"Retry delta: {int(compare_diff['retry_delta']):+d}")
    if _is_num(compare_diff.get("finality_lag_delta_blocks")):
        deltas.append(f"Finality lag delta: {int(compare_diff['finality_lag_delta_blocks']):+d} blocks")
    delta_line = (
        f'<p class="muted mono">{html.escape(" · ".join(deltas))}</p>' if deltas else ""
    )

    attribution_html = format_attribution_html(compare_diff, css_class="detail-line")

    reasons = [
        f'<li>{html.escape(report_mod.redact_text(str(r)))}</li>'
        for r in compare_diff.get("reasons", [])
    ]
    warnings = [
        f'<li>{html.escape(report_mod.redact_text(str(w)))}</li>'
        for w in compare_diff.get("warnings", [])
    ]
    notes_html = ""
    if reasons:
        notes_html += f'<p class="detail-line"><strong>Drift failures:</strong></p><ul>{"".join(reasons)}</ul>'
    if warnings:
        notes_html += f'<p class="detail-line"><strong>Warnings:</strong></p><ul>{"".join(warnings)}</ul>'

    return f"""
        <section class="card" aria-labelledby="compare-heading">
          <div class="section-head">
            <h2 id="compare-heading">Baseline comparison (sr compare)</h2>
            <span class="pill {pill_cls}">{badge}</span>
          </div>
          <p class="muted">
            Scenario: <span class="mono">{base_scen}</span> → <span class="mono">{curr_scen}</span>
            · Max weight drift: <strong class="mono">{max_drift}</strong> (limit <span class="mono">{threshold}</span>)
          </p>
          {delta_line}
          {attribution_html}
          <div class="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>UID</th>
                  <th class="num">Baseline</th>
                  <th class="num">Current</th>
                  <th class="num">Delta</th>
                  <th class="num">Abs delta</th>
                  <th>Status</th>
                </tr>
              </thead>
              <tbody>
                {''.join(diff_rows)}
              </tbody>
            </table>
          </div>
          {notes_html}
        </section>
    """


def _build_manifest_section(data: Mapping[str, Any]) -> str:
    manifest = data.get("evidence_manifest")
    computed_sha = evidence_mod.canonical_report_sha256(data)
    if isinstance(manifest, Mapping) and isinstance(manifest.get("report_sha256"), str):
        recorded_sha = str(manifest["report_sha256"])
        intact = recorded_sha == computed_sha
        pill_cls = "pill-ok" if intact else "pill-mismatch"
        pill_label = "INTACT" if intact else "TAMPERED"
        rows = [
            ("Manifest version", manifest.get("manifest_version", "—")),
            ("Recorded SHA-256", recorded_sha),
            ("Computed SHA-256", computed_sha),
            ("Git SHA", manifest.get("git_sha") or "—"),
            ("Image digest", manifest.get("image_digest") or "—"),
            ("SDK version", manifest.get("sdk_version") or "—"),
            ("Python / Platform", f"{manifest.get('python_version') or '—'} · {manifest.get('platform') or '—'}"),
        ]
    else:
        pill_cls = "pill-unknown"
        pill_label = "UNSIGNED"
        rows = [
            ("Computed SHA-256", computed_sha),
            ("Manifest status", "Not embedded in input report.json"),
        ]

    rows_html = "".join(
        f'<tr><td>{html.escape(label)}</td><td class="mono">{html.escape(str(val))}</td></tr>'
        for label, val in rows
    )
    return f"""
        <section class="card" aria-labelledby="manifest-heading">
          <div class="section-head">
            <h2 id="manifest-heading">SHA-256 evidence manifest</h2>
            <span class="pill {pill_cls}">{pill_label}</span>
          </div>
          <p class="muted">Tamper-evident canonical JSON digest bound to environment metadata. Verify with <code class="mono">sr verify-evidence report.json --json</code>.</p>
          <div class="table-wrap">
            <table>
              <tbody>{rows_html}</tbody>
            </table>
          </div>
        </section>
    """


def _build_divergence_card(data: Mapping[str, Any]) -> str:
    divergence = data.get("divergence_summary")
    if not isinstance(divergence, Mapping):
        return ""
    offline = str(divergence.get("offline_status", "—")).upper()
    localnet = str(divergence.get("localnet_status", "—")).upper()
    divergent = bool(divergence.get("divergent"))
    pill_cls = "pill-mismatch" if divergent else "pill-ok"
    badge = "DIVERGENT" if divergent else "ALIGNED"
    offline_cls = "pill-ok" if offline == "PASS" else "pill-mismatch"
    localnet_cls = "pill-ok" if localnet == "PASS" else "pill-mismatch"
    diag_code = html.escape(str(divergence.get("diagnostic_code") or "—"))
    source = html.escape(report_mod.redact_text(str(divergence.get("offline_source") or "—")))
    return f"""
        <section class="card" aria-labelledby="divergence-heading">
          <div class="section-head">
            <h2 id="divergence-heading">Mock-vs-Chain Divergence Card</h2>
            <span class="pill {pill_cls}">{badge}</span>
          </div>
          <p class="muted">Offline mock checks passed while the real localnet caught a silent validator failure.</p>
          <div class="table-wrap">
            <table>
              <thead>
                <tr><th>Offline / mock</th><th>Localnet finalized</th><th>Diagnostic</th></tr>
              </thead>
              <tbody>
                <tr>
                  <td><span class="pill {offline_cls}">Mock/Offline: {html.escape(offline)}</span></td>
                  <td><span class="pill {localnet_cls}">Localnet: {html.escape(localnet)}</span></td>
                  <td class="mono">{diag_code}</td>
                </tr>
              </tbody>
            </table>
          </div>
          <p class="muted">Source: {source}</p>
        </section>
    """


def _build_timeline_section(data: Mapping[str, Any]) -> str:
    timeline = data.get("timeline")
    if not isinstance(timeline, Mapping):
        return ""
    reveal = timeline.get("reveal_window")
    reveal_map = reveal if isinstance(reveal, Mapping) else {}
    tx_block = html.escape(str(timeline.get("tx_block", "—")))
    finalized_block = html.escape(str(reveal_map.get("finalized_block", "—")))
    finalized_state = "filled" if reveal_map.get("weights_finalized") else "empty"
    rows = [
        ("tx_block", tx_block),
        ("chain_weights_version", html.escape(str(timeline.get("chain_weights_version", "—")))),
        ("submitted_version_key", html.escape(str(timeline.get("submitted_version_key", "—")))),
        ("reveal_round", html.escape(str(reveal_map.get("reveal_round", "—")))),
        ("finalized_block", finalized_block),
        (
            "commit_reveal_enabled",
            html.escape(str(reveal_map.get("commit_reveal_enabled", "—")).lower()),
        ),
        ("weights_finalized", html.escape(str(bool(reveal_map.get("weights_finalized"))).lower())),
    ]
    rows_html = "".join(
        f'<tr><td>{html.escape(label)}</td><td class="mono">{value}</td></tr>' for label, value in rows
    )
    return f"""
        <section class="card" aria-labelledby="timeline-heading">
          <div class="section-head">
            <h2 id="timeline-heading">Silent-drop timeline</h2>
            <span class="mono muted">tx_block={tx_block} → reveal_block={finalized_block} → finalized: {finalized_state}</span>
          </div>
          <div class="table-wrap">
            <table><tbody>{rows_html}</tbody></table>
          </div>
        </section>
    """


def _build_drift_section(data: Mapping[str, Any]) -> str:
    drift = data.get("drift")
    if not isinstance(drift, list) or not drift:
        return ""
    rows_html: list[str] = []
    has_misassigned = False
    for row in drift:
        if not isinstance(row, Mapping):
            continue
        misassigned = row.get("misassigned_weight", 0.0)
        misassigned_num = float(misassigned) if _is_num(misassigned) else 0.0
        if misassigned_num > 1e-6:
            has_misassigned = True
        pill_cls = "pill-mismatch" if misassigned_num > 1e-6 else "pill-ok"
        rows_html.append(
            "<tr>"
            f'<td class="mono">{html.escape(str(row.get("uid", "—")))}</td>'
            f'<td class="mono">{html.escape(report_mod.redact_text(str(row.get("hotkey_at_score") or "—")))}</td>'
            f'<td class="mono">{html.escape(report_mod.redact_text(str(row.get("hotkey_at_finalized") or "—")))}</td>'
            f'<td class="num mono">{html.escape(_fmt_weight(row.get("expected_hotkey_weight")))}</td>'
            f'<td class="num mono">{html.escape(_fmt_weight(row.get("observed_weight")))}</td>'
            f'<td><span class="pill {pill_cls}">{html.escape(_fmt_weight(misassigned))}</span></td>'
            "</tr>"
        )
    hold_note = (
        '<p class="muted" style="margin-top:0.75rem"><strong>Recommended action: HOLD</strong> — '
        "Do not submit cached UIDs when hotkey drift is detected; hold submission and re-map scores "
        "through the current UID-to-hotkey view.</p>"
        if has_misassigned
        else ""
    )
    return f"""
        <section class="card" aria-labelledby="drift-heading">
          <div class="section-head">
            <h2 id="drift-heading">UID reuse / hotkey drift</h2>
            <span class="muted">Score-time UID → hotkey vs finalized UID → hotkey and misassigned weight</span>
          </div>
          <div class="table-wrap">
            <table>
              <thead>
                <tr>
                  <th class="num">UID</th>
                  <th>Hotkey at score</th>
                  <th>Hotkey at finalized</th>
                  <th class="num">Expected weight</th>
                  <th class="num">Observed weight</th>
                  <th>Misassigned</th>
                </tr>
              </thead>
              <tbody>{''.join(rows_html)}</tbody>
            </table>
          </div>
          {hold_note}
        </section>
    """


def render_html(
    raw_report: Mapping[str, Any],
    *,
    compare_diff: Mapping[str, Any] | None = None,
) -> str:
    """Render a self-contained single-file HTML verification report for human readers."""
    data = report_mod.serialize_report(raw_report)
    status = str(data.get("status", "unknown")).lower()
    if status not in {"pass", "fail", "error"}:
        status = "error"
    status_label = status.upper()
    exit_code = html.escape(str(data.get("exit_code", "—")))
    scenario = html.escape(str(data.get("scenario", "—")))
    run_id = html.escape(str(data.get("run_id", "—")))
    netuid = html.escape(str(data.get("netuid", "—")))
    validator_uid = html.escape(str(data.get("validator_uid", "—")))
    extrinsic_id = html.escape(str(data.get("extrinsic_id", "—")))
    tx_block = html.escape(str(data.get("tx_block", "—")))
    finalized_block = html.escape(str(data.get("finalized_block", "—")))
    reveal_round = html.escape(str(data.get("reveal_round", "—")))
    retry_count_raw = data.get("retry_count", 0)
    attempts_raw = data.get("attempts", 0)
    retry_word = "retry" if retry_count_raw == 1 else "retries"
    retry_count = html.escape(str(retry_count_raw))
    attempts = html.escape(str(attempts_raw))
    carrier_fee = html.escape(_fmt_fee(data.get("carrier_fee_rao")))
    duration = html.escape(_fmt_duration(data.get("duration_ms")))
    peak_ram = html.escape(_fmt_ram(data.get("peak_ram_bytes")))
    peak_ram_method = html.escape(str(data.get("peak_ram_method", "—")))
    budget_ms = data.get("latency_budget_ms")
    tolerance = data.get("weight_tolerance")
    tol_text = html.escape(f"{tolerance:.6e}" if _is_num(tolerance) else "—")

    rows = _weight_rows(data)
    headline, explanation, next_step = _human_summary(data, rows)
    hero_gfx = _build_hero_graphic(
        rows,
        str(data.get("tx_block", "—")),
        str(data.get("finalized_block", "—")),
        status,
    )
    weight_svg = _build_weight_svg(rows)
    latency_svg = _build_latency_svg(rows, budget_ms)
    markdown_summary = html.escape(render_markdown(raw_report, compare_diff=compare_diff))
    compare_section = _build_compare_section(compare_diff)
    manifest_section = _build_manifest_section(data)
    divergence_section = _build_divergence_card(data)
    timeline_section = _build_timeline_section(data)
    drift_section = _build_drift_section(data)

    context_parts: list[str] = []
    if data.get("adapter"):
        adapter_text = (
            f'Adapter <span class="mono">{html.escape(str(data.get("adapter")))}</span>'
        )
        if data.get("integration_type"):
            adapter_text += f' ({html.escape(str(data.get("integration_type")))})'
        context_parts.append(adapter_text)
    if data.get("payload_source"):
        context_parts.append(
            f'Payload <span class="mono">{html.escape(str(data.get("payload_source")))}</span>'
        )
    if "retryable" in data:
        context_parts.append(
            f'Retryable <span class="mono">{html.escape(str(bool(data.get("retryable"))).lower())}</span>'
        )
    context_line = (
        f'<p class="muted">{" · ".join(context_parts)}</p>' if context_parts else ""
    )

    # Build segmented check bar (like blueprint milestone bar in reference)
    total_checks = max(1, len(rows)) if rows else 1
    passed_checks = sum(1 for r in rows if r["state"] == "ok") if rows else (1 if status == "pass" else 0)
    pct = round((passed_checks / total_checks) * 100)
    seg_count = 8
    filled_segs = round((passed_checks / total_checks) * seg_count)
    seg_cls = "seg-pass" if status == "pass" else "seg-fail"
    segs_html = "".join(
        f'<span class="seg {seg_cls if i < filled_segs else ""}"></span>' for i in range(seg_count)
    )
    check_caption = (
        f"{passed_checks}/{len(rows)} miners matched finalized weights"
        if rows
        else f"Status: {status_label}"
    )

    table_rows_html = []
    for row in rows:
        delta_str = f"{row['delta']:+.4f}" if row["delta"] is not None else "—"
        delay_str = f"{row['injected_delay_ms']} ms" if row["injected_delay_ms"] is not None else "—"
        lat_str = f"{_fmt_num(row['latency_ms'], 1)} ms" if row["latency_ms"] is not None else "—"
        http_str = str(row["status_code"]) if row["status_code"] is not None else "—"
        pill_cls = f"pill-{row['state']}"
        state_text = "MATCH" if row["state"] == "ok" else row["state"].upper()
        table_rows_html.append(
            "<tr>"
            f'<td><span class="mono">{html.escape(row["name"])}</span></td>'
            f'<td class="num mono">{html.escape(row["uid"])}</td>'
            f'<td class="num mono">{html.escape(lat_str)}</td>'
            f'<td class="num mono">{html.escape(delay_str)}</td>'
            f'<td class="num mono">{html.escape(http_str)}</td>'
            f'<td class="num mono">{html.escape(_fmt_weight(row["expected"]))}</td>'
            f'<td class="num mono">{html.escape(_fmt_weight(row["observed"]))}</td>'
            f'<td class="num mono">{html.escape(delta_str)}</td>'
            f'<td><span class="pill {pill_cls}">{html.escape(state_text)}</span></td>'
            "</tr>"
        )

    next_step_block = (
        f'<p class="next-step"><strong>Suggested next step:</strong> {html.escape(next_step)}</p>'
        if next_step
        else ""
    )

    detail_errors = []
    for label, field in (
        ("Raw assertion error", "error"),
        ("Dispatch error", "dispatch_error"),
        ("Cleanup error", "cleanup_error"),
    ):
        val = data.get(field)
        if val:
            detail_errors.append(
                f'<p class="detail-line"><strong>{html.escape(label)}:</strong> '
                f'<span class="mono">{html.escape(str(val))}</span></p>'
            )
    errors_in_details = "\n".join(detail_errors)

    table_section = (
        f"""
        <section class="card" aria-labelledby="recon-heading">
          <div class="section-head">
            <h2 id="recon-heading">Per-miner breakdown</h2>
            <span class="muted">Acceptable u16 rounding tolerance: <span class="mono">{tol_text}</span></span>
          </div>
          <div class="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Miner</th>
                  <th class="num">UID</th>
                  <th class="num">Response time</th>
                  <th class="num">Injected delay</th>
                  <th class="num">HTTP</th>
                  <th class="num">Expected</th>
                  <th class="num">Observed</th>
                  <th class="num">Delta</th>
                  <th>Result</th>
                </tr>
              </thead>
              <tbody>
                {''.join(table_rows_html)}
              </tbody>
            </table>
          </div>
        </section>
        """
        if rows
        else ""
    )

    charts_section = (
        f"""
        <section class="grid-2" aria-label="Visual comparisons">
          <article class="card">
            <h2>Expected vs observed weights</h2>
            <p class="muted">On-chain weights verified after block {finalized_block} finalized.</p>
            {weight_svg}
          </article>
          <article class="card">
            <h2>Response time vs budget</h2>
            <p class="muted">Each miner's HTTP latency compared against the {html.escape(_fmt_num(budget_ms, 0))} ms deadline.</p>
            {latency_svg}
          </article>
        </section>
        """
        if rows
        else ""
    )

    raw_json = html.escape(json.dumps(data, indent=2))

    return f"""<!DOCTYPE html>
<html lang="en" data-theme="dark">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>SubnetRehearsal · {status_label} · {scenario} ({run_id})</title>
  <style>{report_style_css()}</style>
</head>
<body>
  <main class="wrap">
    <header class="hero">
      <span class="tick tick-tl"></span><span class="tick tick-tr"></span>
      <span class="tick tick-bl"></span><span class="tick tick-br"></span>
      <div>
        <p class="eyebrow">01 · {scenario} · Run {run_id} · SN{netuid} · UID {validator_uid}</p>
        <h1>{html.escape(headline)}</h1>
        <div class="capped-rule"></div>
        <p class="hero-desc">{html.escape(explanation)}</p>
        {context_line}
        {next_step_block}
        <div class="seg-wrap">
          <div class="seg-bar" aria-hidden="true">{segs_html}</div>
          <span class="seg-pct seg-pct-{status}">{pct}%</span>
        </div>
        <p class="seg-cap">{html.escape(check_caption)} · {status_label} · exit {exit_code} · reveal round {reveal_round}</p>
        <div class="hero-actions">
          <button class="btn-primary" id="copy-md" type="button">Copy PR summary &rsaquo;</button>
          <button class="btn-dashed" id="theme-toggle" type="button" aria-label="Toggle theme">Theme: Dark</button>
        </div>
      </div>
      <div class="hero-gfx">
        {hero_gfx}
      </div>
    </header>

    <section class="kpi-grid" aria-label="Key run metrics">
      <div class="kpi">
        <div class="kpi-label">Finalized on chain</div>
        <div class="kpi-value">Block {finalized_block}</div>
        <div class="kpi-sub">Submitted at block <span class="mono">{tx_block}</span> (<span class="mono">{extrinsic_id}</span>)</div>
      </div>
      <div class="kpi">
        <div class="kpi-label">Total run time</div>
        <div class="kpi-value">{duration}</div>
        <div class="kpi-sub">Includes localnet boot, tx &amp; cleanup</div>
      </div>
      <div class="kpi">
        <div class="kpi-label">Peak container RAM</div>
        <div class="kpi-value">{peak_ram}</div>
        <div class="kpi-sub">Measured via <span class="mono">{peak_ram_method}</span></div>
      </div>
      <div class="kpi">
        <div class="kpi-label">MEV Shield retries</div>
        <div class="kpi-value">{retry_count} {retry_word}</div>
        <div class="kpi-sub">Across {attempts} tx attempts · {carrier_fee}</div>
      </div>
    </section>

    {divergence_section}
    {timeline_section}
    {drift_section}
    {charts_section}
    {table_section}
    {compare_section}
    {manifest_section}

    <section class="card" aria-labelledby="repro-heading">
      <h2 id="repro-heading">How to reproduce locally</h2>
      <ol class="repro-list">
        <li>Check prerequisites: <code class="mono">sr doctor --json</code></li>
        <li>Re-run this scenario: <code class="mono">sr run {scenario} --json</code></li>
        <li>Render this HTML report: <code class="mono">sr report --input report.json --html report.html</code></li>
      </ol>
    </section>

    <section class="card">
      <details>
        <summary>Technical details &amp; raw sanitized report.json</summary>
        {errors_in_details}
        <pre>{raw_json}</pre>
      </details>
    </section>

    <template id="md-summary">{markdown_summary}</template>

    <footer>Generated offline by SubnetRehearsal from sanitized report.json — no external network requests.</footer>
  </main>
  <script>
    (function () {{
      const root = document.documentElement;
      const btn = document.getElementById("theme-toggle");
      const copyBtn = document.getElementById("copy-md");
      const modes = ["dark", "light", "system"];
      let idx = 0;
      function apply(mode) {{
        root.setAttribute("data-theme", mode);
        btn.textContent = "Theme: " + mode.charAt(0).toUpperCase() + mode.slice(1);
      }}
      apply("dark");
      btn.addEventListener("click", function () {{
        idx = (idx + 1) % modes.length;
        apply(modes[idx]);
      }});
      copyBtn.addEventListener("click", async function () {{
        const md = document.getElementById("md-summary").content.textContent || "";
        try {{
          await navigator.clipboard.writeText(md);
          copyBtn.textContent = "Copied!";
          setTimeout(function () {{ copyBtn.textContent = "Copy PR summary \u203a"; }}, 1800);
        }} catch (_err) {{
          copyBtn.textContent = "Select raw JSON";
        }}
      }});
    }})();
  </script>
</body>
</html>
"""


def render_report_files(
    input_path: Path,
    *,
    html_path: Path | None = None,
    markdown_path: Path | None = None,
    baseline_path: Path | None = None,
    compare_path: Path | None = None,
) -> dict[str, Any]:
    """Read a JSON report file and write requested HTML/Markdown outputs."""
    if baseline_path is not None and compare_path is not None:
        raise ValueError("Specify at most one of --baseline or --compare")
    raw = json.loads(input_path.read_text(encoding="utf-8"))
    if not isinstance(raw, Mapping):
        raise TypeError("Report input must be a JSON object")
    compare_diff: Mapping[str, Any] | None = None
    if baseline_path is not None:
        compare_diff = compare_mod.compare_report_files(baseline_path, input_path)
    elif compare_path is not None:
        loaded_diff = json.loads(compare_path.read_text(encoding="utf-8"))
        if not isinstance(loaded_diff, Mapping):
            raise TypeError("Compare diff input must be a JSON object")
        compare_diff = loaded_diff
    outputs: dict[str, str] = {}
    if html_path is not None:
        html_path.parent.mkdir(parents=True, exist_ok=True)
        html_path.write_text(render_html(raw, compare_diff=compare_diff), encoding="utf-8")
        outputs["html"] = str(html_path)
    if markdown_path is not None:
        markdown_path.parent.mkdir(parents=True, exist_ok=True)
        markdown_path.write_text(
            render_markdown(raw, compare_diff=compare_diff), encoding="utf-8"
        )
        outputs["markdown"] = str(markdown_path)
    return {
        "status": "pass",
        "exit_code": 0,
        "input": str(input_path),
        "outputs": outputs,
    }
