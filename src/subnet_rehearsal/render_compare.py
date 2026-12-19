"""HTML and Markdown rendering for ``sr compare`` diffs."""

from __future__ import annotations

import html
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from . import report as report_mod
from .render_markdown import _fmt_weight, format_attribution_md


def format_attribution_html(
    diff: Mapping[str, Any], *, css_class: str | None = None
) -> str:
    """Render the escaped/redacted ``Likely drivers`` HTML paragraph."""
    attribution = diff.get("attribution")
    if not isinstance(attribution, list) or not attribution:
        return ""
    drivers_html = ", ".join(
        f"<code>{html.escape(report_mod.redact_text(str(d)))}</code>"
        for d in attribution
    )
    class_attr = f' class="{html.escape(css_class)}"' if css_class else ""
    return f"<p{class_attr}><strong>Likely drivers:</strong> {drivers_html}</p>"


def render_compare_markdown(diff: Mapping[str, Any]) -> str:
    """Render a ``sr compare`` result as a PR-comment-ready Markdown diff table."""
    badge = "PASS" if diff.get("status") == "pass" else "FAIL"
    lines = [
        f"### SubnetRehearsal Baseline Diff — **{badge}**",
        "",
        f"- **Scenario:** `{diff.get('baseline_scenario')}` → `{diff.get('current_scenario')}`",
        (
            f"- **Max weight drift:** `{_fmt_weight(diff.get('max_abs_drift'))}` "
            f"(limit `{_fmt_weight(diff.get('max_weight_drift_threshold'))}`)"
        ),
        "",
        "| UID | Baseline | Current | Delta | Status |",
        "| ---: | ---: | ---: | ---: | --- |",
    ]
    for row in diff.get("weights", []):
        uid = html.escape(str(row.get("uid", "")))
        delta = row.get("delta")
        delta_s = f"{delta:+.4f}" if isinstance(delta, (int, float)) else "—"
        st = "PASS" if row.get("status") == "pass" else "**FAIL**"
        lines.append(
            f"| {uid} | {_fmt_weight(row.get('baseline'))} | {_fmt_weight(row.get('current'))} "
            f"| {delta_s} | {st} |"
        )

    deltas: list[str] = []
    if diff.get("latency_delta_ms") is not None:
        deltas.append(f"Latency delta: `{diff['latency_delta_ms']:+.1f} ms`")
    if diff.get("retry_delta") is not None:
        deltas.append(f"MEV Shield retry delta: `{diff['retry_delta']:+d}`")
    if diff.get("finality_lag_delta_blocks") is not None:
        deltas.append(f"Finality lag delta: `{diff['finality_lag_delta_blocks']:+d} blocks`")
    if deltas:
        lines.append("")
        lines.append("- " + " · ".join(deltas))

    attribution_md = format_attribution_md(diff)
    if attribution_md:
        lines.append(attribution_md)
    for warn in diff.get("warnings", []):
        lines.append(f"- **Warning:** {report_mod.redact_text(str(warn))}")
    for reason in diff.get("reasons", []):
        lines.append(f"- **Failure:** {report_mod.redact_text(str(reason))}")
    return "\n".join(lines) + "\n"


def render_compare_html(diff: Mapping[str, Any]) -> str:
    """Render a ``sr compare`` result as a self-contained, offline-safe HTML diff report."""
    status = str(diff.get("status", "error"))
    badge_text = "PASS" if status == "pass" else "FAIL"
    badge_color = "#16a34a" if status == "pass" else "#dc2626"
    rows_html: list[str] = []
    for row in diff.get("weights", []):
        uid = html.escape(str(row.get("uid", "")))
        b_val = _fmt_weight(row.get("baseline"))
        c_val = _fmt_weight(row.get("current"))
        delta = row.get("delta")
        delta_s = f"{delta:+.4f}" if isinstance(delta, (int, float)) else "—"
        st = "PASS" if row.get("status") == "pass" else "FAIL"
        st_color = "#16a34a" if st == "PASS" else "#dc2626"
        rows_html.append(
            f"<tr><td>{uid}</td><td>{html.escape(b_val)}</td><td>{html.escape(c_val)}</td>"
            f"<td>{html.escape(delta_s)}</td>"
            f"<td style=\"color:{st_color};font-weight:600\">{st}</td></tr>"
        )

    reasons_html = "".join(
        f"<li>{html.escape(report_mod.redact_text(str(r)))}</li>"
        for r in diff.get("reasons", [])
    )
    warnings_html = "".join(
        f"<li>{html.escape(report_mod.redact_text(str(w)))}</li>"
        for w in diff.get("warnings", [])
    )
    attribution_html = format_attribution_html(diff)
    md_escaped = html.escape(render_compare_markdown(diff))
    base_scen = html.escape(str(diff.get("baseline_scenario") or "—"))
    curr_scen = html.escape(str(diff.get("current_scenario") or "—"))
    max_drift = html.escape(_fmt_weight(diff.get("max_abs_drift")))
    threshold = html.escape(_fmt_weight(diff.get("max_weight_drift_threshold")))

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>SubnetRehearsal Baseline Diff — {badge_text}</title>
  <style>
    :root {{ color-scheme: light dark; }}
    body {{ font-family: system-ui, -apple-system, sans-serif; max-width: 820px; margin: 2rem auto; padding: 0 1rem; line-height: 1.5; }}
    .header {{ display: flex; justify-content: space-between; align-items: center; gap: 1rem; }}
    .badge {{ background: {badge_color}; color: #fff; padding: 0.25rem 0.75rem; border-radius: 999px; font-weight: 700; font-size: 0.9rem; }}
    table {{ width: 100%; border-collapse: collapse; margin: 1.25rem 0; }}
    th, td {{ border-bottom: 1px solid rgba(128,128,128,0.25); padding: 0.55rem 0.75rem; text-align: right; }}
    th:first-child, td:first-child {{ text-align: left; }}
    button {{ cursor: pointer; padding: 0.4rem 0.8rem; border-radius: 6px; border: 1px solid rgba(128,128,128,0.35); background: transparent; }}
    pre {{ background: rgba(128,128,128,0.1); padding: 0.75rem; border-radius: 8px; overflow-x: auto; font-size: 0.85rem; }}
  </style>
</head>
<body>
  <div class="header">
    <h1>SubnetRehearsal Baseline Diff</h1>
    <span class="badge">{badge_text}</span>
  </div>
  <p>Scenario: <code>{base_scen}</code> → <code>{curr_scen}</code> · Max drift: <strong>{max_drift}</strong> (limit {threshold})</p>
  {attribution_html}
  <table>
    <thead><tr><th>UID</th><th>Baseline</th><th>Current</th><th>Delta</th><th>Status</th></tr></thead>
    <tbody>{''.join(rows_html)}</tbody>
  </table>
  {f'<h3>Failures</h3><ul>{reasons_html}</ul>' if reasons_html else ''}
  {f'<h3>Warnings</h3><ul>{warnings_html}</ul>' if warnings_html else ''}
  <h3>PR Markdown Summary</h3>
  <button id="copy-md" type="button">Copy PR summary</button>
  <pre id="md-text">{md_escaped}</pre>
  <script>
    document.getElementById("copy-md").addEventListener("click", async function () {{
      const txt = document.getElementById("md-text").textContent || "";
      try {{
        await navigator.clipboard.writeText(txt);
        this.textContent = "Copied!";
      }} catch (_e) {{
        this.textContent = "Copy manually above";
      }}
    }});
  </script>
</body>
</html>
"""


def render_compare_files(
    diff: Mapping[str, Any],
    *,
    html_path: Path | None = None,
    markdown_path: Path | None = None,
) -> dict[str, str]:
    """Write requested HTML/Markdown outputs for a comparison diff."""
    outputs: dict[str, str] = {}
    if html_path is not None:
        html_path.parent.mkdir(parents=True, exist_ok=True)
        html_path.write_text(render_compare_html(diff), encoding="utf-8")
        outputs["html"] = str(html_path)
    if markdown_path is not None:
        markdown_path.parent.mkdir(parents=True, exist_ok=True)
        markdown_path.write_text(render_compare_markdown(diff), encoding="utf-8")
        outputs["markdown"] = str(markdown_path)
    return outputs
