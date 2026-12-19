"""Minimal SubnetAdapter template ready to copy into any Bittensor subnet repository.

Test it offline in < 2 seconds with zero Docker dependency:
    sr audit --adapter examples/adapter_template.py:TemplateAdapter --json
"""

from __future__ import annotations

from collections.abc import Sequence

from subnet_rehearsal.adapter import (
    DEFAULT_HTTP_TIMEOUT_S,
    LATENCY_BUDGET_MS,
    HttpLatencyAdapter,
    Observation,
)


class TemplateAdapter:
    """Example adapter wrapping latency/health checks with custom scoring logic."""

    name = "template-example"

    def __init__(
        self,
        *,
        timeout_s: float = DEFAULT_HTTP_TIMEOUT_S,
        latency_budget_ms: float = LATENCY_BUDGET_MS,
    ) -> None:
        self.timeout_s = float(timeout_s)
        self._probe = HttpLatencyAdapter(
            timeout_s=self.timeout_s,
            latency_budget_ms=latency_budget_ms,
        )

    async def query(self, endpoint: str) -> Observation:
        # Replace this with your subnet's real miner query protocol (HTTP/gRPC/dendrite).
        return await self._probe.query(endpoint)

    def score(self, observations: Sequence[Observation]) -> dict[int, float]:
        # Replace this with your validator's real reward/scoring function.
        # Keep weights finite, non-negative, and normalized to sum to 1.0.
        return self._probe.score(observations)
