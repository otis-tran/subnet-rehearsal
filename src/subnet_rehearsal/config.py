"""Optional declarative ``rehearsal.toml`` configuration loader (stdlib ``tomllib``)."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class RehearsalConfig:
    """Typed view over the ``[rehearsal]`` table in ``rehearsal.toml``."""

    adapter: str | None = None
    latency_budget_ms: float | None = None
    scenarios: tuple[str, ...] = field(default_factory=tuple)
    audit_checks: tuple[str, ...] = field(default_factory=tuple)
    max_weight_drift: float | None = None
    strict_sybil: bool = False


def load_config(path: Path | None) -> RehearsalConfig:
    """Load and validate ``rehearsal.toml`` if ``path`` is provided."""
    if path is None:
        return RehearsalConfig()
    if not path.is_file():
        raise ValueError(f"Config file not found: {path}")

    raw = path.read_bytes()
    try:
        parsed = tomllib.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        raise ValueError(f"Invalid TOML in {path}: {exc}") from exc

    section: Any = parsed.get("rehearsal", {})
    if not isinstance(section, dict):
        raise ValueError(f"Expected [rehearsal] table in {path}")

    adapter = section.get("adapter")
    if adapter is not None and (not isinstance(adapter, str) or not adapter.strip()):
        raise ValueError("rehearsal.adapter must be a non-empty string")

    latency_budget_ms = section.get("latency_budget_ms")
    if latency_budget_ms is not None:
        if isinstance(latency_budget_ms, bool) or not isinstance(latency_budget_ms, (int, float)):
            raise ValueError("rehearsal.latency_budget_ms must be a positive number")
        if float(latency_budget_ms) <= 0:
            raise ValueError("rehearsal.latency_budget_ms must be a positive number")
        latency_budget_ms = float(latency_budget_ms)

    max_weight_drift = section.get("max_weight_drift")
    if max_weight_drift is not None:
        if isinstance(max_weight_drift, bool) or not isinstance(max_weight_drift, (int, float)):
            raise ValueError("rehearsal.max_weight_drift must be a non-negative number")
        if float(max_weight_drift) < 0:
            raise ValueError("rehearsal.max_weight_drift must be a non-negative number")
        max_weight_drift = float(max_weight_drift)

    def _str_tuple(key: str) -> tuple[str, ...]:
        val = section.get(key)
        if val is None:
            return ()
        if not isinstance(val, list) or not all(isinstance(x, str) and x.strip() for x in val):
            raise ValueError(f"rehearsal.{key} must be a list of non-empty strings")
        return tuple(x.strip() for x in val)

    strict_sybil = section.get("strict_sybil", False)
    if not isinstance(strict_sybil, bool):
        raise ValueError("rehearsal.strict_sybil must be a boolean")

    return RehearsalConfig(
        adapter=adapter.strip() if isinstance(adapter, str) else None,
        latency_budget_ms=latency_budget_ms,
        scenarios=_str_tuple("scenarios"),
        audit_checks=_str_tuple("audit_checks"),
        max_weight_drift=max_weight_drift,
        strict_sybil=strict_sybil,
    )
