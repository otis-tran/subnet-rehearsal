"""Compatibility boundary for private/pinned Bittensor SDK APIs.

All direct access to the pinned SDK's internal raw transport and error-dispatch
metadata lives here so SDK upgrades only need to touch this module.
"""

from __future__ import annotations

import importlib
import re
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from bittensor.result import (
    ERRORS,
    ChainError,
    ErrorCode,
    ExtrinsicResult,
    chain_error_from_dispatch,
)
from bittensor.wallets import Keypair

TESTED_SDK_VERSION = "11.3.11"
PINNED_IMAGE_DIGEST = (
    "ghcr.io/raofoundation/subtensor-localnet@"
    "sha256:6199daa887c28a3fcbc6524ba4e34a714ab9c0c9e181d1da90eca97c2f27cd9e"
)
BURNED_REGISTER_SETUP_PERIOD = 128
SUDO_SETUP_PERIOD = 128
_IMAGE_DIGEST_RE = re.compile(r"image:\s*([^\s'\"#]+@sha256:[0-9a-f]{64})")


class SdkCompatError(ValueError):
    """Raised when the pinned SDK or localnet image violates compatibility assumptions."""


def has_raw_transport(client: Any) -> bool:
    """Return whether the client exposes the pinned SDK's internal raw transport."""
    return getattr(client, "_substrate", None) is not None


async def submit_unshielded_intent(
    client: Any,
    intent: Any,
    wallet: Any,
    *,
    period: int = BURNED_REGISTER_SETUP_PERIOD,
) -> ExtrinsicResult | None:
    """Build and submit an intent directly without MEV Shield.

    Returns ``None`` when the client has no internal raw transport (test doubles
    or legacy clients), letting callers fall back to the public retry path.
    """
    substrate = getattr(client, "_substrate", None)
    if substrate is None:
        return None
    call = await intent.build(substrate, wallet)
    return await substrate.submit(
        call,
        wallet.coldkey,
        period=period,
        wait_for_inclusion=True,
        wait_for_finalization=True,
    )


def probe_sdk_compat(
    *,
    root: Path,
    import_module: Callable[[str], Any] | None = None,
) -> dict[str, Any]:
    """Read SDK symbols and pinned localnet digest without Docker or network access."""
    loader = import_module or importlib.import_module
    try:
        module = loader("bittensor")
    except Exception as exc:
        raise SdkCompatError(f"Failed to import bittensor: {exc}") from exc
    missing = [
        name
        for name in ("SetWeights", "SetHyperparameter", "Subtensor")
        if not hasattr(module, name)
    ]
    if missing:
        raise SdkCompatError(
            f"bittensor is missing SDK compatibility symbols: {', '.join(missing)}"
        )
    version = getattr(module, "__version__", None)
    compose_file = root / "docker-compose.yml"
    digest = None
    if compose_file.is_file():
        match = _IMAGE_DIGEST_RE.search(compose_file.read_text(encoding="utf-8"))
        if match:
            digest = match.group(1)
    if not digest:
        raise SdkCompatError(
            "docker-compose.yml must pin subtensor-localnet by sha256 digest"
        )
    payload = {
        "sdk_version": version,
        "version_key_supported": True,
        "commit_reveal_supported": True,
        "mev_shield_setup_policy": (
            "BurnedRegister setup submits directly without MEV Shield on fast blocks; "
            "SetWeights stays on the public shielded path with bounded retries"
        ),
        "pinned_image_digest": digest,
        "digest_matches_tested": digest == PINNED_IMAGE_DIGEST,
    }
    if digest != PINNED_IMAGE_DIGEST:
        payload["warning"] = (
            f"Image digest drifted from the tested pin {PINNED_IMAGE_DIGEST}; "
            "verify runtime behavior before treating results as comparable."
        )
    return payload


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
