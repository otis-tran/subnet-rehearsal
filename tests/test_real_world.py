"""Tests for the real-world regression suite: stale version_key, UID reuse, submit hook, init, doctor."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import bittensor as bt
import pytest
from bittensor.result import ChainError, ErrorCode, ExtrinsicResult

from subnet_rehearsal import (
    chain,
    cli,
    diagnostics,
    render,
    scenarios,
    schemas,
    validator,
)
from subnet_rehearsal.adapter import HttpLatencyAdapter, Observation


class _SnapshotClient:
    def __init__(self, weights_by_block, finalized):
        self.weights_by_block = weights_by_block
        self.finalized = finalized
        self.at_calls: list[int] = []

    async def finalized_block(self):
        return self.finalized

    async def at(self, block):
        self.at_calls.append(block)
        snapshot = SimpleNamespace(block=block)

        async def weights(_netuid):
            return self.weights_by_block.get(block, {})

        snapshot.weights = SimpleNamespace(weights=weights)
        return snapshot


def test_submit_weights_passes_version_key_and_raw_u16():
    seen: list[object] = []

    class CaptureClient:
        async def execute(self, intent, wallet, **kwargs):
            seen.append(intent)
            return ExtrinsicResult(success=True, extrinsic_id="120-2")

    wallet = chain.create_ephemeral_dev_signers().validator
    submission, _, _ = asyncio.run(
        chain.submit_weights(
            CaptureClient(),
            netuid=2,
            validator_uid=0,
            wallet=wallet,
            uids=[1, 2],
            weights=[60000, 5535],
            version_key=5,
            raw_u16=True,
            retry_delay_s=0,
        )
    )
    assert submission.tx_block == 120
    intent = seen[0]
    assert isinstance(intent, bt.SetWeights)
    assert intent.version_key == 5
    assert intent.raw_u16 is True


def test_submit_weights_default_keeps_version_key_zero():
    seen: list[object] = []

    class CaptureClient:
        async def execute(self, intent, wallet, **kwargs):
            seen.append(intent)
            return ExtrinsicResult(success=True, extrinsic_id="120-2")

    wallet = chain.create_ephemeral_dev_signers().validator
    asyncio.run(
        chain.submit_weights(
            CaptureClient(),
            netuid=2,
            validator_uid=0,
            wallet=wallet,
            uids=[1, 2],
            weights=[0.9, 0.1],
            retry_delay_s=0,
        )
    )
    assert seen[0].version_key == 0
    assert seen[0].raw_u16 is False


def test_burned_register_direct_unshielded_period_128_and_retry(monkeypatch):
    calls: list[tuple[object, int, bool, bool]] = []

    class FakeSubstrate:
        def __init__(self):
            self.submit_count = 0

        async def submit(self, call, keypair, **kwargs):
            calls.append(
                (
                    call,
                    kwargs.get("period"),
                    kwargs.get("wait_for_inclusion"),
                    kwargs.get("wait_for_finalization"),
                )
            )
            self.submit_count += 1
            if self.submit_count == 1:
                return ExtrinsicResult(
                    success=False,
                    error=ChainError("stale", "Stale", ErrorCode.EXPIRED),
                )
            return ExtrinsicResult(success=True, extrinsic_id="20-1")

    class FakeIntent:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

        async def build(self, substrate, wallet):
            return "built-register-call"

    class FakeClient:
        def __init__(self):
            self._substrate = FakeSubstrate()
            self.neurons = self
            self.uid_calls = 0
            self.execute_calls = 0

        async def uid(self, hotkey_ss58, netuid):
            self.uid_calls += 1
            return None if self.uid_calls == 1 else 2

        async def execute(self, *args, **kwargs):
            self.execute_calls += 1
            raise AssertionError("shielded execute path must not be used with _substrate")

    monkeypatch.setattr(chain.bt, "BurnedRegister", FakeIntent)
    client = FakeClient()
    wallet = chain.create_ephemeral_dev_signers().miner_b
    uid, result, telemetry = asyncio.run(
        chain.burned_register(client, 2, wallet, retry_delay_s=0)
    )
    assert uid == 2
    assert result.success is True
    assert client.execute_calls == 0
    assert len(calls) == 2
    assert all(call == "built-register-call" for call, *_ in calls)
    assert all(period == chain.BURNED_REGISTER_SETUP_PERIOD for _, period, _, _ in calls)
    assert all(inc and fin for _, _, inc, fin in calls)
    assert telemetry.attempts == 2
    assert telemetry.retry_count == 1


def test_burned_register_direct_error_surfaces_dispatch(monkeypatch):
    class FakeSubstrate:
        async def submit(self, call, keypair, **kwargs):
            return ExtrinsicResult(
                success=False,
                error=ChainError("Nonce stale", "Stale", ErrorCode.EXPIRED),
            )

    class FakeIntent:
        def __init__(self, **kwargs):
            pass

        async def build(self, substrate, wallet):
            return "call"

    class FakeClient:
        def __init__(self):
            self._substrate = FakeSubstrate()
            self.neurons = self

        async def uid(self, hotkey_ss58, netuid):
            return None

    monkeypatch.setattr(chain.bt, "BurnedRegister", FakeIntent)
    wallet = chain.create_ephemeral_dev_signers().miner_b
    with pytest.raises(chain.ChainOperationError) as exc_info:
        asyncio.run(
            chain.burned_register(
                FakeClient(), 2, wallet, max_retries=1, retry_delay_s=0
            )
        )
    assert exc_info.value.dispatch_error is not None
    assert exc_info.value.dispatch_error["name"] == "Stale"
    assert exc_info.value.telemetry is not None
    assert exc_info.value.telemetry.attempts == 2


def test_set_hyperparameter_retries_window_and_rate_limit():
    errors = [
        ChainError(
            "window",
            "AdminActionProhibitedDuringWeightsWindow",
            ErrorCode.UNKNOWN,
        ),
        ChainError("rate", "TxRateLimitExceeded", ErrorCode.UNKNOWN),
    ]

    class FlakyClient:
        def __init__(self):
            self.calls = 0

        async def execute(self, intent, wallet, **kwargs):
            self.calls += 1
            if self.calls <= len(errors):
                return ExtrinsicResult(success=False, error=errors[self.calls - 1])
            return ExtrinsicResult(success=True, extrinsic_id="30-1")

    wallet = chain.create_ephemeral_dev_signers().validator
    result, telemetry = asyncio.run(
        chain.set_hyperparameter(
            FlakyClient(),
            2,
            "weights_version",
            5,
            wallet,
            timeout_s=5,
            retry_delay_s=0,
        )
    )
    assert result.success is True
    assert telemetry.attempts == 3
    assert telemetry.dispatch_error is None


def test_sudo_root_call_retries_rate_limit_and_disables_shield():
    calls: list[tuple[object, dict]] = []

    class FakeClient:
        def __init__(self):
            self.attempt = 0

        async def compose(self, raw_call):
            return raw_call

        async def submit_call(self, call, wallet, **kwargs):
            calls.append((call, kwargs))
            self.attempt += 1
            if self.attempt == 1:
                return ExtrinsicResult(
                    success=False,
                    error=ChainError("rate", "TxRateLimitExceeded", ErrorCode.UNKNOWN),
                )
            return ExtrinsicResult(success=True, extrinsic_id="40-1")

    wallet = chain.create_ephemeral_dev_signers().miner_b
    raw = bt.calls.AdminUtils.sudo_set_min_allowed_uids(2, 2)
    result, telemetry = asyncio.run(
        chain.sudo_root_call(FakeClient(), raw, wallet, timeout_s=5, retry_delay_s=0)
    )
    assert result.success is True
    assert telemetry.attempts == 2
    assert len(calls) == 2
    sudo_call, kwargs = calls[0]
    assert sudo_call.module == "Sudo" and sudo_call.function == "sudo"
    assert kwargs["shielded"] is False
    assert kwargs["period"] == chain.SUDO_SETUP_PERIOD


def test_poll_finalized_weights_skips_stale_previous_row():
    old_row = {0: {1: 1.0}}
    new_row = {0: {1: 0.9, 2: 0.1}}
    client = _SnapshotClient({100: old_row, 101: old_row, 102: new_row}, finalized=102)
    block, observed = asyncio.run(
        chain.poll_finalized_weights(
            client,
            netuid=2,
            validator_uid=0,
            tx_block=100,
            previous_row={1: 1.0},
            poll_interval_s=0,
            empty_grace_s=5,
        )
    )
    assert block == 102
    assert observed == {1: 0.9, 2: 0.1}


def test_poll_finalized_weights_returns_empty_when_only_previous_row_persists():
    old_row = {0: {1: 1.0}}
    client = _SnapshotClient({100: old_row, 101: old_row}, finalized=101)
    block, observed = asyncio.run(
        chain.poll_finalized_weights(
            client,
            netuid=2,
            validator_uid=0,
            tx_block=100,
            previous_row={1: 1.0},
            poll_interval_s=0,
            empty_grace_s=0,
        )
    )
    assert block == 101
    assert observed == {}


def test_read_weights_version_variants():
    class QueryClient:
        async def query(self, item, params):
            assert item == ("SubtensorModule", "WeightsVersionKey")
            assert params == [2]
            return 5

    class NamespaceClient:
        hyperparameters = SimpleNamespace(weights_version=_async_return(7))

    assert asyncio.run(chain.read_weights_version(QueryClient(), 2)) == 5
    assert asyncio.run(chain.read_weights_version(NamespaceClient(), 2)) == 7


def _async_return(value):
    async def inner(*args, **kwargs):
        return value

    return inner


def test_diagnostics_new_codes_and_retryable():
    cases = [
        ("VERSION_KEY_STALE: stale", "VERSION_KEY_STALE", False),
        ("IncorrectWeightVersionKey rejected", "VERSION_KEY_STALE", False),
        ("SILENT_DROP_COMMIT_REVEAL: empty", "SILENT_DROP_COMMIT_REVEAL", False),
        ("UID_HOTKEY_DRIFT: stranger got weight", "UID_HOTKEY_DRIFT", False),
        ("INVALID_WEIGHTS_PAYLOAD: bad length", "INVALID_WEIGHTS_PAYLOAD", False),
        ("COMMIT_UNREVEALABLE_AFTER_SWAP", "COMMIT_UNREVEALABLE_AFTER_SWAP", False),
        ("ShieldInnerExpired", "MEV_SHIELD_EXPIRED", True),
    ]
    for message, code, retryable in cases:
        findings = diagnostics.diagnose_error(message, status="error")
        assert findings[0]["code"] == code, message
        assert findings[0]["retryable"] is retryable
        assert diagnostics.is_retryable(findings, status="error") is retryable

    version_findings = diagnostics.diagnose_error(
        "VERSION_KEY_STALE: extrinsic succeeded but finalized weights are empty; "
        "submitted_version_key=0 < chain_weights_version=5",
        status="error",
    )
    assert [f["code"] for f in version_findings] == ["VERSION_KEY_STALE"]

    mismatch = diagnostics.diagnose_error("Weight mismatch for UID 1", status="fail")
    assert diagnostics.is_retryable(mismatch, status="fail") is False
    assert (
        diagnostics.is_retryable(
            diagnostics.diagnose_error("ShieldInnerExpired", status="error"),
            status="error",
            cleanup_error="compose down failed",
        )
        is False
    )


def test_resolve_weights_payload_default_and_hook():
    adapter = HttpLatencyAdapter()
    default = validator.resolve_weights_payload(
        adapter,
        {2: 0.1, 1: 0.9},
        {"valid_uids": [0, 1, 2]},
        default_version_key=5,
    )
    assert default.source == "sr_default"
    assert default.uids == (1, 2)
    assert default.weights == (0.9, 0.1)
    assert default.version_key == 5

    class HookAdapter:
        name = "hook"
        integration_type = "production_import"

        async def query(self, endpoint):
            return Observation(endpoint=endpoint, ok=True, latency_ms=1.0)

        def score(self, observations):
            return {observations[0].uid: 1.0}

        def build_weights_payload(self, scores, metagraph_view):
            uid = next(iter(scores))
            new_uid = metagraph_view["hotkey_to_uid"][metagraph_view["score_uid_to_hotkey"][uid]]
            return [new_uid], [0.75], 9

    hook_payload = validator.resolve_weights_payload(
        HookAdapter(),
        {1: 0.75},
        {
            "valid_uids": [2, 3],
            "score_uid_to_hotkey": {1: "hotkey-a"},
            "hotkey_to_uid": {"hotkey-a": 3},
        },
    )
    assert hook_payload.source == "adapter"
    assert hook_payload.uids == (3,)
    assert hook_payload.weights == (0.75,)
    assert hook_payload.version_key == 9


@pytest.mark.parametrize(
    "payload",
    [
        ([1, 2], [0.5], 0),  # length mismatch
        ([1], [0.5], 0),  # wrong count vs scored UIDs
        ([1, 9], [0.5, 0.5], 0),  # UID not in valid_uids
        ([1, 2], [float("nan"), 0.5], 0),  # non-finite
        ([1, 1], [0.5, 0.5], 0),  # duplicate UID
        ([1, 2], [0.5, 0.5], -1),  # negative version_key
        ([1, 2], [0.5, 0.5], 0, True),  # raw_u16 requires integer weights
    ],
)
def test_resolve_weights_payload_rejects_invalid_hook_payloads(payload):
    class BadAdapter:
        async def query(self, endpoint):
            return Observation(endpoint=endpoint, ok=True)

        def score(self, observations):
            return {obs.uid: 0.5 for obs in observations}

        def build_weights_payload(self, scores, metagraph_view):
            return payload

    with pytest.raises(validator.PayloadValidationError, match="INVALID_WEIGHTS_PAYLOAD"):
        validator.resolve_weights_payload(
            BadAdapter(),
            {1: 0.5, 2: 0.5},
            {"valid_uids": [0, 1, 2]},
        )


def test_resolve_weights_payload_accepts_mapping_and_raw_u16():
    class RawAdapter:
        async def query(self, endpoint):
            return Observation(endpoint=endpoint, ok=True)

        def score(self, observations):
            return {obs.uid: 1.0 for obs in observations}

        def build_weights_payload(self, scores, metagraph_view):
            return {
                "uids": [1],
                "weights": [65535],
                "version_key": 2,
                "raw_u16": True,
            }

    payload = validator.resolve_weights_payload(RawAdapter(), {1: 1.0}, {"valid_uids": [1]})
    assert payload.raw_u16 is True
    assert payload.weights == (65535.0,)
    assert payload.version_key == 2


def test_custom_submit_adapter_example_hook_and_audit():
    from subnet_rehearsal.adapter import load_adapter

    adapter = load_adapter("examples/custom_submit_adapter.py:CustomSubmitAdapter")
    assert adapter.integration_type == "custom"
    payload = validator.resolve_weights_payload(
        adapter,
        {1: 0.9, 2: 0.1},
        {
            "valid_uids": [1, 2, 3],
            "score_uid_to_hotkey": {1: "hk-a", 2: "hk-b"},
            "hotkey_to_uid": {"hk-a": 1, "hk-b": 3},
        },
    )
    assert payload.source == "adapter"
    assert payload.uids == (1, 3)
    assert payload.weights == (0.9, 0.1)

    from subnet_rehearsal import audit

    result = audit.run_audit(adapter)
    assert result["status"] == "pass"


def test_uid_reuse_drift_table_and_hotkey_verification():
    score_map = {1: "hk-miner-b", 2: "hk-miner-a"}
    final_map = {0: "hk-validator", 1: "hk-stranger", 2: "hk-miner-a", 3: "hk-miner-b"}
    expected = {"hk-miner-a": 0.9, "hk-miner-b": 0.1}
    observed = {1: 0.1, 2: 0.9}

    rows = scenarios.build_uid_reuse_drift(
        score_uid_to_hotkey=score_map,
        finalized_uid_to_hotkey=final_map,
        expected_by_hotkey=expected,
        observed_by_uid=observed,
    )
    by_uid = {row["uid"]: row for row in rows}
    assert by_uid[1]["hotkey_at_score"] == "hk-miner-b"
    assert by_uid[1]["hotkey_at_finalized"] == "hk-stranger"
    assert by_uid[1]["misassigned_weight"] == pytest.approx(0.1)
    assert by_uid[3]["expected_hotkey_weight"] == pytest.approx(0.1)
    assert by_uid[3]["observed_weight"] == 0.0

    with pytest.raises(scenarios.ScenarioAssertionError, match="UID_HOTKEY_DRIFT"):
        scenarios.verify_hotkey_weights(
            expected,
            {"hk-miner-a": 0.9, "hk-stranger": 0.1},
        )

    ok = scenarios.verify_hotkey_weights(expected, {"hk-miner-a": 0.9, "hk-miner-b": 0.1})
    assert ok["ok"] is True


def test_render_divergence_timeline_drift_and_payload_source():
    report = {
        "schema_version": "2.1",
        "run_id": "run123",
        "scenario": "uid-reuse",
        "status": "fail",
        "exit_code": 1,
        "adapter": "http-latency",
        "integration_type": "builtin",
        "payload_source": "sr_default",
        "retryable": False,
        "error": "UID_HOTKEY_DRIFT: stranger got weight",
        "divergence_summary": {
            "scenario": "uid-reuse",
            "offline_source": "mock scoring check",
            "offline_status": "pass",
            "localnet_status": "fail",
            "divergent": True,
            "diagnostic_code": "UID_HOTKEY_DRIFT",
        },
        "timeline": {
            "tx_block": 120,
            "chain_weights_version": 5,
            "submitted_version_key": 0,
            "reveal_window": {
                "reveal_round": 34958197,
                "finalized_block": 135,
                "commit_reveal_enabled": True,
                "weights_finalized": False,
            },
        },
        "drift": [
            {
                "uid": 1,
                "hotkey_at_score": "hk-miner-b",
                "hotkey_at_finalized": "hk-stranger",
                "expected_hotkey_weight": 0.0,
                "observed_weight": 0.1,
                "misassigned_weight": 0.1,
            }
        ],
    }
    html = render.render_html(report)
    assert "Mock-vs-Chain Divergence Card" in html
    assert "Mock/Offline: PASS" in html
    assert "Localnet: FAIL" in html
    assert "Silent-drop timeline" in html
    assert "tx_block=120" in html
    assert "UID reuse / hotkey drift" in html
    assert "hk-stranger" in html
    assert "sr_default" in html

    md = render.render_markdown(report)
    assert "Mock-vs-Chain Divergence Card" in md
    assert "Mock/Offline: PASS" in md and "Localnet: FAIL" in md
    assert "Silent-drop timeline" in md
    assert "tx_block=120" in md and "finalized: empty" in md
    assert "UID reuse / hotkey drift" in md
    assert "Payload source" in md
    assert "`retryable`" not in md
    assert "Retryable" in md


def test_init_scaffolds_and_refuses_overwrite(tmp_path, capsys):
    rc = cli.main(["init", "--dir", str(tmp_path), "--json"])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "pass"
    assert payload["exit_code"] == 0
    assert set(payload["created"]) == {
        "rehearsal_adapter.py",
        "rehearsal.toml",
        "tests/test_rehearsal.py",
    }
    adapter_text = (tmp_path / "rehearsal_adapter.py").read_text(encoding="utf-8")
    assert "class RehearsalAdapter" in adapter_text
    (tmp_path / "rehearsal.toml").write_text("custom = true\n", encoding="utf-8")

    rc_again = cli.main(["init", "--dir", str(tmp_path), "--json"])
    assert rc_again == 2
    error_payload = json.loads(capsys.readouterr().out)
    assert error_payload["status"] == "error"
    assert error_payload["exit_code"] == 2
    assert error_payload["retryable"] is False
    assert "Refusing to overwrite" in error_payload["error"]
    assert (tmp_path / "rehearsal.toml").read_text(encoding="utf-8") == "custom = true\n"


def test_run_schema_export_and_validation(tmp_path):
    schemas.export_schema_files(tmp_path)
    on_disk = json.loads((tmp_path / "sr-run.schema.json").read_text(encoding="utf-8"))
    assert on_disk == schemas.RUN_OUTPUT_SCHEMA

    report = {
        "schema_version": "2.1",
        "run_id": "abc",
        "scenario": "stale-version",
        "stage": "verify_outcome",
        "status": "fail",
        "exit_code": 1,
        "error": "VERSION_KEY_STALE",
        "retryable": False,
        "payload_source": "sr_default",
        "diagnostics": [
            {
                "code": "VERSION_KEY_STALE",
                "severity": "error",
                "title": "stale",
                "cause": "old",
                "fix": "update",
                "retryable": False,
            }
        ],
    }
    schemas.validate_run_output(report)
    with pytest.raises(schemas.SchemaValidationError):
        schemas.validate_run_output({**report, "unexpected": 1})
