import asyncio
from types import SimpleNamespace

import bittensor as bt
import pytest
from bittensor.reads.subnets import SubnetLifecycleState
from bittensor.result import ChainError, ErrorCode, ExtrinsicResult
from bittensor.wallets import Keypair

from subnet_rehearsal import chain, chain_compat


class FakeWeightsNamespace:
    def __init__(self, weights_by_block: dict[int, dict[int, dict[int, float]]], block: int):
        self._weights = weights_by_block
        self._block = block

    async def weights(self, netuid: int) -> dict[int, dict[int, float]]:
        return self._weights.get(self._block, {})


class FakeSnapshotView:
    def __init__(self, weights_by_block: dict[int, dict[int, dict[int, float]]], block: int):
        self.block = block
        self.weights = FakeWeightsNamespace(weights_by_block, block)


def test_ephemeral_dev_signers_hide_uris():
    bob_ss58 = Keypair.create_from_uri("//Bob").ss58_address
    charlie_ss58 = Keypair.create_from_uri("//Charlie").ss58_address
    alice_ss58 = Keypair.create_from_uri("//Alice").ss58_address
    signers = chain.create_ephemeral_dev_signers(namespace="secret-ns-tag")

    assert signers.validator.coldkey.ss58_address == bob_ss58
    assert signers.miner_a.coldkey.ss58_address == charlie_ss58
    assert signers.miner_b.coldkey.ss58_address == alice_ss58
    assert (
        len(
            {
                signers.validator.coldkey.ss58_address,
                signers.miner_a.coldkey.ss58_address,
                signers.miner_b.coldkey.ss58_address,
            }
        )
        == 3
    )
    assert signers.miner_a.hotkey.ss58_address != signers.miner_b.hotkey.ss58_address

    assert "secret-ns-tag" not in repr(signers)
    for wallet in (signers.validator, signers.miner_a, signers.miner_b):
        rendered = repr(wallet)
        assert "//Bob" not in rendered
        assert "//Charlie" not in rendered
        assert "//Alice" not in rendered
        assert "secret-ns-tag" not in rendered
        assert not hasattr(wallet, "uri")
        assert not hasattr(wallet, "cold_uri")
        assert not hasattr(wallet, "hot_uri")
        assert not hasattr(wallet, "namespace")


def test_ephemeral_dev_signers_independent_runs_have_distinct_hotkeys():
    bob_ss58 = Keypair.create_from_uri("//Bob").ss58_address
    charlie_ss58 = Keypair.create_from_uri("//Charlie").ss58_address
    alice_ss58 = Keypair.create_from_uri("//Alice").ss58_address

    run1 = chain.create_ephemeral_dev_signers()
    run2 = chain.create_ephemeral_dev_signers()
    ns1 = chain.create_ephemeral_dev_signers(namespace="run-001")
    ns2 = chain.create_ephemeral_dev_signers(namespace="run-002")
    sanitized = chain.create_ephemeral_dev_signers(namespace="run/with spaces///secret")
    empty_ns_1 = chain.create_ephemeral_dev_signers(namespace="///")
    empty_ns_2 = chain.create_ephemeral_dev_signers(namespace="")

    for group in (run1, run2, ns1, ns2, sanitized, empty_ns_1, empty_ns_2):
        assert group.validator.coldkey.ss58_address == bob_ss58
        assert group.miner_a.coldkey.ss58_address == charlie_ss58
        assert group.miner_b.coldkey.ss58_address == alice_ss58

    run_hotkeys = {
        run1.validator.hotkey.ss58_address,
        run1.miner_a.hotkey.ss58_address,
        run1.miner_b.hotkey.ss58_address,
        run2.validator.hotkey.ss58_address,
        run2.miner_a.hotkey.ss58_address,
        run2.miner_b.hotkey.ss58_address,
    }
    assert len(run_hotkeys) == 6

    ns_hotkeys = {
        ns1.validator.hotkey.ss58_address,
        ns1.miner_a.hotkey.ss58_address,
        ns1.miner_b.hotkey.ss58_address,
        ns2.validator.hotkey.ss58_address,
        ns2.miner_a.hotkey.ss58_address,
        ns2.miner_b.hotkey.ss58_address,
    }
    assert len(ns_hotkeys) == 6
    assert "secret" not in repr(sanitized)
    assert empty_ns_1.validator.hotkey.ss58_address != empty_ns_2.validator.hotkey.ss58_address


@pytest.mark.parametrize(
    ("url", "should_pass"),
    [
        ("ws://127.0.0.1:9944", True),
        ("ws://localhost:9944", True),
        ("ws://[::1]:9944", True),
        ("ws://0.0.0.0:9944", False),
        ("ws://192.168.1.10:9944", False),
        ("wss://entrypoint-finney.opentensor.ai:443", False),
        ("http://127.0.0.1:9944", False),
        ("ws://127.0.0.1", False),
    ],
)
def test_loopback_endpoint_guard(url, should_pass):
    if should_pass:
        assert chain.validate_loopback_ws_url(url) == url
    else:
        with pytest.raises(chain.ChainOperationError):
            chain.validate_loopback_ws_url(url)


def test_decode_dispatch_error_module_and_token():
    module_err = chain.decode_dispatch_error({"Module": {"index": 0, "error": "0x00000000"}})
    assert module_err is not None
    assert module_err["module"] == "System"
    assert module_err["name"] == "InvalidSpecName"
    assert module_err["actionable"]

    token_err = chain.decode_dispatch_error({"Token": {"FundsUnavailable": None}})
    assert token_err is not None
    assert token_err["module"] == "Token"
    assert token_err["name"] == "FundsUnavailable"
    assert token_err["actionable"]


def test_retry_exhaustion_shield_inner_expired():
    calls = []

    class FailingClient:
        async def execute(self, intent, wallet, **kwargs):
            calls.append((intent, kwargs))
            return ExtrinsicResult(
                success=False,
                message="MEV shield inner expired",
                error=ChainError("MEV shield inner expired", "ShieldInnerExpired", ErrorCode.EXPIRED),
                data={"shield_carrier_fee_rao": 1000},
            )

    wallet = chain.create_ephemeral_dev_signers().validator
    with pytest.raises(chain.ChainOperationError) as exc_info:
        asyncio.run(
            chain.execute_with_retry(
                FailingClient(),
                bt.BurnedRegister(netuid=2),
                wallet,
                retry_delay_s=0,
            )
        )

    assert len(calls) == 9  # 1 initial + 8 retries
    telemetry = exc_info.value.telemetry
    assert telemetry is not None
    assert telemetry.retry_count == 8
    assert telemetry.attempts == 9
    assert telemetry.carrier_fee_rao == 9000
    assert telemetry.dispatch_error is not None
    assert telemetry.dispatch_error["name"] == "ShieldInnerExpired"


def test_stale_reconciliation_avoids_duplicate_submission():
    attempts = 0
    uid_checks = 0

    class ReconcileClient:
        def __init__(self):
            self.neurons = self

        async def execute(self, intent, wallet, **kwargs):
            nonlocal attempts
            attempts += 1
            return ExtrinsicResult(
                success=False,
                message="Transaction is outdated",
                error=ChainError("Transaction is outdated", "Stale", ErrorCode.EXPIRED),
            )

        async def uid(self, hotkey_ss58: str, netuid: int):
            nonlocal uid_checks
            uid_checks += 1
            return None if uid_checks == 1 else 1

    wallet = chain.create_ephemeral_dev_signers().miner_a
    uid, result, telemetry = asyncio.run(
        chain.burned_register(ReconcileClient(), 2, wallet, retry_delay_s=0)
    )
    assert uid == 1
    assert result.success is True
    assert attempts == 1
    assert uid_checks == 3  # 1 pre-check, 1 in reconcile(), 1 final verification
    assert telemetry.retry_count == 0
    assert telemetry.attempts == 1
    assert telemetry.dispatch_error is None


def test_non_retryable_dispatch_error_fails_immediately():
    attempts = 0

    class NonRetryableClient:
        async def execute(self, intent, wallet, **kwargs):
            nonlocal attempts
            attempts += 1
            return ExtrinsicResult(
                success=False,
                message="BadOrigin",
                error=ChainError("BadOrigin", "BadOrigin", ErrorCode.NOT_AUTHORIZED),
            )

    wallet = chain.create_ephemeral_dev_signers().validator
    with pytest.raises(chain.ChainOperationError) as exc_info:
        asyncio.run(
            chain.execute_with_retry(
                NonRetryableClient(),
                bt.StartCall(netuid=2),
                wallet,
                retry_delay_s=0,
            )
        )

    assert attempts == 1
    assert exc_info.value.telemetry is not None
    assert exc_info.value.telemetry.retry_count == 0
    assert exc_info.value.dispatch_error is not None
    assert exc_info.value.dispatch_error["name"] == "BadOrigin"


def test_forbids_period_64():
    class DummyClient:
        async def execute(self, intent, wallet, **kwargs):
            raise AssertionError("Should not execute with period=64")

    wallet = chain.create_ephemeral_dev_signers().validator
    with pytest.raises(ValueError, match="period=64"):
        asyncio.run(
            chain.execute_with_retry(
                DummyClient(),
                bt.StartCall(netuid=2),
                wallet,
                period=64,
            )
        )


def test_execute_with_retry_omits_period_when_unset_or_none():
    seen_kwargs: list[dict[str, object]] = []

    class CaptureClient:
        async def execute(self, intent, wallet, **kwargs):
            seen_kwargs.append(dict(kwargs))
            return ExtrinsicResult(success=True, extrinsic_id="10-1")

    wallet = chain.create_ephemeral_dev_signers().validator
    asyncio.run(
        chain.execute_with_retry(
            CaptureClient(),
            bt.StartCall(netuid=2),
            wallet,
        )
    )
    asyncio.run(
        chain.execute_with_retry(
            CaptureClient(),
            bt.StartCall(netuid=2),
            wallet,
            period=None,
        )
    )

    assert len(seen_kwargs) == 2
    assert all("period" not in kwargs for kwargs in seen_kwargs)
    assert not hasattr(chain, "DEFAULT_ERA_PERIOD")


def test_execute_with_retry_preserves_explicit_permitted_period():
    seen_periods: list[int | None] = []

    class CaptureClient:
        async def execute(self, intent, wallet, **kwargs):
            seen_periods.append(kwargs.get("period"))
            return ExtrinsicResult(success=True, extrinsic_id="10-1")

    wallet = chain.create_ephemeral_dev_signers().validator
    asyncio.run(
        chain.execute_with_retry(
            CaptureClient(),
            bt.StartCall(netuid=2),
            wallet,
            period=32,
        )
    )

    assert seen_periods == [32]


def test_finalized_readback_handles_empty_tx_block_snapshot():
    at_calls: list[int] = []
    finalized_seq = iter([106, 106, 107])
    weights_by_block = {
        106: {},  # empty snapshot at tx_block must not fail
        107: {0: {1: 0.8999958800829476, 2: 0.10000411991705234}},
    }

    class FinalizedClient:
        async def finalized_block(self) -> int:
            return next(finalized_seq, 107)

        async def at(self, block: int):
            assert type(block) is int
            at_calls.append(block)
            return FakeSnapshotView(weights_by_block, block)

    finalized_block, observed = asyncio.run(
        chain.poll_finalized_weights(
            FinalizedClient(),
            netuid=2,
            validator_uid=0,
            tx_block=106,
            timeout_s=5.0,
            poll_interval_s=0.0,
        )
    )
    assert at_calls == [106, 107]
    assert finalized_block == 107
    assert observed == {1: 0.8999958800829476, 2: 0.10000411991705234}


def test_finalized_readback_deadline_expired():
    class NeverRevealedClient:
        async def finalized_block(self) -> int:
            return 106

        async def at(self, block: int):
            return FakeSnapshotView({106: {}}, block)

    with pytest.raises(chain.ChainOperationError, match="did not reveal"):
        asyncio.run(
            chain.poll_finalized_weights(
                NeverRevealedClient(),
                netuid=2,
                validator_uid=0,
                tx_block=106,
                timeout_s=0.01,
                poll_interval_s=0.005,
            )
        )


def test_weight_quantization_tolerance():
    observed = {1: 0.8999958800829476, 2: 0.10000411991705234}
    result = chain.verify_weights_match(observed, {1: 0.9, 2: 0.1})
    assert result["ok"] is True
    assert result["max_delta"] <= chain.WEIGHT_TOLERANCE

    # Real divergence (e.g. swapped weights or outside u16 quantization) must fail.
    with pytest.raises(chain.WeightVerificationError):
        chain.verify_weights_match(observed, {1: 0.1, 2: 0.9})

    with pytest.raises(chain.WeightVerificationError):
        chain.verify_weights_match({1: 0.89, 2: 0.11}, {1: 0.9, 2: 0.1})

    with pytest.raises(chain.WeightVerificationError):
        chain.verify_weights_match({1: 0.9}, {1: 0.9, 2: 0.1})


def test_weight_correlation_and_stale_rejection():
    submission = chain.WeightSubmission(
        netuid=2,
        validator_uid=0,
        extrinsic_id="106-2",
        tx_block=106,
        reveal_round=34755605,
    )
    evidence = chain.correlate_weight_evidence(
        submission,
        finalized_block=107,
        observed_weights={1: 0.8999958800829476, 2: 0.10000411991705234},
        expected_weights={1: 0.9, 2: 0.1},
    )
    assert evidence["extrinsic_id"] == "106-2"
    assert evidence["tx_block"] == 106
    assert evidence["finalized_block"] == 107
    assert evidence["reveal_round"] == 34755605

    with pytest.raises(chain.ChainOperationError, match="Stale or invalid finality"):
        chain.correlate_weight_evidence(
            submission,
            finalized_block=105,
            observed_weights={1: 0.9, 2: 0.1},
            expected_weights={1: 0.9, 2: 0.1},
        )


def test_registration_and_weights_window_workflow():
    signers = chain.create_ephemeral_dev_signers()
    blocks = iter([98, 99, 100])
    executed: list[tuple[str, dict]] = []

    class WorkflowClient:
        def __init__(self):
            self.subnets = self
            self.neurons = self
            self.hyperparameters = self
            self.weights = self
            self.registered: dict[tuple[str, int], int] = {}

        async def all(self):
            return [SimpleNamespace(netuid=1, owner="5Other")]

        async def uid(self, hotkey_ss58: str, netuid: int):
            assert netuid == 3
            return self.registered.get((hotkey_ss58, netuid))

        async def state(self, netuid: int):
            return SubnetLifecycleState.STARTED

        async def block(self) -> int:
            return next(blocks, 100)

        async def weights_rate_limit(self, netuid: int) -> int:
            return 100

        async def execute(self, intent, wallet, **kwargs):
            assert "period" not in kwargs
            name = type(intent).__name__
            executed.append((name, kwargs))
            if name == "RegisterSubnet":
                return ExtrinsicResult(success=True, extrinsic_id="12-1", data={"netuid": 3})
            if name == "BurnedRegister":
                if intent.hotkey_ss58 == signers.validator.hotkey.ss58_address:
                    uid = 0
                elif intent.hotkey_ss58 == signers.miner_a.hotkey.ss58_address:
                    uid = 1
                else:
                    uid = 2
                self.registered[(intent.hotkey_ss58, intent.netuid)] = uid
                return ExtrinsicResult(
                    success=True,
                    extrinsic_id="15-1",
                    data={"shield_carrier_fee_rao": 500},
                )
            if name == "StartCall":
                return ExtrinsicResult(success=True, extrinsic_id="20-1")
            if name == "SetWeights":
                return ExtrinsicResult(
                    success=True,
                    extrinsic_id="106-2",
                    data={"reveal_round": 34755605},
                )
            raise AssertionError(f"Unexpected intent {name}")

    client = WorkflowClient()
    netuid, _, _ = asyncio.run(chain.register_subnet(client, signers.validator, retry_delay_s=0))
    assert netuid == 3

    val_uid, _, reg_tel = asyncio.run(
        chain.burned_register(client, netuid, signers.validator, retry_delay_s=0)
    )
    assert val_uid == 0
    assert reg_tel.carrier_fee_rao == 500

    _, _ = asyncio.run(chain.start_call(client, netuid, signers.validator, retry_delay_s=0))
    eligible_block = asyncio.run(
        chain.wait_for_weights_window(client, netuid, poll_interval_s=0)
    )
    assert eligible_block >= 100

    submission, _, _ = asyncio.run(
        chain.submit_weights(
            client,
            netuid,
            val_uid,
            signers.validator,
            [1, 2],
            [0.9, 0.1],
            retry_delay_s=0,
        )
    )
    assert submission.extrinsic_id == "106-2"
    assert submission.tx_block == 106
    assert submission.reveal_round == 34755605
    assert [name for name, _ in executed] == [
        "RegisterSubnet",
        "BurnedRegister",
        "StartCall",
        "SetWeights",
    ]


def test_wait_for_weights_window_waits_for_validator_age():
    blocks = iter([100, 103, 106, 107])
    ages = iter([93, 96, 99, 100])
    seen_queries: list[tuple[int, int]] = []

    class AgeClient:
        def __init__(self):
            self.hyperparameters = self
            self.epochs = self

        async def block(self) -> int:
            return next(blocks)

        async def weights_rate_limit(self, netuid: int) -> int:
            assert netuid == 2
            return 100

        async def blocks_since_last_update(self, netuid: int, uid: int) -> int | None:
            seen_queries.append((netuid, uid))
            return next(ages)

    eligible_block = asyncio.run(
        chain.wait_for_weights_window(
            AgeClient(),
            2,
            min_block=100,
            validator_uid=0,
            poll_interval_s=0,
        )
    )
    assert eligible_block == 107
    assert seen_queries == [(2, 0), (2, 0), (2, 0), (2, 0)]


def test_wait_for_weights_window_times_out_when_age_below_rate_limit():
    class StalledAgeClient:
        def __init__(self):
            self.hyperparameters = self
            self.epochs = self

        async def block(self) -> int:
            return 105

        async def weights_rate_limit(self, netuid: int) -> int:
            return 100

        async def blocks_since_last_update(self, netuid: int, uid: int) -> int | None:
            return 93

    with pytest.raises(chain.ChainOperationError, match="blocks_since_last_update=93"):
        asyncio.run(
            chain.wait_for_weights_window(
                StalledAgeClient(),
                2,
                min_block=100,
                validator_uid=0,
                timeout_s=0.0,
                poll_interval_s=0,
            )
        )


def test_burned_register_existing_uid_avoids_execute():
    signers = chain.create_ephemeral_dev_signers(namespace="existing-uid-test")
    uid_queries: list[tuple[str, int]] = []
    execute_calls = 0

    class AlreadyRegisteredClient:
        def __init__(self):
            self.neurons = self

        async def uid(self, hotkey_ss58: str, netuid: int):
            uid_queries.append((hotkey_ss58, netuid))
            if netuid == 3 and hotkey_ss58 == signers.validator.hotkey.ss58_address:
                return 0
            return None

        async def execute(self, intent, wallet, **kwargs):
            nonlocal execute_calls
            execute_calls += 1
            raise AssertionError("execute should not be called when UID already exists on netuid")

    uid, result, telemetry = asyncio.run(
        chain.burned_register(AlreadyRegisteredClient(), 3, signers.validator, retry_delay_s=0)
    )
    assert uid == 0
    assert execute_calls == 0
    assert uid_queries == [(signers.validator.hotkey.ss58_address, 3)]
    assert result.success is True
    assert "reconciled" in result.message.lower()
    assert result.data == {"uid": 0, "netuid": 3, "reconciled": True}
    assert telemetry.attempts == 0
    assert telemetry.retry_count == 0
    assert telemetry.carrier_fee_rao == 0
    assert telemetry.dispatch_error is None


def test_burned_register_missing_uid_proceeds_and_verifies():
    signers = chain.create_ephemeral_dev_signers(namespace="missing-uid-test")
    uid_queries: list[tuple[str, int]] = []
    executed: list[tuple[int, str]] = []
    registered: dict[tuple[str, int], int] = {
        (signers.validator.hotkey.ss58_address, 2): 0,  # prior netuid only
    }

    class MissingOnCurrentNetuidClient:
        def __init__(self):
            self.neurons = self

        async def uid(self, hotkey_ss58: str, netuid: int):
            uid_queries.append((hotkey_ss58, netuid))
            return registered.get((hotkey_ss58, netuid))

        async def execute(self, intent, wallet, **kwargs):
            assert isinstance(intent, bt.BurnedRegister)
            executed.append((intent.netuid, intent.hotkey_ss58))
            registered[(intent.hotkey_ss58, intent.netuid)] = 4
            return ExtrinsicResult(
                success=True,
                extrinsic_id="22-1",
                data={"shield_carrier_fee_rao": 250},
            )

    uid, result, telemetry = asyncio.run(
        chain.burned_register(MissingOnCurrentNetuidClient(), 3, signers.validator, retry_delay_s=0)
    )
    assert uid == 4
    assert executed == [(3, signers.validator.hotkey.ss58_address)]
    assert uid_queries == [
        (signers.validator.hotkey.ss58_address, 3),
        (signers.validator.hotkey.ss58_address, 3),
    ]
    assert result.success is True
    assert result.extrinsic_id == "22-1"
    assert telemetry.attempts == 1
    assert telemetry.retry_count == 0
    assert telemetry.carrier_fee_rao == 250
    assert telemetry.dispatch_error is None


def test_burned_register_raises_when_mapping_missing_after_submit():
    signers = chain.create_ephemeral_dev_signers(namespace="post-submit-missing")

    class UnmappedAfterSubmitClient:
        def __init__(self):
            self.neurons = self

        async def uid(self, hotkey_ss58: str, netuid: int):
            return None

        async def execute(self, intent, wallet, **kwargs):
            return ExtrinsicResult(success=True, extrinsic_id="30-1")

    with pytest.raises(chain.ChainOperationError, match="was not assigned a UID on netuid 3"):
        asyncio.run(
            chain.burned_register(
                UnmappedAfterSubmitClient(), 3, signers.validator, retry_delay_s=0
            )
        )


def test_verify_weights_match_handles_dropped_zeros():
    result = chain.verify_weights_match({1: 1.0}, {1: 1.0, 2: 0.0})
    assert result["ok"] is True
    assert result["max_delta"] == 0.0

    with pytest.raises(chain.WeightVerificationError):
        chain.verify_weights_match({1: 0.9}, {1: 0.9, 2: 0.1})


def test_submit_weights_reconcile_does_not_fabricate_extrinsic_id():
    signers = chain.create_ephemeral_dev_signers(namespace="reconcile-no-fake-id")

    class ReconcileClient:
        def __init__(self):
            self.weights = self

        async def execute(self, intent, wallet, **kwargs):
            return ExtrinsicResult(
                success=False,
                message="Non-retryable HotKeyAlreadyRegisteredInSubNet",
                error={"Module": {"index": 7, "error": "0x01000000"}},
            )

        async def timelocked_weight_commits(self, netuid: int):
            return {
                100: [
                    {
                        "hotkey": signers.validator.hotkey.ss58_address,
                        "reveal_round": 999,
                        "commit_block": 108,
                    }
                ]
            }

    submission, _result, telemetry = asyncio.run(
        chain.submit_weights(
            ReconcileClient(),
            netuid=2,
            validator_uid=0,
            wallet=signers.validator,
            uids=[1, 2],
            weights=[0.9, 0.1],
            retry_delay_s=0,
        )
    )
    assert submission.extrinsic_id is None
    assert submission.reconciled is True
    assert submission.tx_block == 108
    assert submission.reveal_round == 999
    assert telemetry.dispatch_error is None

    evidence = chain.correlate_weight_evidence(
        submission,
        finalized_block=110,
        observed_weights={1: 0.9, 2: 0.1},
        expected_weights={1: 0.9, 2: 0.1},
    )
    assert evidence["extrinsic_id"] is None


def test_execute_with_retry_preserves_telemetry_when_reconcile_raises():
    signers = chain.create_ephemeral_dev_signers(namespace="reconcile-raises")

    class FailingClient:
        async def execute(self, intent, wallet, **kwargs):
            return ExtrinsicResult(
                success=False,
                message="Invalid parameter",
                data={"shield_carrier_fee_rao": 123},
            )

    async def broken_reconcile():
        raise RuntimeError("transient rpc error")

    with pytest.raises(chain.ChainOperationError) as exc_info:
        asyncio.run(
            chain.execute_with_retry(
                FailingClient(),
                bt.StartCall(netuid=2),
                signers.validator,
                reconcile=broken_reconcile,
                retry_delay_s=0,
            )
        )
    assert exc_info.value.telemetry is not None
    assert exc_info.value.telemetry.attempts == 1
    assert exc_info.value.telemetry.carrier_fee_rao == 123


def test_decode_dispatch_error_malformed_and_narrow_retryable_nonce():
    decoded = chain.decode_dispatch_error({"Module": {"index": "not-an-int", "error": "zzzz"}})
    assert decoded is not None
    assert decoded["module"] is None

    assert chain._is_retryable_failure(None, RuntimeError("invalid nonce format"), None) is False
    assert chain._is_retryable_failure(None, RuntimeError("Transaction is outdated"), None) is True


def test_poll_finalized_weights_empty_grace_window():
    class EmptyAfterFinalityClient:
        async def finalized_block(self) -> int:
            return 110

        async def at(self, block: int):
            return FakeSnapshotView({}, block)

    fin_block, observed = asyncio.run(
        chain.poll_finalized_weights(
            EmptyAfterFinalityClient(),
            netuid=2,
            validator_uid=0,
            tx_block=106,
            timeout_s=5.0,
            poll_interval_s=0.0,
            empty_grace_s=0.0,
        )
    )
    assert fin_block == 110
    assert observed == {}


def test_chain_compat_submit_unshielded_intent_with_and_without_substrate():
    calls = []

    class FakeSubstrate:
        async def submit(self, call, keypair, **kwargs):
            calls.append((call, kwargs))
            return ExtrinsicResult(success=True, extrinsic_id="10-1")

    class FakeIntent:
        async def build(self, substrate, wallet):
            return "built-call"

    class ClientWithSubstrate:
        _substrate = FakeSubstrate()

    class ClientWithoutSubstrate:
        pass

    wallet = chain.create_ephemeral_dev_signers().validator
    result = asyncio.run(
        chain_compat.submit_unshielded_intent(ClientWithSubstrate(), FakeIntent(), wallet)
    )
    assert result is not None
    assert result.success is True
    assert calls[0][0] == "built-call"
    kwargs = calls[0][1]
    assert kwargs["period"] == chain_compat.BURNED_REGISTER_SETUP_PERIOD == 128
    assert kwargs["wait_for_inclusion"] is True
    assert kwargs["wait_for_finalization"] is True
    assert chain_compat.has_raw_transport(ClientWithSubstrate()) is True
    assert chain_compat.has_raw_transport(ClientWithoutSubstrate()) is False
    assert (
        asyncio.run(
            chain_compat.submit_unshielded_intent(
                ClientWithoutSubstrate(), FakeIntent(), wallet
            )
        )
        is None
    )


def test_chain_compat_probe_sdk_compat_digest_and_symbols(tmp_path):
    compose = tmp_path / "docker-compose.yml"
    compose.write_text(f"services:\n  subtensor:\n    image: {chain_compat.PINNED_IMAGE_DIGEST}\n", encoding="utf-8")
    fake_sdk = SimpleNamespace(
        __version__=chain_compat.TESTED_SDK_VERSION,
        SetWeights=object(),
        SetHyperparameter=object(),
        Subtensor=object(),
    )
    payload = chain_compat.probe_sdk_compat(
        root=tmp_path, import_module=lambda _name: fake_sdk
    )
    assert payload["sdk_version"] == "11.3.11"
    assert payload["pinned_image_digest"] == chain_compat.PINNED_IMAGE_DIGEST
    assert payload["digest_matches_tested"] is True
    assert "warning" not in payload

    drifted = "ghcr.io/raofoundation/subtensor-localnet@sha256:" + "0" * 64
    compose.write_text(f"services:\n  subtensor:\n    image: {drifted}\n", encoding="utf-8")
    drifted_payload = chain_compat.probe_sdk_compat(
        root=tmp_path, import_module=lambda _name: fake_sdk
    )
    assert drifted_payload["digest_matches_tested"] is False
    assert drifted_payload["pinned_image_digest"] == drifted
    assert "warning" in drifted_payload

    compose.unlink()
    with pytest.raises(chain_compat.SdkCompatError, match="sha256"):
        chain_compat.probe_sdk_compat(root=tmp_path, import_module=lambda _name: fake_sdk)

    incomplete = SimpleNamespace(__version__="11.3.11")
    with pytest.raises(chain_compat.SdkCompatError, match="SetWeights"):
        chain_compat.probe_sdk_compat(
            root=tmp_path, import_module=lambda _name: incomplete
        )

    def fail_import(_name):
        raise ImportError("no bittensor")

    with pytest.raises(chain_compat.SdkCompatError, match="Failed to import bittensor"):
        chain_compat.probe_sdk_compat(root=tmp_path, import_module=fail_import)
