"""Embedded CSS for the self-contained offline HTML report."""

from __future__ import annotations


def report_style_css() -> str:
    """Return the raw CSS stylesheet interpolated into the HTML report template."""
    return """
    :root {
      --bg: #070709;
      --surface: #0d0d11;
      --surface-subtle: #14141a;
      --ink: #f4f4f6;
      --muted: #9a9aa6;
      --border: #252530;
      --tick: #6e6e80;
      --grid-line: rgba(255, 255, 255, 0.04);
      --accent: #f4f4f6;
      --accent-ink: #070709;
      --pass: #34d399;
      --pass-bg: rgba(52, 211, 153, 0.12);
      --fail: #fb7185;
      --fail-bg: rgba(251, 113, 133, 0.12);
      --error: #fbbf24;
      --error-bg: rgba(251, 191, 36, 0.12);
      --expected: #525263;
      --slow: #f59e0b;
      --track: #1b1b24;
      --font-sans: ui-sans-serif, system-ui, -apple-system, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif;
      --font-mono: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, "Liberation Mono", monospace;
    }
    :root[data-theme="light"] {
      --bg: #f5f5f7;
      --surface: #ffffff;
      --surface-subtle: #f3f3f6;
      --ink: #111116;
      --muted: #5d5d68;
      --border: #d8d8e0;
      --tick: #444450;
      --grid-line: rgba(17, 17, 22, 0.045);
      --accent: #111116;
      --accent-ink: #ffffff;
      --pass: #047857;
      --pass-bg: #e6f7f1;
      --fail: #be123c;
      --fail-bg: #fde8ee;
      --error: #b45309;
      --error-bg: #fef3c7;
      --expected: #9898a6;
      --slow: #d97706;
      --track: #ececf2;
    }
    @media (prefers-color-scheme: light) {
      :root[data-theme="system"] {
        --bg: #f5f5f7;
        --surface: #ffffff;
        --surface-subtle: #f3f3f6;
        --ink: #111116;
        --muted: #5d5d68;
        --border: #d8d8e0;
        --tick: #444450;
        --grid-line: rgba(17, 17, 22, 0.045);
        --accent: #111116;
        --accent-ink: #ffffff;
        --pass: #047857;
        --pass-bg: #e6f7f1;
        --fail: #be123c;
        --fail-bg: #fde8ee;
        --error: #b45309;
        --error-bg: #fef3c7;
        --expected: #9898a6;
        --slow: #d97706;
        --track: #ececf2;
      }
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      background-color: var(--bg);
      background-image:
        linear-gradient(to right, var(--grid-line) 1px, transparent 1px),
        linear-gradient(to bottom, var(--grid-line) 1px, transparent 1px);
      background-size: 40px 40px;
      color: var(--ink);
      font-family: var(--font-sans);
      line-height: 1.55;
      -webkit-font-smoothing: antialiased;
    }
    .wrap {
      max-width: 1080px;
      margin: 0 auto;
      padding: 32px 20px 60px;
    }
    .hero {
      position: relative;
      display: grid;
      grid-template-columns: 1.65fr 1fr;
      gap: 28px;
      align-items: center;
      padding: 28px 30px;
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: 2px;
      margin-bottom: 16px;
    }
    @media (max-width: 820px) {
      .hero { grid-template-columns: 1fr; padding: 22px; }
    }
    .tick { position: absolute; width: 10px; height: 10px; pointer-events: none; }
    .tick-tl { top: -1px; left: -1px; border-top: 1.5px solid var(--tick); border-left: 1.5px solid var(--tick); }
    .tick-tr { top: -1px; right: -1px; border-top: 1.5px solid var(--tick); border-right: 1.5px solid var(--tick); }
    .tick-bl { bottom: -1px; left: -1px; border-bottom: 1.5px solid var(--tick); border-left: 1.5px solid var(--tick); }
    .tick-br { bottom: -1px; right: -1px; border-bottom: 1.5px solid var(--tick); border-right: 1.5px solid var(--tick); }
    .eyebrow {
      font-size: 11px;
      font-family: var(--font-mono);
      text-transform: uppercase;
      letter-spacing: 0.1em;
      color: var(--muted);
      margin: 0 0 10px;
    }
    h1 {
      font-size: clamp(23px, 3vw, 31px);
      font-weight: 700;
      line-height: 1.15;
      margin: 0;
      letter-spacing: -0.025em;
    }
    .capped-rule {
      position: relative;
      height: 1px;
      background: var(--border);
      margin: 18px 0 16px;
    }
    .capped-rule::before,
    .capped-rule::after {
      content: "";
      position: absolute;
      top: -3px;
      width: 1px;
      height: 7px;
      background: var(--tick);
    }
    .capped-rule::before { left: 0; }
    .capped-rule::after { right: 0; }
    .hero-desc {
      margin: 0 0 12px;
      color: var(--muted);
      font-size: 14px;
    }
    .next-step {
      margin: 0 0 16px;
      padding: 9px 12px;
      background: var(--surface-subtle);
      border: 1px solid var(--border);
      border-radius: 2px;
      font-size: 12.5px;
      color: var(--ink);
    }
    .seg-wrap {
      display: flex;
      align-items: center;
      gap: 10px;
      margin-bottom: 6px;
    }
    .seg-bar {
      display: grid;
      grid-template-columns: repeat(8, 22px);
      gap: 4px;
    }
    .seg {
      height: 4px;
      background: var(--track);
      display: block;
    }
    .seg-pass { background: var(--pass); }
    .seg-fail { background: var(--fail); }
    .seg-pct {
      font-family: var(--font-mono);
      font-size: 12px;
      font-weight: 700;
    }
    .seg-pct-pass { color: var(--pass); }
    .seg-pct-fail { color: var(--fail); }
    .seg-pct-error { color: var(--error); }
    .seg-cap {
      margin: 0 0 18px;
      font-size: 12px;
      color: var(--muted);
      font-family: var(--font-mono);
    }
    .hero-actions {
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      gap: 10px;
    }
    .btn-primary {
      background: var(--accent);
      color: var(--accent-ink);
      border: 1px solid var(--accent);
      border-radius: 2px;
      padding: 9px 16px;
      font-family: var(--font-sans);
      font-size: 13px;
      font-weight: 600;
      cursor: pointer;
    }
    .btn-primary:hover { opacity: 0.88; }
    .btn-dashed {
      background: transparent;
      color: var(--ink);
      border: 1px dashed var(--tick);
      border-radius: 2px;
      padding: 9px 16px;
      font-family: var(--font-mono);
      font-size: 12px;
      cursor: pointer;
    }
    .btn-dashed:hover { border-color: var(--ink); }
    .hero-gfx { display: flex; justify-content: flex-end; }
    .hero-svg { width: 100%; max-width: 280px; height: auto; display: block; }
    .gfx-frame { fill: var(--surface-subtle); stroke: var(--border); stroke-width: 1; }
    .gfx-card { fill: var(--surface); stroke: var(--border); stroke-width: 1; }
    .gfx-axis { stroke: var(--border); stroke-width: 1; }
    .gfx-mono { fill: var(--ink); font-size: 11px; font-family: var(--font-mono); font-weight: 600; }
    .gfx-verdict-pass { fill: var(--pass); font-size: 13px; font-family: var(--font-mono); font-weight: 700; }
    .gfx-verdict-fail { fill: var(--fail); font-size: 13px; font-family: var(--font-mono); font-weight: 700; }
    .gfx-verdict-error { fill: var(--error); font-size: 13px; font-family: var(--font-mono); font-weight: 700; }
    .status-dot-pass { fill: var(--pass); }
    .status-dot-fail { fill: var(--fail); }
    .status-dot-error { fill: var(--error); }
    h2 {
      font-size: 13px;
      font-family: var(--font-mono);
      text-transform: uppercase;
      letter-spacing: 0.06em;
      font-weight: 600;
      margin: 0 0 4px;
      color: var(--ink);
    }
    .mono {
      font-family: var(--font-mono);
      font-variant-numeric: tabular-nums;
    }
    .kpi-grid {
      display: grid;
      grid-template-columns: repeat(4, minmax(0, 1fr));
      gap: 12px;
      margin-bottom: 16px;
    }
    @media (max-width: 820px) {
      .kpi-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
    }
    @media (max-width: 480px) {
      .kpi-grid { grid-template-columns: 1fr; }
    }
    .kpi {
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: 2px;
      padding: 15px 16px;
    }
    .kpi-label {
      font-size: 11px;
      font-family: var(--font-mono);
      text-transform: uppercase;
      letter-spacing: 0.06em;
      color: var(--muted);
      margin-bottom: 6px;
    }
    .kpi-value {
      font-size: 19px;
      font-weight: 600;
      font-family: var(--font-mono);
      font-variant-numeric: tabular-nums;
      letter-spacing: -0.02em;
    }
    .kpi-sub {
      font-size: 12px;
      color: var(--muted);
      margin-top: 4px;
    }
    .grid-2 {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(340px, 1fr));
      gap: 12px;
      margin-bottom: 16px;
    }
    .card {
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: 2px;
      padding: 18px 20px;
      margin-bottom: 16px;
    }
    .grid-2 .card { margin-bottom: 0; }
    .muted {
      color: var(--muted);
      font-size: 12.5px;
      margin: 0 0 14px;
    }
    .section-head {
      display: flex;
      flex-wrap: wrap;
      justify-content: space-between;
      align-items: baseline;
      gap: 8px;
      margin-bottom: 12px;
    }
    .table-wrap { overflow-x: auto; }
    table {
      width: 100%;
      border-collapse: collapse;
      font-size: 13px;
    }
    th, td {
      padding: 10px;
      border-bottom: 1px solid var(--border);
      text-align: left;
      white-space: nowrap;
    }
    th {
      font-size: 10px;
      font-family: var(--font-mono);
      text-transform: uppercase;
      letter-spacing: 0.06em;
      font-weight: 600;
      color: var(--muted);
    }
    tr:last-child td { border-bottom: none; }
    .num { text-align: right; }
    .pill {
      display: inline-block;
      padding: 2px 8px;
      border-radius: 2px;
      font-family: var(--font-mono);
      font-size: 10px;
      font-weight: 700;
      letter-spacing: 0.06em;
      border: 1px solid currentColor;
    }
    .pill-ok { background: var(--pass-bg); color: var(--pass); }
    .pill-mismatch { background: var(--fail-bg); color: var(--fail); }
    .pill-missing, .pill-unknown { background: var(--error-bg); color: var(--error); }
    .chart-svg { width: 100%; height: auto; display: block; }
    .svg-label { fill: var(--ink); font-size: 12px; font-family: var(--font-mono); }
    .svg-val { fill: var(--muted); font-size: 11px; font-family: var(--font-mono); }
    .svg-legend { fill: var(--muted); font-size: 9.5px; font-family: var(--font-mono); letter-spacing: 0.04em; }
    .svg-budget { fill: var(--slow); font-size: 10px; font-family: var(--font-mono); font-weight: 700; }
    .bar-track { fill: var(--track); }
    .bar-expected { fill: var(--expected); }
    .bar-ok { fill: var(--pass); }
    .bar-mismatch { fill: var(--fail); }
    .bar-slow { fill: var(--slow); }
    .budget-line { stroke: var(--slow); stroke-width: 1.5; stroke-dasharray: 4 3; }
    .repro-list {
      margin: 8px 0 0;
      padding-left: 18px;
      font-size: 13px;
      color: var(--muted);
    }
    .repro-list li { margin-bottom: 4px; }
    .detail-line {
      margin: 10px 0 0;
      font-size: 12px;
      color: var(--muted);
      word-break: break-word;
    }
    details summary {
      cursor: pointer;
      font-size: 12px;
      font-family: var(--font-mono);
      text-transform: uppercase;
      letter-spacing: 0.06em;
      font-weight: 600;
      color: var(--ink);
    }
    pre {
      margin: 12px 0 0;
      padding: 14px;
      background: var(--surface-subtle);
      border: 1px solid var(--border);
      border-radius: 2px;
      overflow-x: auto;
      font-size: 12px;
      font-family: var(--font-mono);
    }
    footer {
      text-align: center;
      color: var(--muted);
      font-family: var(--font-mono);
      font-size: 11px;
      margin-top: 24px;
    }
"""

