"""Scenario execution runner extracted from the CLI lifecycle."""

from __future__ import annotations

from typing import Any

import bittensor as bt

from subnet_rehearsal import chain, miners, scenarios
from subnet_rehearsal import validator as validator_mod
from subnet_rehearsal.validator import Validator, targets_from_miners

WS_URL = chain.DEFAULT_WS_URL


def _offline_scoring_status(
    scenario_spec: scenarios.ScenarioSpec,
    scores: dict[int, float],
    uid_a: int,
    uid_b: int,
) -> str:
    """Compare adapter.score() output against independent expectations with no chain."""
    expected = scenario_spec.expected_weights(uid_a=uid_a, uid_b=uid_b)
    if set(scores) != set(expected):
        return "fail"
    for uid, expected_weight in expected.items():
        if abs(float(scores.get(uid, 0.0)) - float(expected_weight)) > chain.WEIGHT_TOLERANCE:
            return "fail"
    return "pass"


def _metagraph_view(
    netuid: int,
    current_uid_to_hotkey: dict[int, str],
    *,
    score_uid_to_hotkey: dict[int, str] | None = None,
) -> dict[str, Any]:
    hotkey_to_uid = {hotkey: uid for uid, hotkey in current_uid_to_hotkey.items()}
    view: dict[str, Any] = {
        "netuid": netuid,
        "uid_to_hotkey": dict(current_uid_to_hotkey),
        "hotkey_to_uid": hotkey_to_uid,
        "score_uid_to_hotkey": dict(score_uid_to_hotkey or current_uid_to_hotkey),
    }
    if current_uid_to_hotkey:
        view["valid_uids"] = sorted(current_uid_to_hotkey)
    return view


def _hotkey_mapped_payload(
    scores: dict[int, float],
    *,
    score_uid_to_hotkey: dict[int, str],
    current_uid_to_hotkey: dict[int, str],
    version_key: int,
) -> validator_mod.WeightsPayload:
    hotkey_to_uid = {hotkey: uid for uid, hotkey in current_uid_to_hotkey.items()}
    uids: list[int] = []
    weights: list[float] = []
    for score_uid, weight in sorted(scores.items()):
        hotkey = score_uid_to_hotkey.get(int(score_uid))
        if hotkey is None:
            raise validator_mod.PayloadValidationError(
                f"INVALID_WEIGHTS_PAYLOAD: no score-time hotkey for UID {score_uid}"
            )
        new_uid = hotkey_to_uid.get(hotkey)
        if new_uid is None:
            raise validator_mod.PayloadValidationError(
                f"INVALID_WEIGHTS_PAYLOAD: hotkey {hotkey} for UID {score_uid} is not "
                "registered in the current metagraph"
            )
        uids.append(int(new_uid))
        weights.append(float(weight))
    return validator_mod.WeightsPayload(
        uids=tuple(uids),
        weights=tuple(weights),
        version_key=int(version_key),
        raw_u16=False,
        source="sr_default",
    )


async def execute_rehearsal(
    scenario_spec: scenarios.ScenarioSpec,
    report_data: dict[str, Any],
    *,
    validator_factory: Any = Validator,
    version_key_override: int | None = None,
    commit_reveal_override: bool | None = None,
    map_hotkeys: bool = False,
    ws_url: str = WS_URL,
) -> dict[str, Any]:
    telemetry = chain.AttemptTelemetry()
    signers = chain.create_ephemeral_dev_signers(namespace=report_data.get("run_id"))

    def _record_telemetry(tel: chain.AttemptTelemetry) -> None:
        nonlocal telemetry
        telemetry = telemetry.merge(tel)
        report_data.update(telemetry.to_dict())

    try:
        report_data["stage"] = "connect_subtensor"
        async with chain.connect_subtensor(ws_url) as client:
            report_data["stage"] = "register_subnet"
            netuid, _, tel = await chain.register_subnet(client, signers.validator)
            _record_telemetry(tel)
            report_data["netuid"] = netuid

            report_data["stage"] = "register_validator"
            validator_uid, _, tel = await chain.burned_register(
                client, netuid, signers.validator
            )
            _record_telemetry(tel)
            report_data["validator_uid"] = validator_uid

            if scenario_spec.uid_reuse:
                # Register miner B first so it is the older neuron and gets
                # evicted by the stranger registration (make-before-break test).
                report_data["stage"] = "register_miner_b"
                uid_b, _, tel = await chain.burned_register(client, netuid, signers.miner_b)
                _record_telemetry(tel)
                report_data["stage"] = "register_miner_a"
                uid_a, _, tel = await chain.burned_register(client, netuid, signers.miner_a)
                _record_telemetry(tel)
            else:
                report_data["stage"] = "register_miner_a"
                uid_a, _, tel = await chain.burned_register(client, netuid, signers.miner_a)
                _record_telemetry(tel)

                report_data["stage"] = "register_miner_b"
                uid_b, _, tel = await chain.burned_register(client, netuid, signers.miner_b)
                _record_telemetry(tel)

            if len({validator_uid, uid_a, uid_b}) != 3:
                raise chain.ChainOperationError(
                    f"Expected distinct UIDs for validator/miners, got {(validator_uid, uid_a, uid_b)}"
                )

            report_data["stage"] = "start_call"
            _, tel = await chain.start_call(client, netuid, signers.validator)
            _record_telemetry(tel)

            effective_version_key = (
                int(scenario_spec.submitted_version_key)
                if version_key_override is None
                else int(version_key_override)
            )
            commit_reveal_setting = (
                scenario_spec.commit_reveal_enabled
                if commit_reveal_override is None
                else bool(commit_reveal_override)
            )

            if (
                scenario_spec.stale_version
                or scenario_spec.set_weights_version is not None
                or commit_reveal_setting is not None
            ):
                report_data["stage"] = "configure_hyperparameters"
                if scenario_spec.stale_version or scenario_spec.set_weights_version is not None:
                    target_version = (
                        scenario_spec.set_weights_version
                        if scenario_spec.set_weights_version is not None
                        else 0
                    )
                    _, tel = await chain.set_hyperparameter(
                        client,
                        netuid,
                        "weights_version",
                        int(target_version),
                        signers.validator,
                    )
                    _record_telemetry(tel)
                if commit_reveal_setting is not None:
                    _, tel = await chain.set_hyperparameter(
                        client,
                        netuid,
                        "commit_reveal_weights_enabled",
                        bool(commit_reveal_setting),
                        signers.validator,
                    )
                    _record_telemetry(tel)

            configs = scenario_spec.build_miner_configs(uid_a=uid_a, uid_b=uid_b)
            expected_weights = scenario_spec.expected_weights(uid_a=uid_a, uid_b=uid_b)
            report_data["expected_weights"] = {str(k): v for k, v in expected_weights.items()}
            report_data["weight_tolerance"] = chain.WEIGHT_TOLERANCE
            report_data["latency_budget_ms"] = scenario_spec.latency_budget_ms
            report_data["injected_delay_ms"] = max(
                scenario_spec.miner_a.delay_ms, scenario_spec.miner_b.delay_ms
            )

            score_uid_to_hotkey = await chain.read_uid_hotkey_map(client, netuid)

            report_data["stage"] = "validate_miners"
            with miners.MinerPair(configs) as pair:
                active_validator = validator_factory()
                validation = await active_validator.evaluate(targets_from_miners(pair.miners))
            report_data["adapter"] = validation.adapter_name
            report_data["integration_type"] = validation.integration_type
            report_data["_offline_status"] = _offline_scoring_status(
                scenario_spec, dict(validation.weights), uid_a, uid_b
            )

            cfg_by_uid = {cfg.uid: cfg for cfg in configs}
            report_data["miners"] = [
                {
                    "name": obs.name,
                    "uid": obs.uid,
                    "ok": obs.ok,
                    "latency_ms": obs.latency_ms,
                    "injected_delay_ms": cfg_by_uid[obs.uid].delay_ms,
                    "status_code": obs.status_code,
                    "error": obs.error,
                }
                for obs in validation.observations
            ]
            report_data["latency_ms"] = round(
                max((obs.latency_ms for obs in validation.observations), default=0.0), 3
            )

            if scenario_spec.uid_reuse:
                report_data["stage"] = "configure_uid_reuse"
                for raw_call in (
                    bt.calls.AdminUtils.sudo_set_min_allowed_uids(netuid, 2),
                    bt.calls.AdminUtils.sudo_set_min_non_immune_uids(netuid, 0),
                ):
                    _, tel = await chain.sudo_root_call(client, raw_call, signers.miner_b)
                    _record_telemetry(tel)
                for hp_name, hp_value in (("immunity_period", 1), ("max_allowed_uids", 3)):
                    _, tel = await chain.set_hyperparameter(
                        client, netuid, hp_name, hp_value, signers.validator
                    )
                    _record_telemetry(tel)

                report_data["stage"] = "register_stranger"
                stranger_uid, _, tel = await chain.burned_register(
                    client,
                    netuid,
                    signers.stranger,
                    hotkey_ss58=signers.stranger.hotkey.ss58_address,
                )
                _record_telemetry(tel)
                report_data["stage"] = "raise_max_allowed_uids"
                _, tel = await chain.set_hyperparameter(
                    client, netuid, "max_allowed_uids", 4, signers.validator
                )
                _record_telemetry(tel)
                report_data["stage"] = "reregister_miner_b"
                new_miner_b_uid, _, tel = await chain.burned_register(
                    client, netuid, signers.miner_b
                )
                _record_telemetry(tel)
                if new_miner_b_uid == uid_b:
                    raise chain.ChainOperationError(
                        "Expected miner B to be pruned and re-registered at a new UID"
                    )

                current_uid_to_hotkey = await chain.read_uid_hotkey_map(client, netuid)
                if not current_uid_to_hotkey:
                    current_uid_to_hotkey = dict(score_uid_to_hotkey)
                    current_uid_to_hotkey[new_miner_b_uid] = signers.miner_b.hotkey.ss58_address
                    current_uid_to_hotkey[uid_b] = signers.stranger.hotkey.ss58_address
                metagraph_view = _metagraph_view(
                    netuid,
                    current_uid_to_hotkey,
                    score_uid_to_hotkey=score_uid_to_hotkey,
                )
                hook = getattr(active_validator.adapter, "build_weights_payload", None)
                if map_hotkeys and not callable(hook):
                    payload = _hotkey_mapped_payload(
                        dict(validation.weights),
                        score_uid_to_hotkey=score_uid_to_hotkey,
                        current_uid_to_hotkey=current_uid_to_hotkey,
                        version_key=effective_version_key,
                    )
                else:
                    payload = validator_mod.resolve_weights_payload(
                        active_validator.adapter,
                        dict(validation.weights),
                        metagraph_view,
                        default_version_key=effective_version_key,
                    )
                report_data["payload_source"] = payload.source

                previous_row = await chain.read_validator_weights_row(
                    client, netuid, validator_uid
                )
                report_data["stage"] = "wait_weights_window"
                await chain.wait_for_weights_window(
                    client,
                    netuid,
                    min_block=chain.MIN_WEIGHTS_BLOCK,
                    validator_uid=validator_uid,
                )
                report_data["stage"] = "submit_weights"
                submission, _, tel = await chain.submit_weights(
                    client,
                    netuid,
                    validator_uid,
                    signers.validator,
                    payload.uids,
                    payload.weights,
                    version_key=payload.version_key,
                    raw_u16=payload.raw_u16,
                )
                _record_telemetry(tel)
                report_data.update(
                    extrinsic_id=submission.extrinsic_id,
                    tx_block=submission.tx_block,
                    reveal_round=submission.reveal_round,
                )

                report_data["stage"] = "poll_finalized_weights"
                finalized_block, observed_weights = await chain.poll_finalized_weights(
                    client,
                    netuid,
                    validator_uid,
                    tx_block=submission.tx_block,
                    previous_row=previous_row or None,
                )
                report_data["finalized_block"] = finalized_block
                report_data["observed_weights"] = {
                    str(k): v for k, v in observed_weights.items()
                }

                report_data["stage"] = "verify_outcome"
                final_uid_to_hotkey = (
                    await chain.read_uid_hotkey_map(client, netuid, block=finalized_block)
                    or current_uid_to_hotkey
                )
                expected_by_hotkey: dict[str, float] = {}
                for role_uid, role_weight in (
                    (uid_a, expected_weights[uid_a]),
                    (uid_b, expected_weights[uid_b]),
                ):
                    hotkey = score_uid_to_hotkey.get(role_uid)
                    if hotkey is None:
                        raise chain.ChainOperationError(
                            f"Missing score-time hotkey for UID {role_uid}"
                        )
                    expected_by_hotkey[hotkey] = float(role_weight)

                observed_by_hotkey: dict[str, float] = {}
                for uid, weight in observed_weights.items():
                    hotkey = final_uid_to_hotkey.get(int(uid))
                    key = hotkey or f"unregistered-uid-{uid}"
                    observed_by_hotkey[key] = observed_by_hotkey.get(key, 0.0) + float(weight)

                has_maps = bool(score_uid_to_hotkey) and bool(final_uid_to_hotkey)
                if has_maps:
                    report_data["drift"] = scenarios.build_uid_reuse_drift(
                        score_uid_to_hotkey=score_uid_to_hotkey,
                        finalized_uid_to_hotkey=final_uid_to_hotkey,
                        expected_by_hotkey=expected_by_hotkey,
                        observed_by_uid=observed_weights,
                    )
                    hotkey_verification = scenarios.verify_hotkey_weights(
                        expected_by_hotkey, observed_by_hotkey
                    )
                else:
                    report_data["drift"] = []
                    hotkey_verification = {"ok": True, "skipped": "no metagraph map"}

                observations_assertions = scenarios.verify_scenario_outcome(
                    scenario_spec,
                    validation.observations,
                    dict(validation.weights),
                    uid_a=uid_a,
                    uid_b=uid_b,
                )
                correlation = chain.correlate_weight_evidence(
                    submission,
                    finalized_block=finalized_block,
                    observed_weights=observed_by_hotkey if has_maps else observed_weights,
                    expected_weights=expected_by_hotkey if has_maps else expected_weights,
                )
                report_data["assertions"] = {
                    **observations_assertions,
                    "uid_reuse": {
                        **hotkey_verification,
                        "stranger_uid": stranger_uid,
                        "new_miner_b_uid": new_miner_b_uid,
                    },
                    "correlation": correlation,
                }
                report_data.update(stage="completed", status="pass", exit_code=0)
                return report_data

            report_data["stage"] = "wait_weights_window"
            await chain.wait_for_weights_window(
                client,
                netuid,
                min_block=chain.MIN_WEIGHTS_BLOCK,
                validator_uid=validator_uid,
            )

            current_uid_to_hotkey = await chain.read_uid_hotkey_map(client, netuid)
            metagraph_view = _metagraph_view(
                netuid,
                current_uid_to_hotkey,
                score_uid_to_hotkey=score_uid_to_hotkey or current_uid_to_hotkey,
            )
            payload = validator_mod.resolve_weights_payload(
                active_validator.adapter,
                dict(validation.weights),
                metagraph_view,
                default_version_key=effective_version_key,
            )
            report_data["payload_source"] = payload.source

            if scenario_spec.swap_hotkey_trap:
                report_data["stage"] = "submit_weights"
                submission, _, tel = await chain.submit_weights(
                    client,
                    netuid,
                    validator_uid,
                    signers.validator,
                    payload.uids,
                    payload.weights,
                    version_key=payload.version_key,
                    raw_u16=payload.raw_u16,
                )
                _record_telemetry(tel)
                report_data.update(
                    extrinsic_id=submission.extrinsic_id,
                    tx_block=submission.tx_block,
                    reveal_round=submission.reveal_round,
                )
                report_data["stage"] = "swap_hotkey"
                replacement = chain.create_ephemeral_replacement_hotkey(
                    namespace=report_data.get("run_id")
                )
                swap_result, tel = await chain.swap_hotkey(
                    client,
                    netuid,
                    signers.validator,
                    replacement.hotkey.ss58_address,
                )
                _record_telemetry(tel)
                swap_assertion = {
                    "extrinsic_id": swap_result.extrinsic_id,
                    "new_validator_hotkey": replacement.hotkey.ss58_address,
                }
                report_data["stage"] = "poll_finalized_weights"
                finalized_block, observed_weights = await chain.poll_finalized_weights(
                    client,
                    netuid,
                    validator_uid,
                    tx_block=submission.tx_block,
                    timeout_s=60.0,
                    empty_grace_s=20.0,
                )
                report_data["finalized_block"] = finalized_block
                report_data["observed_weights"] = {
                    str(k): v for k, v in observed_weights.items()
                }
                report_data["stage"] = "verify_outcome"
                if not observed_weights:
                    report_data["assertions"] = {"swap_hotkey": swap_assertion}
                    raise chain.WeightVerificationError(
                        "COMMIT_UNREVEALABLE_AFTER_SWAP: pending weight commit was not "
                        "revealed after swap_hotkey; neither the old nor the new hotkey "
                        f"applied weights (swap_extrinsic={swap_result.extrinsic_id})"
                    )
                correlation = chain.correlate_weight_evidence(
                    submission,
                    finalized_block=finalized_block,
                    observed_weights=observed_weights,
                    expected_weights=expected_weights,
                )
                assertions = scenarios.verify_scenario_outcome(
                    scenario_spec,
                    validation.observations,
                    observed_weights,
                    uid_a=uid_a,
                    uid_b=uid_b,
                )
                report_data["assertions"] = {
                    **assertions,
                    "correlation": correlation,
                    "swap_hotkey": swap_assertion,
                }
                report_data.update(stage="completed", status="pass", exit_code=0)
                return report_data

            chain_weights_version: int | None = None
            if scenario_spec.stale_version or scenario_spec.set_weights_version is not None:
                chain_weights_version = await chain.read_weights_version(client, netuid)

            commit_reveal_effective = (
                True if commit_reveal_setting is None else bool(commit_reveal_setting)
            )
            report_data["stage"] = "submit_weights"
            try:
                submission, _, tel = await chain.submit_weights(
                    client,
                    netuid,
                    validator_uid,
                    signers.validator,
                    payload.uids,
                    payload.weights,
                    version_key=payload.version_key,
                    raw_u16=payload.raw_u16,
                )
            except chain.ChainOperationError as exc:
                dispatch_name = (exc.dispatch_error or {}).get("name")
                if scenario_spec.stale_version and (
                    dispatch_name in {"IncorrectWeightVersionKey", "IncorrectWeightVersion"}
                    or "IncorrectWeightVersionKey" in str(exc)
                ):
                    if exc.telemetry is not None:
                        _record_telemetry(exc.telemetry)
                    if exc.dispatch_error is not None:
                        report_data["dispatch_error"] = exc.dispatch_error
                    report_data["timeline"] = {
                        "tx_block": None,
                        "chain_weights_version": chain_weights_version,
                        "submitted_version_key": payload.version_key,
                        "reveal_window": {
                            "reveal_round": None,
                            "finalized_block": None,
                            "commit_reveal_enabled": commit_reveal_effective,
                            "weights_finalized": False,
                        },
                    }
                    raise chain.WeightVerificationError(
                        "VERSION_KEY_STALE: chain rejected SetWeights with "
                        f"IncorrectWeightVersionKey (submitted_version_key={payload.version_key}, "
                        f"chain_weights_version={chain_weights_version})"
                    ) from exc
                raise
            _record_telemetry(tel)
            report_data.update(
                extrinsic_id=submission.extrinsic_id,
                tx_block=submission.tx_block,
                reveal_round=submission.reveal_round,
            )

            report_data["stage"] = "poll_finalized_weights"
            finalized_block, observed_weights = await chain.poll_finalized_weights(
                client,
                netuid,
                validator_uid,
                tx_block=submission.tx_block,
            )
            report_data["finalized_block"] = finalized_block
            report_data["observed_weights"] = {str(k): v for k, v in observed_weights.items()}

            report_data["stage"] = "verify_outcome"
            if scenario_spec.stale_version:
                chain_version_after = await chain.read_weights_version(client, netuid)
                if chain_version_after is not None:
                    chain_weights_version = chain_version_after
                report_data["timeline"] = {
                    "tx_block": submission.tx_block,
                    "chain_weights_version": chain_weights_version,
                    "submitted_version_key": payload.version_key,
                    "reveal_window": {
                        "reveal_round": submission.reveal_round,
                        "finalized_block": finalized_block,
                        "commit_reveal_enabled": commit_reveal_effective,
                        "weights_finalized": bool(observed_weights),
                    },
                }
                if not observed_weights:
                    if (
                        chain_weights_version is not None
                        and payload.version_key < chain_weights_version
                    ):
                        raise chain.WeightVerificationError(
                            "VERSION_KEY_STALE: extrinsic succeeded but finalized weights are "
                            f"empty; submitted_version_key={payload.version_key} < "
                            f"chain_weights_version={chain_weights_version} "
                            "(silent drop during commit-reveal reveal)"
                        )
                    raise scenarios.ScenarioAssertionError(
                        "SILENT_DROP_COMMIT_REVEAL: extrinsic succeeded but finalized weights "
                        f"are empty after reveal window (submitted_version_key={payload.version_key}, "
                        f"chain_weights_version={chain_weights_version})"
                    )

            correlation = chain.correlate_weight_evidence(
                submission,
                finalized_block=finalized_block,
                observed_weights=observed_weights,
                expected_weights=expected_weights,
            )
            assertions = scenarios.verify_scenario_outcome(
                scenario_spec,
                validation.observations,
                observed_weights,
                uid_a=uid_a,
                uid_b=uid_b,
            )
            report_data["assertions"] = {**assertions, "correlation": correlation}
            report_data.update(stage="completed", status="pass", exit_code=0)
            return report_data
    except chain.ChainOperationError as exc:
        if exc.telemetry is not None:
            _record_telemetry(exc.telemetry)
        if exc.dispatch_error is not None:
            report_data["dispatch_error"] = exc.dispatch_error
        raise


async def run_lifecycle(*, validator: Validator | None = None) -> dict[str, Any]:
    """Run the multi-round healthy -> degraded -> recovered lifecycle check."""
    return await scenarios.run_lifecycle_verification(validator=validator or Validator())
