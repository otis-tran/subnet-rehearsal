"""Baseline vs current report comparison and regression gate (``sr compare``)."""

from __future__ import annotations

import json
import math
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from subnet_rehearsal import report as report_mod


def _load_report(path: Path) -> dict[str, Any]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, Mapping):
        raise ValueError(f"Report {path} must contain a JSON object")
    return report_mod.serialize_report(raw)


def _num_or_none(val: Any) -> float | None:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return None
    fval = float(val)
    return fval if math.isfinite(fval) else None


def _finality_lag(data: Mapping[str, Any]) -> int | None:
    tx = _num_or_none(data.get("tx_block"))
    fin = _num_or_none(data.get("finalized_block"))
    if tx is None or fin is None:
        return None
    return int(fin - tx)


def _diagnostic_codes(data: Mapping[str, Any]) -> list[str]:
    diags = data.get("diagnostics")
    if not isinstance(diags, list):
        return []
    codes: list[str] = []
    for item in diags:
        if isinstance(item, Mapping):
            if str(item.get("severity", "")).lower() == "info":
                continue
            code = item.get("code")
            if isinstance(code, str) and code and code not in codes:
                codes.append(code)
    return codes


def _build_attribution(
    *,
    base: Mapping[str, Any],
    curr: Mapping[str, Any],
    weight_diffs: list[dict[str, Any]],
    max_weight_drift: float,
    latency_ratio: float | None,
    max_latency_ratio: float | None,
    retry_delta: int | None,
    max_retry_delta: int | None,
    finality_lag_delta: int | None,
) -> list[str]:
    """Summarize likely drivers behind a baseline-vs-current regression."""
    drivers: list[str] = []

    base_codes = set(_diagnostic_codes(base))
    for code in _diagnostic_codes(curr):
        if code not in base_codes:
            drivers.append(f"diagnostic:{code}")

    drifted = [row for row in weight_diffs if row.get("status") == "fail"]
    if drifted:
        top = max(drifted, key=lambda r: float(r.get("abs_delta", 0.0)))
        drivers.append(
            f"weight_drift (UID {top['uid']} {top['delta']:+.4f}, limit {max_weight_drift:.4f})"
        )

    if (
        latency_ratio is not None
        and max_latency_ratio is not None
        and latency_ratio > max_latency_ratio
    ):
        drivers.append(f"latency_ratio ({latency_ratio:.2f}x > {max_latency_ratio:.2f}x)")

    if retry_delta is not None and max_retry_delta is not None and retry_delta > max_retry_delta:
        drivers.append(f"mev_retries ({retry_delta:+d} > +{max_retry_delta})")
    elif retry_delta is not None and retry_delta > 0 and curr.get("status") == "fail":
        drivers.append(f"mev_retries ({retry_delta:+d})")

    if finality_lag_delta is not None and finality_lag_delta > 0 and curr.get("status") == "fail":
        drivers.append(f"finality_lag ({finality_lag_delta:+d} blocks)")

    return drivers


def compare_reports(
    baseline: Mapping[str, Any],
    current: Mapping[str, Any],
    *,
    max_weight_drift: float = 0.05,
    max_latency_ratio: float | None = None,
    max_retry_delta: int | None = None,
) -> dict[str, Any]:
    """Compare two sanitized SubnetRehearsal reports for weight, latency, and chain drift."""
    if max_weight_drift < 0:
        raise ValueError("max_weight_drift must be non-negative")
    if max_latency_ratio is not None and max_latency_ratio <= 0:
        raise ValueError("max_latency_ratio must be positive")
    if max_retry_delta is not None and max_retry_delta < 0:
        raise ValueError("max_retry_delta must be non-negative")

    base = report_mod.serialize_report(baseline)
    curr = report_mod.serialize_report(current)

    base_weights = base.get("observed_weights")
    curr_weights = curr.get("observed_weights")
    if not isinstance(base_weights, Mapping) or not isinstance(curr_weights, Mapping):
        raise ValueError("Both baseline and current reports must include observed_weights")
    if not base_weights and not curr_weights:
        raise ValueError("Both baseline and current observed_weights are empty")

    uids = sorted(
        {str(k) for k in base_weights} | {str(k) for k in curr_weights},
        key=lambda x: (0, int(x)) if x.isdigit() else (1, x),
    )

    weight_diffs: list[dict[str, Any]] = []
    reasons: list[str] = []
    max_abs_drift = 0.0

    for uid in uids:
        b_val = _num_or_none(base_weights.get(uid, 0.0))
        c_val = _num_or_none(curr_weights.get(uid, 0.0))
        if b_val is None or c_val is None:
            raise ValueError(f"Non-numeric weight for UID {uid}")
        delta = c_val - b_val
        abs_delta = abs(delta)
        max_abs_drift = max(max_abs_drift, abs_delta)
        uid_status = "fail" if abs_delta > max_weight_drift else "pass"
        if uid_status == "fail":
            reasons.append(
                f"UID {uid} drifted by {delta:+.4f} (>{max_weight_drift:.4f})"
            )
        weight_diffs.append(
            {
                "uid": uid,
                "baseline": round(b_val, 6),
                "current": round(c_val, 6),
                "delta": round(delta, 6),
                "abs_delta": round(abs_delta, 6),
                "status": uid_status,
            }
        )

    warnings: list[str] = []
    if base.get("scenario") != curr.get("scenario"):
        warnings.append(
            f"Scenario changed: {base.get('scenario')!r} -> {curr.get('scenario')!r}"
        )

    base_lat = _num_or_none(base.get("latency_ms"))
    curr_lat = _num_or_none(curr.get("latency_ms"))
    latency_delta_ms: float | None = None
    latency_ratio: float | None = None
    if base_lat is not None and curr_lat is not None:
        latency_delta_ms = round(curr_lat - base_lat, 3)
        if base_lat > 0:
            latency_ratio = round(curr_lat / base_lat, 4)
            if max_latency_ratio is not None and latency_ratio > max_latency_ratio:
                reasons.append(
                    f"Latency ratio {latency_ratio:.2f}x exceeded limit {max_latency_ratio:.2f}x"
                )

    base_retries = _num_or_none(base.get("retry_count"))
    curr_retries = _num_or_none(curr.get("retry_count"))
    retry_delta: int | None = None
    if base_retries is not None and curr_retries is not None:
        retry_delta = int(curr_retries - base_retries)
        if max_retry_delta is not None and retry_delta > max_retry_delta:
            reasons.append(
                f"Retry count delta +{retry_delta} exceeded limit +{max_retry_delta}"
            )

    base_fee = _num_or_none(base.get("carrier_fee_rao"))
    curr_fee = _num_or_none(curr.get("carrier_fee_rao"))
    fee_delta_rao = (
        int(curr_fee - base_fee) if base_fee is not None and curr_fee is not None else None
    )

    base_lag = _finality_lag(base)
    curr_lag = _finality_lag(curr)
    finality_lag_delta = (
        int(curr_lag - base_lag) if base_lag is not None and curr_lag is not None else None
    )

    if curr.get("status") == "fail":
        reasons.append("Current report status is 'fail'")

    failed = bool(reasons)
    attribution = (
        _build_attribution(
            base=base,
            curr=curr,
            weight_diffs=weight_diffs,
            max_weight_drift=max_weight_drift,
            latency_ratio=latency_ratio,
            max_latency_ratio=max_latency_ratio,
            retry_delta=retry_delta,
            max_retry_delta=max_retry_delta,
            finality_lag_delta=finality_lag_delta,
        )
        if failed
        else []
    )
    return {
        "status": "fail" if failed else "pass",
        "exit_code": 1 if failed else 0,
        "baseline_scenario": base.get("scenario"),
        "current_scenario": curr.get("scenario"),
        "max_weight_drift_threshold": max_weight_drift,
        "max_abs_drift": round(max_abs_drift, 6),
        "weights": weight_diffs,
        "latency_delta_ms": latency_delta_ms,
        "latency_ratio": latency_ratio,
        "retry_delta": retry_delta,
        "carrier_fee_delta_rao": fee_delta_rao,
        "finality_lag_delta_blocks": finality_lag_delta,
        "warnings": warnings,
        "reasons": reasons,
        "attribution": attribution,
    }


def compare_report_files(
    baseline_path: Path,
    current_path: Path,
    *,
    max_weight_drift: float = 0.05,
    max_latency_ratio: float | None = None,
    max_retry_delta: int | None = None,
) -> dict[str, Any]:
    """Load two JSON report files and run ``compare_reports``."""
    base = _load_report(baseline_path)
    curr = _load_report(current_path)
    return compare_reports(
        base,
        curr,
        max_weight_drift=max_weight_drift,
        max_latency_ratio=max_latency_ratio,
        max_retry_delta=max_retry_delta,
    )
