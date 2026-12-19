"""Subtensor localnet chain operations, bounded retries, dispatch decoding, and finalized readback."""

from __future__ import annotations

import asyncio
import ipaddress
import re
import time
import uuid
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

import bittensor as bt
from bittensor.result import (
    ERRORS,
    ChainError,
    ErrorCode,
    ExtrinsicResult,
    chain_error_from_dispatch,
)
from bittensor.wallets import Keypair

DEFAULT_WS_URL = "ws://127.0.0.1:9944"
MAX_RETRIES = 8
MIN_WEIGHTS_BLOCK = 100
WEIGHT_TOLERANCE = 2 / 65535
BURNED_REGISTER_SETUP_PERIOD = 128
SUDO_SETUP_PERIOD = 128
WINDOW_RETRY_ERROR = "AdminActionProhibitedDuringWeightsWindow"
ADMIN_RETRY_ERRORS = frozenset({WINDOW_RETRY_ERROR, "TxRateLimitExceeded"})

RETRYABLE_ERROR_NAMES = frozenset(
    {
        "ShieldInnerExpired",
        "ShieldInnerExpiredBeforeBroadcast",
        "ShieldKeyExpired",
        "Stale",
    }
)

_RETRYABLE_MESSAGE_FRAGMENTS = (
    "transaction is outdated",
    "stale",
    "priority is too low",
    "temporarily banned",
)


class ChainOperationError(Exception):
    """Operational chain failure (maps to exit code 2)."""

    def __init__(
        self,
        message: str,
        *,
        telemetry: AttemptTelemetry | None = None,
        dispatch_error: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.telemetry = telemetry
        self.dispatch_error = dispatch_error


class WeightVerificationError(Exception):
    """Observed on-chain weights diverged from expected values (maps to exit code 1)."""


@dataclass
class AttemptTelemetry:
    """Sanitized retry and fee telemetry for chain submissions."""

    retry_count: int = 0
    attempts: int = 0
    carrier_fee_rao: int = 0
    dispatch_error: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "retry_count": self.retry_count,
            "attempts": self.attempts,
            "carrier_fee_rao": self.carrier_fee_rao,
            "dispatch_error": self.dispatch_error,
        }

    def merge(self, other: AttemptTelemetry) -> AttemptTelemetry:
        return AttemptTelemetry(
            retry_count=self.retry_count + other.retry_count,
            attempts=self.attempts + other.attempts,
            carrier_fee_rao=self.carrier_fee_rao + other.carrier_fee_rao,
            dispatch_error=other.dispatch_error or self.dispatch_error,
        )


@dataclass(frozen=True)
class WeightSubmission:
    """Correlation metadata for a submitted SetWeights extrinsic."""

    netuid: int
    validator_uid: int
    extrinsic_id: str | None
    tx_block: int
    reveal_round: int | None = None
    reconciled: bool = False


class EphemeralWallet:
    """In-memory KeyedWallet backed by ephemeral dev keypairs without storing URIs."""

    def __init__(self, coldkey: Keypair, hotkey: Keypair) -> None:
        self._coldkey = coldkey
        self._hotkey = hotkey

    @property
    def coldkey(self) -> Keypair:
        return self._coldkey

    @property
    def coldkeypub(self) -> Keypair:
        return self._coldkey

    @property
    def hotkey(self) -> Keypair:
        return self._hotkey

    def __repr__(self) -> str:
        return (
            f"EphemeralWallet(coldkey={self._coldkey.ss58_address!r}, "
            f"hotkey={self._hotkey.ss58_address!r})"
        )


@dataclass(frozen=True)
class DevSigners:
    """Separate ephemeral dev signers for subnet owner/validator and miners."""

    validator: EphemeralWallet
    miner_a: EphemeralWallet
    miner_b: EphemeralWallet
    stranger: EphemeralWallet


def _wallet_from_uris(cold_uri: str, hot_uri: str) -> EphemeralWallet:
    # Build keypairs immediately and drop the URI strings so they are never retained.
    return EphemeralWallet(
        coldkey=Keypair.create_from_uri(cold_uri),
        hotkey=Keypair.create_from_uri(hot_uri),
    )


def _sanitize_signer_namespace(namespace: str | None) -> str:
    if namespace is None:
        return uuid.uuid4().hex[:12]
    cleaned = re.sub(r"[^A-Za-z0-9_-]+", "-", str(namespace)).strip("-_")
    return cleaned or uuid.uuid4().hex[:12]


def create_ephemeral_dev_signers(namespace: str | None = None) -> DevSigners:
    """Create separate ephemeral dev signers (//Bob, //Charlie, //Alice) without exposing URIs."""
    tag = _sanitize_signer_namespace(namespace)
    return DevSigners(
        validator=_wallet_from_uris("//Bob", f"//Bob//validator//{tag}"),
        miner_a=_wallet_from_uris("//Charlie", f"//Charlie//miner-a//{tag}"),
        miner_b=_wallet_from_uris("//Alice", f"//Alice//miner-b//{tag}"),
        stranger=_wallet_from_uris("//Dave", f"//Dave//stranger//{tag}"),
    )


def create_ephemeral_replacement_hotkey(namespace: str | None = None) -> EphemeralWallet:
    """Create a fresh coldkey-owned hotkey for the swap_hotkey regression scenario."""
    tag = _sanitize_signer_namespace(namespace)
    return _wallet_from_uris("//Bob", f"//Bob//replacement-hotkey//{tag}")


def is_loopback_host(host: str | None) -> bool:
    if not host:
        return False
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def validate_loopback_ws_url(ws_url: str = DEFAULT_WS_URL) -> str:
    """Reject non-loopback WebSocket endpoints before any RPC or signing."""
    parsed = urlparse(ws_url)
    if parsed.scheme not in {"ws", "wss"}:
        raise ChainOperationError(f"Unsupported Subtensor WebSocket scheme: {ws_url}")
    if not is_loopback_host(parsed.hostname) or parsed.port is None:
        raise ChainOperationError(
            f"Subtensor endpoint must target loopback with explicit port: {ws_url}"
        )
    return ws_url


def connect_subtensor(ws_url: str = DEFAULT_WS_URL) -> bt.Subtensor:
    """Validate loopback endpoint and construct a bt.Subtensor client."""
    validated = validate_loopback_ws_url(ws_url)
    return bt.Subtensor(validated, fallback_endpoints=[], archive_endpoints=[])


def decode_dispatch_error(error: Any) -> dict[str, Any] | None:
    """Decode a ChainError, ExtrinsicResult, or raw DispatchError into actionable info."""
    if error is None:
        return None

    if isinstance(error, ExtrinsicResult):
        if error.success and error.error is None:
            return None
        error = error.error or error.message

    if isinstance(error, dict):
        module_name: str | None = None
        if "Module" in error and isinstance(error["Module"], dict):
            mod = error["Module"]
            try:
                pallet_idx = int(mod.get("index", -1))
            except (TypeError, ValueError):
                pallet_idx = -1
            raw_err = mod.get("error")
            try:
                if isinstance(raw_err, str):
                    err_idx = int(raw_err.removeprefix("0x")[:2] or "0", 16)
                elif isinstance(raw_err, (list, tuple)) and raw_err:
                    err_idx = int(raw_err[0])
                else:
                    err_idx = int(raw_err or 0)
            except (TypeError, ValueError):
                err_idx = -1
            info = ERRORS.get((pallet_idx, err_idx))
            if info is not None:
                module_name = info.pallet
        else:
            for key in (
                "BadOrigin",
                "CannotLookup",
                "Other",
                "Token",
                "Arithmetic",
                "Transactional",
                "Exhausted",
                "Corruption",
                "Unavailable",
                "RootNotAllowed",
            ):
                if key in error:
                    module_name = key
                    break

        try:
            chain_err = chain_error_from_dispatch(error)
        except (TypeError, ValueError):
            return {
                "module": module_name,
                "name": "UnknownDispatchError",
                "code": None,
                "message": str(error),
                "actionable": None,
            }
        return {
            "module": module_name,
            "name": chain_err.name,
            "code": chain_err.code.value,
            "message": chain_err.message,
            "actionable": chain_err.remediation or chain_err.description,
        }

    if isinstance(error, ChainError):
        module_name = None
        if error.name:
            for info in ERRORS.values():
                if info.name == error.name:
                    module_name = info.pallet
                    break
        return {
            "module": module_name,
            "name": error.name,
            "code": error.code.value if isinstance(error.code, ErrorCode) else str(error.code),
            "message": error.message,
            "actionable": error.description or error.remediation,
        }

    if isinstance(error, Exception):
        return {
            "module": None,
            "name": type(error).__name__,
            "code": ErrorCode.UNKNOWN.value,
            "message": str(error),
            "actionable": "Inspect the error message and localnet logs.",
        }

    return {
        "module": None,
        "name": None,
        "code": ErrorCode.UNKNOWN.value,
        "message": str(error),
        "actionable": "Inspect the error message and localnet logs.",
    }


def _is_retryable_failure(
    result: ExtrinsicResult | None,
    exc: Exception | None,
    decoded: dict[str, Any] | None,
) -> bool:
    name = decoded.get("name") if decoded else None
    if name in RETRYABLE_ERROR_NAMES:
        return True
    if result is not None and result.error is not None and result.error.name in RETRYABLE_ERROR_NAMES:
        return True
    haystack = " ".join(
        part
        for part in (
            decoded.get("message") if decoded else None,
            result.message if result else None,
            str(exc) if exc else None,
        )
        if part
    ).lower()
    return any(fragment in haystack for fragment in _RETRYABLE_MESSAGE_FRAGMENTS)


def _extract_carrier_fee_rao(result: ExtrinsicResult | None) -> int:
    if result is None or not isinstance(result.data, Mapping):
        return 0
    raw = result.data.get("shield_carrier_fee_rao")
    if raw is None:
        return 0
    try:
        return int(raw)
    except (TypeError, ValueError):
        return 0


async def execute_with_retry(
    client: Any,
    intent: Any,
    wallet: Any,
    *,
    max_retries: int = MAX_RETRIES,
    retry_delay_s: float = 0.25,
    reconcile: Callable[[], Awaitable[ExtrinsicResult | None]] | None = None,
    **execute_kwargs: Any,
) -> tuple[ExtrinsicResult, AttemptTelemetry]:
    """Execute an intent with bounded retries (max 8 beyond initial) and telemetry.

    Leaves ``period`` unset when omitted or ``None`` so the SDK uses its
    default era behavior, while rejecting ``period=64`` before execution.
    """
    if execute_kwargs.get("period") == 64:
        raise ValueError("period=64 is forbidden due to Stale nonce")
    if execute_kwargs.get("period") is None:
        execute_kwargs.pop("period", None)

    bounded_retries = max(0, min(max_retries, MAX_RETRIES))
    max_attempts = 1 + bounded_retries
    telemetry = AttemptTelemetry()

    for attempt_idx in range(max_attempts):
        telemetry.attempts = attempt_idx + 1
        telemetry.retry_count = attempt_idx

        result: ExtrinsicResult | None = None
        exc: Exception | None = None
        try:
            result = await client.execute(intent, wallet, **execute_kwargs)
        except Exception as err:  # noqa: BLE001 - classified below
            exc = err

        telemetry.carrier_fee_rao += _extract_carrier_fee_rao(result)

        if result is not None and result.success:
            telemetry.dispatch_error = None
            return result, telemetry

        decoded = decode_dispatch_error(result if result is not None else exc)
        telemetry.dispatch_error = decoded

        if reconcile is not None:
            try:
                reconciled = await reconcile()
            except Exception:  # noqa: BLE001 - best-effort reconcile must preserve AttemptTelemetry
                reconciled = None
            if reconciled is not None and reconciled.success:
                telemetry.dispatch_error = None
                return reconciled, telemetry

        retryable = _is_retryable_failure(result, exc, decoded)
        if not retryable:
            detail = (decoded or {}).get("message") or (str(exc) if exc else "Chain call failed")
            raise ChainOperationError(
                detail,
                telemetry=telemetry,
                dispatch_error=decoded,
            ) from exc

        if attempt_idx + 1 >= max_attempts:
            detail = (decoded or {}).get("message") or "Retry budget exhausted"
            raise ChainOperationError(
                f"Exhausted {bounded_retries} retries: {detail}",
                telemetry=telemetry,
                dispatch_error=decoded,
            ) from exc

        if retry_delay_s > 0:
            await asyncio.sleep(retry_delay_s)

    raise ChainOperationError("Retry loop exited unexpectedly", telemetry=telemetry)


def _parse_tx_block(result: ExtrinsicResult) -> int | None:
    if result.extrinsic_id and "-" in result.extrinsic_id:
        head = result.extrinsic_id.split("-", 1)[0]
        if head.isdigit():
            return int(head)
    if isinstance(result.data, Mapping) and result.data.get("block_number") is not None:
        return int(result.data["block_number"])
    return None


async def register_subnet(
    client: Any,
    wallet: EphemeralWallet,
    *,
    max_retries: int = MAX_RETRIES,
    retry_delay_s: float = 0.25,
) -> tuple[int, ExtrinsicResult, AttemptTelemetry]:
    """Register a new subnet and return ``(netuid, result, telemetry)``."""
    before_netuids = {info.netuid for info in await client.subnets.all()}

    async def reconcile() -> ExtrinsicResult | None:
        after = await client.subnets.all()
        owner_ss58 = wallet.coldkey.ss58_address
        new_matches = [
            info.netuid
            for info in after
            if info.netuid not in before_netuids and getattr(info, "owner", None) == owner_ss58
        ]
        if len(new_matches) == 1:
            return ExtrinsicResult(
                success=True,
                message=f"Reconciled subnet {new_matches[0]} registration.",
                data={"netuid": new_matches[0]},
            )
        return None

    result, telemetry = await execute_with_retry(
        client,
        bt.RegisterSubnet(),
        wallet,
        max_retries=max_retries,
        retry_delay_s=retry_delay_s,
        reconcile=reconcile,
    )
    netuid = result.data.get("netuid") if isinstance(result.data, Mapping) else None
    if netuid is None:
        raise ChainOperationError(
            "RegisterSubnet succeeded without returning netuid",
            telemetry=telemetry,
        )
    return int(netuid), result, telemetry


async def _submit_burned_register_direct(
    client: Any,
    netuid: int,
    target_hotkey: str,
    wallet: EphemeralWallet,
    *,
    max_retries: int = MAX_RETRIES,
    retry_delay_s: float = 0.25,
) -> tuple[ExtrinsicResult, AttemptTelemetry] | None:
    """Submit BurnedRegister directly without MEV Shield on the pinned localnet.

    On the digest-pinned fast-block localnet, BurnedRegister has
    ``mev_shield_required=True`` and the SDK's default 8-block Shield era expires
    before inclusion (0/6 in the 16/12 spike). Submitting the composed call via
    the pinned SDK's internal ``_substrate.submit`` with ``period=128`` succeeds
    deterministically (6/6). Only setup registration bypasses MEV Shield;
    ``SetWeights`` keeps using the public shielded/retry path.

    Returns ``None`` when the client has no ``_substrate`` (test doubles / legacy
    clients), so callers fall back to ``execute_with_retry``.
    """
    substrate = getattr(client, "_substrate", None)
    if substrate is None:
        return None

    intent = bt.BurnedRegister(netuid=netuid, hotkey_ss58=target_hotkey)
    bounded_retries = max(0, min(max_retries, MAX_RETRIES))
    max_attempts = 1 + bounded_retries
    telemetry = AttemptTelemetry()

    for attempt_idx in range(max_attempts):
        telemetry.attempts = attempt_idx + 1
        telemetry.retry_count = attempt_idx
        result: ExtrinsicResult | None = None
        exc: Exception | None = None
        try:
            call = await intent.build(substrate, wallet)
            result = await substrate.submit(
                call,
                wallet.coldkey,
                period=BURNED_REGISTER_SETUP_PERIOD,
                wait_for_inclusion=True,
                wait_for_finalization=True,
            )
        except Exception as err:  # noqa: BLE001 - classified below
            exc = err

        if result is not None and result.success:
            telemetry.dispatch_error = None
            return result, telemetry

        decoded = decode_dispatch_error(result if result is not None else exc)
        telemetry.dispatch_error = decoded
        if not _is_retryable_failure(result, exc, decoded):
            detail = (decoded or {}).get("message") or (
                str(exc) if exc else "BurnedRegister setup failed"
            )
            raise ChainOperationError(
                detail,
                telemetry=telemetry,
                dispatch_error=decoded,
            ) from exc
        if attempt_idx + 1 >= max_attempts:
            detail = (decoded or {}).get("message") or "Retry budget exhausted"
            raise ChainOperationError(
                f"Exhausted {bounded_retries} retries: {detail}",
                telemetry=telemetry,
                dispatch_error=decoded,
            ) from exc
        if retry_delay_s > 0:
            await asyncio.sleep(retry_delay_s)

    raise ChainOperationError("Retry loop exited unexpectedly", telemetry=telemetry)


async def burned_register(
    client: Any,
    netuid: int,
    wallet: EphemeralWallet,
    *,
    hotkey_ss58: str | None = None,
    max_retries: int = MAX_RETRIES,
    retry_delay_s: float = 0.25,
) -> tuple[int, ExtrinsicResult, AttemptTelemetry]:
    """Register a hotkey on ``netuid`` via BurnedRegister and verify its UID.

    Uses the direct unshielded setup helper when the client exposes the pinned
    SDK's ``_substrate`` transport, otherwise falls back to ``execute_with_retry``.
    """
    target_hotkey = hotkey_ss58 or wallet.hotkey.ss58_address

    def _reconciled_result(uid: int) -> ExtrinsicResult:
        return ExtrinsicResult(
            success=True,
            message=f"Reconciled already-registered hotkey at UID {uid} on netuid {netuid}.",
            data={"uid": uid, "netuid": netuid, "reconciled": True},
        )

    existing_uid = await client.neurons.uid(target_hotkey, netuid)
    if existing_uid is not None:
        return int(existing_uid), _reconciled_result(int(existing_uid)), AttemptTelemetry()

    async def reconcile() -> ExtrinsicResult | None:
        uid = await client.neurons.uid(target_hotkey, netuid)
        if uid is not None:
            return _reconciled_result(int(uid))
        return None

    direct = await _submit_burned_register_direct(
        client,
        netuid,
        target_hotkey,
        wallet,
        max_retries=max_retries,
        retry_delay_s=retry_delay_s,
    )
    if direct is not None:
        result, telemetry = direct
    else:
        result, telemetry = await execute_with_retry(
            client,
            bt.BurnedRegister(netuid=netuid, hotkey_ss58=target_hotkey),
            wallet,
            max_retries=max_retries,
            retry_delay_s=retry_delay_s,
            reconcile=reconcile,
        )
    uid = await client.neurons.uid(target_hotkey, netuid)
    if uid is None:
        raise ChainOperationError(
            f"Hotkey {target_hotkey} was not assigned a UID on netuid {netuid}",
            telemetry=telemetry,
        )
    return int(uid), result, telemetry


def _merge_telemetry(total: AttemptTelemetry, other: AttemptTelemetry) -> AttemptTelemetry:
    total.retry_count += other.retry_count
    total.attempts += other.attempts
    total.carrier_fee_rao += other.carrier_fee_rao
    if other.dispatch_error is not None:
        total.dispatch_error = other.dispatch_error
    return total


async def set_hyperparameter(
    client: Any,
    netuid: int,
    name: str,
    value: Any,
    wallet: EphemeralWallet,
    *,
    timeout_s: float = 180.0,
    retry_delay_s: float = 1.0,
    max_retries: int = MAX_RETRIES,
) -> tuple[ExtrinsicResult, AttemptTelemetry]:
    """Set a subnet-owner hyperparameter, retrying window-prohibited admins.

    The pinned runtime rejects admin ops near a tempo boundary with
    ``AdminActionProhibitedDuringWeightsWindow`` (3-32 attempts observed in the
    16/12 spike, ~1s apart) and repeated owner updates with
    ``TxRateLimitExceeded``. Each attempt still passes through the bounded
    MEV Shield retry loop.
    """
    intent = bt.SetHyperparameter(netuid=netuid, name=name, value=value)
    deadline = time.monotonic() + max(0.0, timeout_s)
    telemetry = AttemptTelemetry()

    while True:
        try:
            result, attempt_tel = await execute_with_retry(
                client,
                intent,
                wallet,
                max_retries=max_retries,
                retry_delay_s=min(0.25, retry_delay_s) if retry_delay_s > 0 else 0.0,
            )
        except ChainOperationError as exc:
            if exc.telemetry is not None:
                _merge_telemetry(telemetry, exc.telemetry)
            dispatch_name = (exc.dispatch_error or {}).get("name")
            if dispatch_name in ADMIN_RETRY_ERRORS and time.monotonic() < deadline:
                if retry_delay_s > 0:
                    await asyncio.sleep(retry_delay_s)
                continue
            raise ChainOperationError(
                str(exc),
                telemetry=telemetry,
                dispatch_error=exc.dispatch_error,
            ) from exc

        _merge_telemetry(telemetry, attempt_tel)
        telemetry.dispatch_error = None
        return result, telemetry


async def sudo_root_call(
    client: Any,
    raw_call: Any,
    wallet: EphemeralWallet,
    *,
    timeout_s: float = 180.0,
    retry_delay_s: float = 1.0,
    max_retries: int = MAX_RETRIES,
) -> tuple[ExtrinsicResult, AttemptTelemetry]:
    """Submit a root-signed ``Sudo.sudo`` call (localnet dev root //Alice)."""
    compose = getattr(client, "compose", None)
    submit_call = getattr(client, "submit_call", None)
    if not callable(compose) or not callable(submit_call):
        raise ChainOperationError("Subtensor client does not support root sudo calls")

    inner = await compose(raw_call)
    sudo_call = bt.calls.Sudo.sudo(call=inner)
    deadline = time.monotonic() + max(0.0, timeout_s)
    telemetry = AttemptTelemetry()
    bounded_retries = max(0, min(max_retries, MAX_RETRIES))

    while True:
        result: ExtrinsicResult | None = None
        exc: Exception | None = None
        telemetry.attempts += 1
        try:
            result = await submit_call(
                sudo_call,
                wallet,
                shielded=False,
                period=SUDO_SETUP_PERIOD,
                wait_for_inclusion=True,
                wait_for_finalization=True,
            )
        except Exception as err:  # noqa: BLE001 - classified below
            exc = err

        telemetry.carrier_fee_rao += _extract_carrier_fee_rao(result)
        if result is not None and result.success:
            telemetry.dispatch_error = None
            return result, telemetry

        decoded = decode_dispatch_error(result if result is not None else exc)
        telemetry.dispatch_error = decoded
        dispatch_name = (decoded or {}).get("name")
        retryable = dispatch_name in ADMIN_RETRY_ERRORS or _is_retryable_failure(
            result, exc, decoded
        )
        if retryable and dispatch_name in ADMIN_RETRY_ERRORS:
            if time.monotonic() >= deadline:
                raise ChainOperationError(
                    f"Root sudo call stayed inside weights window until {timeout_s}s deadline",
                    telemetry=telemetry,
                    dispatch_error=decoded,
                ) from exc
            if retry_delay_s > 0:
                await asyncio.sleep(retry_delay_s)
            continue
        if not retryable:
            detail = (decoded or {}).get("message") or (
                str(exc) if exc else "Root sudo call failed"
            )
            raise ChainOperationError(
                detail,
                telemetry=telemetry,
                dispatch_error=decoded,
            ) from exc
        telemetry.retry_count += 1
        if telemetry.retry_count > bounded_retries:
            detail = (decoded or {}).get("message") or "Retry budget exhausted"
            raise ChainOperationError(
                f"Exhausted {bounded_retries} retries: {detail}",
                telemetry=telemetry,
                dispatch_error=decoded,
            ) from exc
        if retry_delay_s > 0:
            await asyncio.sleep(min(0.25, retry_delay_s))


async def read_validator_weights_row(
    client: Any,
    netuid: int,
    validator_uid: int,
    *,
    block: int | None = None,
) -> dict[int, float]:
    """Read a validator's finalized weight row at ``block`` (or head finalized block)."""
    if block is None:
        block = int(await client.finalized_block())
    try:
        snapshot = await client.at(int(block))
        matrix = await snapshot.weights.weights(netuid)
    except Exception:  # noqa: BLE001 - best effort stale-row snapshot
        return {}
    row = matrix.get(int(validator_uid)) if isinstance(matrix, Mapping) else None
    if not row:
        return {}
    return {int(k): float(v) for k, v in row.items()}


async def swap_hotkey(
    client: Any,
    netuid: int,
    wallet: EphemeralWallet,
    new_hotkey_ss58: str,
    *,
    max_retries: int = MAX_RETRIES,
    retry_delay_s: float = 0.25,
) -> tuple[ExtrinsicResult, AttemptTelemetry]:
    """Swap a neuron's hotkey on ``netuid`` (used by the #3368 regression spike)."""
    intent = bt.SwapHotkey(
        netuid=netuid,
        hotkey_ss58=wallet.hotkey.ss58_address,
        new_hotkey_ss58=new_hotkey_ss58,
    )
    return await execute_with_retry(
        client,
        intent,
        wallet,
        max_retries=max_retries,
        retry_delay_s=retry_delay_s,
    )


async def read_weights_version(client: Any, netuid: int) -> int | None:
    """Read the subnet's required ``weights_version`` hyperparameter."""
    raw: Any = None
    query = getattr(client, "query", None)
    if callable(query):
        try:
            raw = await query(("SubtensorModule", "WeightsVersionKey"), [netuid])
        except Exception:  # noqa: BLE001 - fall back to typed reads
            raw = None
    if raw is None:
        params = getattr(client, "hyperparameters", None)
        reader = getattr(params, "weights_version", None)
        if callable(reader):
            try:
                raw = await reader(netuid)
            except Exception:  # noqa: BLE001 - best effort
                raw = None
    if isinstance(raw, Mapping) and "value" in raw:
        raw = raw["value"]
    if raw is None:
        return None
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


async def read_uid_hotkey_map(
    client: Any,
    netuid: int,
    *,
    block: int | None = None,
) -> dict[int, str]:
    """Return ``{uid: hotkey_ss58}`` for a subnet at ``block`` (or head)."""
    source: Any = client
    if block is not None:
        at = getattr(client, "at", None)
        if callable(at):
            try:
                snapshot = await at(int(block))
                if getattr(snapshot, "neurons", None) is not None:
                    source = snapshot
            except Exception:  # noqa: BLE001 - fall back to head read
                source = client
    neurons = getattr(source, "neurons", None)
    reader = getattr(neurons, "neurons", None)
    if callable(reader):
        records = await reader(netuid)
    else:
        read = getattr(source, "read", None)
        if not callable(read):
            return {}
        records = await read("neurons", netuid=netuid)
    mapping: dict[int, str] = {}
    for record in records or []:
        if isinstance(record, Mapping):
            uid = record.get("uid")
            hotkey = record.get("hotkey")
        else:
            uid = getattr(record, "uid", None)
            hotkey = getattr(record, "hotkey", None)
        if uid is not None and hotkey:
            mapping[int(uid)] = str(hotkey)
    return mapping


async def start_call(
    client: Any,
    netuid: int,
    wallet: EphemeralWallet,
    *,
    max_retries: int = MAX_RETRIES,
    retry_delay_s: float = 0.25,
) -> tuple[ExtrinsicResult, AttemptTelemetry]:
    """Activate the subnet with StartCall, reconciling state on retryable errors."""

    async def reconcile() -> ExtrinsicResult | None:
        state = await client.subnets.state(netuid)
        if state is not None and getattr(state, "value", state) == "started":
            return ExtrinsicResult(
                success=True,
                message=f"Reconciled subnet {netuid} active state.",
            )
        return None

    return await execute_with_retry(
        client,
        bt.StartCall(netuid=netuid),
        wallet,
        max_retries=max_retries,
        retry_delay_s=retry_delay_s,
        reconcile=reconcile,
    )


async def wait_for_weights_window(
    client: Any,
    netuid: int,
    *,
    min_block: int = MIN_WEIGHTS_BLOCK,
    last_update_block: int | None = None,
    validator_uid: int | None = None,
    timeout_s: float = 90.0,
    poll_interval_s: float = 0.25,
) -> int:
    """Wait until block >= min_block (100) and any weights_rate_limit has elapsed."""
    target_block = min_block
    rate_limit: int | None = None
    if last_update_block is not None or validator_uid is not None:
        rate_limit = int(await client.hyperparameters.weights_rate_limit(netuid))
        if last_update_block is not None:
            target_block = max(target_block, last_update_block + rate_limit)

    deadline = time.monotonic() + timeout_s
    while True:
        current = int(await client.block())
        age: int | None = None
        if current >= target_block:
            if validator_uid is None:
                return current
            raw_age = await client.epochs.blocks_since_last_update(netuid, validator_uid)
            age = int(raw_age) if raw_age is not None else None
            if age is not None and age >= rate_limit:
                return current
        if time.monotonic() >= deadline:
            if validator_uid is not None and current >= target_block:
                raise ChainOperationError(
                    f"Validator uid {validator_uid} on netuid {netuid} did not satisfy "
                    f"weights_rate_limit={rate_limit} within {timeout_s}s "
                    f"(current block {current}, blocks_since_last_update={age})"
                )
            raise ChainOperationError(
                f"Chain did not reach weights-eligible block {target_block} within {timeout_s}s "
                f"(current block {current})"
            )
        await asyncio.sleep(poll_interval_s)


async def submit_weights(
    client: Any,
    netuid: int,
    validator_uid: int,
    wallet: EphemeralWallet,
    uids: Sequence[int],
    weights: Sequence[float],
    *,
    version_key: int = 0,
    raw_u16: bool = False,
    max_retries: int = MAX_RETRIES,
    retry_delay_s: float = 0.25,
) -> tuple[WeightSubmission, ExtrinsicResult, AttemptTelemetry]:
    """Submit validator weights and return correlation metadata and telemetry."""
    intent = bt.SetWeights(
        netuid=netuid,
        uids=list(uids),
        weights=list(weights),
        version_key=int(version_key),
        raw_u16=bool(raw_u16),
    )

    async def reconcile() -> ExtrinsicResult | None:
        commits = await client.weights.timelocked_weight_commits(netuid)
        validator_hotkey = wallet.hotkey.ss58_address
        for entries in commits.values():
            for entry in entries:
                if entry.get("hotkey") == validator_hotkey:
                    return ExtrinsicResult(
                        success=True,
                        message="Reconciled pending timelocked weight commit.",
                        data={
                            "reveal_round": entry.get("reveal_round"),
                            "block_number": entry.get("commit_block"),
                            "reconciled": True,
                        },
                    )
        return None

    result, telemetry = await execute_with_retry(
        client,
        intent,
        wallet,
        max_retries=max_retries,
        retry_delay_s=retry_delay_s,
        reconcile=reconcile,
    )

    tx_block = _parse_tx_block(result)
    if tx_block is None:
        tx_block = int(await client.block())

    extrinsic_id = result.extrinsic_id
    reconciled = bool(result.data.get("reconciled")) if isinstance(result.data, Mapping) else False
    reveal_round_raw = (
        result.data.get("reveal_round") if isinstance(result.data, Mapping) else None
    )
    reveal_round = int(reveal_round_raw) if reveal_round_raw is not None else None

    submission = WeightSubmission(
        netuid=netuid,
        validator_uid=validator_uid,
        extrinsic_id=extrinsic_id,
        tx_block=tx_block,
        reveal_round=reveal_round,
        reconciled=reconciled,
    )
    return submission, result, telemetry


def _same_weight_row(
    left: Mapping[int, float],
    right: Mapping[int, float],
    *,
    tolerance: float = WEIGHT_TOLERANCE,
) -> bool:
    left_norm = {int(k): float(v) for k, v in left.items()}
    right_norm = {int(k): float(v) for k, v in right.items()}
    if set(left_norm) != set(right_norm):
        return False
    return all(abs(left_norm[k] - right_norm[k]) <= tolerance for k in left_norm)


async def poll_finalized_weights(
    client: Any,
    netuid: int,
    validator_uid: int,
    *,
    tx_block: int,
    timeout_s: float = 90.0,
    poll_interval_s: float = 0.5,
    empty_grace_s: float = 15.0,
    previous_row: Mapping[int, float] | None = None,
    tolerance: float = WEIGHT_TOLERANCE,
) -> tuple[int, dict[int, float]]:
    """Poll finalized snapshots via ``await client.at(int(block))`` until weights reveal.

    When ``previous_row`` is provided, a row identical to it is treated as the
    stale pre-submission row and polling continues until a new row appears (or
    the empty-grace window expires and ``{}`` is returned).
    """
    deadline = time.monotonic() + timeout_s
    last_checked: int | None = None
    first_finalized_at: float | None = None

    while True:
        finalized = int(await client.finalized_block())
        if finalized >= int(tx_block):
            if first_finalized_at is None:
                first_finalized_at = time.monotonic()
            start_block = int(tx_block) if last_checked is None else last_checked + 1
            for block_num in range(start_block, finalized + 1):
                snapshot = await client.at(int(block_num))
                weights_matrix = await snapshot.weights.weights(netuid)
                last_checked = int(block_num)
                row = weights_matrix.get(int(validator_uid))
                if row:
                    normalized = {int(k): float(v) for k, v in row.items()}
                    if previous_row is not None and _same_weight_row(
                        normalized, previous_row, tolerance=tolerance
                    ):
                        continue
                    return int(block_num), normalized
            if (
                last_checked is not None
                and last_checked >= int(tx_block)
                and empty_grace_s >= 0
                and (time.monotonic() - first_finalized_at) >= empty_grace_s
            ):
                return int(last_checked), {}

        if time.monotonic() >= deadline:
            raise ChainOperationError(
                f"Finalized weights for validator UID {validator_uid} on netuid {netuid} "
                f"did not reveal within {timeout_s}s (tx_block={tx_block}, last_checked={last_checked})"
            )
        await asyncio.sleep(poll_interval_s)


def verify_weights_match(
    observed: Mapping[int, float],
    expected: Mapping[int, float],
    *,
    tolerance: float = WEIGHT_TOLERANCE,
) -> dict[str, Any]:
    """Verify u16-quantized weights against expected fractions within tolerance."""
    extra_uids = set(observed.keys()) - set(expected.keys())
    if extra_uids:
        raise WeightVerificationError(
            f"Observed UIDs {sorted(observed.keys())} do not match expected {sorted(expected.keys())}"
        )
    missing_nonzero = [
        uid for uid, exp_val in expected.items() if uid not in observed and float(exp_val) > tolerance
    ]
    if missing_nonzero:
        raise WeightVerificationError(
            f"Observed UIDs {sorted(observed.keys())} do not match expected {sorted(expected.keys())}"
        )
    deltas: dict[int, float] = {}
    for uid, exp_val in expected.items():
        # Subtensor omits zero-valued UIDs from finalized weight rows.
        obs_val = float(observed.get(uid, 0.0))
        delta = abs(obs_val - float(exp_val))
        deltas[uid] = delta
        if delta > tolerance:
            raise WeightVerificationError(
                f"Weight mismatch for UID {uid}: observed={obs_val}, expected={exp_val}, "
                f"delta={delta} > tolerance={tolerance}"
            )
    return {
        "ok": True,
        "tolerance": tolerance,
        "max_delta": max(deltas.values(), default=0.0),
    }


def correlate_weight_evidence(
    submission: WeightSubmission,
    *,
    finalized_block: int,
    observed_weights: Mapping[int, float],
    expected_weights: Mapping[int, float],
    tolerance: float = WEIGHT_TOLERANCE,
) -> dict[str, Any]:
    """Validate that finalized on-chain weights correlate with the current submission."""
    if not submission.extrinsic_id and not submission.reconciled:
        raise ChainOperationError("Missing extrinsic_id for weight correlation")
    if int(finalized_block) < int(submission.tx_block):
        raise ChainOperationError(
            f"Stale or invalid finality evidence: finalized_block={finalized_block} < "
            f"tx_block={submission.tx_block}"
        )
    verification = verify_weights_match(observed_weights, expected_weights, tolerance=tolerance)
    return {
        "extrinsic_id": submission.extrinsic_id,
        "tx_block": int(submission.tx_block),
        "finalized_block": int(finalized_block),
        "reveal_round": submission.reveal_round,
        "validator_uid": int(submission.validator_uid),
        "verification": verification,
    }
