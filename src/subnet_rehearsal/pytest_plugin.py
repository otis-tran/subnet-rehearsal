"""Built-in pytest plugin for SubnetRehearsal (registered via pytest11 entry point).

Gives Bittensor subnet repos in-process DX:
  - ``@pytest.mark.rehearsal`` marker
  - ``sr_audit`` fixture running fast Tier 1 offline adversarial checks
  - ``sr_compare`` fixture running baseline drift checks
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import Any

import pytest

from subnet_rehearsal import audit as audit_mod
from subnet_rehearsal import compare as compare_mod
from subnet_rehearsal.adapter import SubnetAdapter, load_adapter


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers",
        "rehearsal: SubnetRehearsal validator regression or adversarial check",
    )


@pytest.fixture
def sr_audit() -> Callable[..., dict[str, Any]]:
    """Run Tier 1 offline adversarial checks against an adapter alias, spec, or instance."""

    def _run(
        adapter: str | SubnetAdapter = "http-latency",
        *,
        checks: Sequence[str] | None = None,
        strict_sybil: bool = False,
    ) -> dict[str, Any]:
        resolved = load_adapter(adapter) if isinstance(adapter, str) else adapter
        return audit_mod.run_audit(resolved, checks=checks, strict_sybil=strict_sybil)

    return _run


@pytest.fixture
def sr_compare() -> Callable[..., dict[str, Any]]:
    """Compare baseline and current report mappings for weight, latency, and retry drift."""

    def _run(
        baseline: Mapping[str, Any],
        current: Mapping[str, Any],
        *,
        max_weight_drift: float = 0.05,
        max_latency_ratio: float | None = None,
        max_retry_delta: int | None = None,
    ) -> dict[str, Any]:
        return compare_mod.compare_reports(
            baseline,
            current,
            max_weight_drift=max_weight_drift,
            max_latency_ratio=max_latency_ratio,
            max_retry_delta=max_retry_delta,
        )

    return _run
