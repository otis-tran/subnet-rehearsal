"""CLI for a disposable Subtensor localnet rehearsal."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import importlib
import ipaddress
import json
import platform
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from urllib.parse import urlparse
from urllib.request import ProxyHandler, Request, build_opener

import bittensor as bt

from subnet_rehearsal import audit as audit_mod
from subnet_rehearsal import chain, miners, scenarios
from subnet_rehearsal import compare as compare_mod
from subnet_rehearsal import config as config_mod
from subnet_rehearsal import diagnostics as diagnostics_mod
from subnet_rehearsal import evidence as evidence_mod
from subnet_rehearsal import init as init_mod
from subnet_rehearsal import render as render_mod
from subnet_rehearsal import report as report_mod
from subnet_rehearsal import validator as validator_mod
from subnet_rehearsal.adapter import LATENCY_BUDGET_MS, load_adapter
from subnet_rehearsal.validator import Validator, targets_from_miners

GIB = 1024**3
MIN_DISK = 5 * GIB
MIN_RAM = 4 * GIB
MIN_PYTHON = (3, 12)
MAX_PYTHON_EXCLUSIVE = (3, 14)
REQUIRED_SDK_VERSION = "11.3.11"
PINNED_SUBTENSOR_IMAGE = (
    "ghcr.io/raofoundation/subtensor-localnet@"
    "sha256:6199daa887c28a3fcbc6524ba4e34a714ab9c0c9e181d1da90eca97c2f27cd9e"
)
_IMAGE_DIGEST_RE = re.compile(r"image:\s*([^\s'\"#]+@sha256:[0-9a-f]{64})")
RPC_HOST = "127.0.0.1"
RPC_PORT = 9944
RPC_URL = f"http://{RPC_HOST}:{RPC_PORT}"
WS_URL = f"ws://{RPC_HOST}:{RPC_PORT}"
RPC = build_opener(ProxyHandler({}))
SCENARIOS = tuple(scenarios.SCENARIOS.keys())

_MEM_UNIT_MULTIPLIERS = {
    "b": 1,
    "k": 1000,
    "kb": 1000,
    "kib": 1024,
    "m": 1000**2,
    "mb": 1000**2,
    "mib": 1024**2,
    "g": 1000**3,
    "gb": 1000**3,
    "gib": 1024**3,
    "t": 1000**4,
    "tb": 1000**4,
    "tib": 1024**4,
}
_MEM_USAGE_PATTERN = re.compile(r"^\s*([0-9]+(?:\.[0-9]+)?)\s*([a-zA-Z]+)?")


class RehearsalError(Exception):
    """An operational failure that prevents a scenario verdict."""


def command(*args, timeout=15):
    try:
        result = subprocess.run(
            args, capture_output=True, text=True, timeout=timeout, check=True
        )
    except FileNotFoundError as exc:
        raise RehearsalError(f"{args[0]} executable not found") from exc
    except subprocess.TimeoutExpired as exc:
        raise RehearsalError(f"{' '.join(args)} timed out after {timeout}s") from exc
    except subprocess.CalledProcessError as exc:
        detail = exc.stderr.strip() or exc.stdout.strip() or f"exit {exc.returncode}"
        raise RehearsalError(detail) from exc
    return result.stdout.strip()


def validate_platform(os_name, architecture):
    if os_name not in {"Linux", "Darwin"} or architecture not in {
        "x86_64",
        "amd64",
        "arm64",
        "aarch64",
    }:
        raise RehearsalError("Use an x86-64 or ARM64 Linux or macOS host")


def _is_loopback_host(host):
    if not host:
        return False
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def check_port_preflight(root):
    """Verify loopback-only endpoint/compose config and that RPC_PORT is free."""
    for url in (RPC_URL, WS_URL):
        parsed = urlparse(url)
        if not _is_loopback_host(parsed.hostname) or parsed.port != RPC_PORT:
            raise RehearsalError(f"RPC endpoint must target loopback port {RPC_PORT}: {url}")

    compose_file = root / "docker-compose.yml"
    if compose_file.is_file():
        for raw_line in compose_file.read_text(encoding="utf-8").splitlines():
            line = raw_line.split("#", 1)[0].strip()
            if str(RPC_PORT) in line and line.startswith("-"):
                mapping = line.lstrip("- ").strip().strip("\"'")
                if mapping not in {
                    f"127.0.0.1:{RPC_PORT}:{RPC_PORT}",
                    f"localhost:{RPC_PORT}:{RPC_PORT}",
                    f"[::1]:{RPC_PORT}:{RPC_PORT}",
                }:
                    raise RehearsalError(
                        f"docker-compose.yml must bind port {RPC_PORT} to loopback only"
                    )

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind((RPC_HOST, RPC_PORT))
        except OSError as exc:
            raise RehearsalError(
                f"Port {RPC_PORT} on {RPC_HOST} is unavailable: {exc}"
            ) from exc
    return {"host": RPC_HOST, "port": RPC_PORT, "loopback": True}


def doctor(root):
    checks = {}

    def check(name, probe):
        try:
            checks[name] = {"ok": True, **probe()}
        except (OSError, ValueError, RehearsalError) as exc:
            checks[name] = {"ok": False, "error": str(exc)}

    os_name, arch = platform.system(), platform.machine()
    checks["platform"] = {"os": os_name, "architecture": arch, "ok": True}
    try:
        validate_platform(os_name, arch)
    except RehearsalError as exc:
        checks["platform"].update(ok=False, error=str(exc))

    def docker():
        server_os, server_arch, ram = command(
            "docker", "info", "--format", "{{.OSType}} {{.Architecture}} {{.MemTotal}}"
        ).split()
        if server_os != "linux":
            raise RehearsalError("Docker must run Linux containers")
        validate_platform("Linux", server_arch)
        return {"os": server_os, "architecture": server_arch, "ram_bytes": int(ram)}

    check("docker", docker)
    check("compose", lambda: {"version": command("docker", "compose", "version", "--short")})

    def resources(field, value, minimum):
        item = {
            "ok": value is not None and value >= minimum,
            field: value,
            "minimum_bytes": minimum,
        }
        if value is None:
            item["error"] = "Docker daemon memory unavailable"
        elif not item["ok"]:
            item["error"] = f"Requires at least {minimum // GIB} GiB"
        return item

    check("disk", lambda: resources("free_bytes", shutil.disk_usage(root).free, MIN_DISK))
    checks["ram"] = resources("total_bytes", checks["docker"].get("ram_bytes"), MIN_RAM)

    def check_python():
        version = ".".join(str(part) for part in sys.version_info[:3])
        if not (MIN_PYTHON <= sys.version_info[:2] < MAX_PYTHON_EXCLUSIVE):
            raise RehearsalError(
                f"Python {version} is unsupported; requires >=3.12,<3.14"
            )
        return {"version": version}

    def check_sdk():
        try:
            bt = importlib.import_module("bittensor")
        except Exception as exc:
            raise RehearsalError(f"Failed to import bittensor: {exc}") from exc
        version = getattr(bt, "__version__", None)
        if version != REQUIRED_SDK_VERSION:
            raise RehearsalError(
                f"bittensor {version or 'unknown'} is unsupported; requires =={REQUIRED_SDK_VERSION}"
            )
        if not hasattr(bt, "Subtensor"):
            raise RehearsalError("bittensor.Subtensor is unavailable")
        return {"name": "bittensor", "version": version}

    check("python", check_python)
    check("sdk", check_sdk)

    def check_compat():
        try:
            module = importlib.import_module("bittensor")
        except Exception as exc:
            raise RehearsalError(f"Failed to import bittensor: {exc}") from exc
        missing = [
            name
            for name in ("SetWeights", "SetHyperparameter", "Subtensor")
            if not hasattr(module, name)
        ]
        if missing:
            raise RehearsalError(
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
            raise RehearsalError(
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
            "digest_matches_tested": digest == PINNED_SUBTENSOR_IMAGE,
        }
        if digest != PINNED_SUBTENSOR_IMAGE:
            payload["warning"] = (
                f"Image digest drifted from the tested pin {PINNED_SUBTENSOR_IMAGE}; "
                "verify runtime behavior before treating results as comparable."
            )
        return payload

    check("sdk_localnet_compat", check_compat)
    check("port", lambda: check_port_preflight(root))

    ok = all(item["ok"] for item in checks.values())
    result = {"status": "pass" if ok else "error", "exit_code": 0 if ok else 2, "checks": checks}
    if not ok:
        result["retryable"] = True
    return result


def compose_project_name(root):
    project = hashlib.sha256(str(Path(root).resolve()).encode()).hexdigest()[:12]
    return f"sr-{project}"


def compose(root, *args, timeout=30):
    config = root / "docker-compose.yml"
    if not config.is_file():
        raise RehearsalError("Run this command from the SubnetRehearsal checkout")
    return command(
        "docker",
        "compose",
        "--project-name",
        compose_project_name(root),
        "--file",
        str(config),
        *args,
        timeout=timeout,
    )


@contextmanager
def checkout_lock(root):
    validate_platform(platform.system(), platform.machine())
    if not (root / "docker-compose.yml").is_file():
        raise RehearsalError("Run this command from the SubnetRehearsal checkout")

    import fcntl

    with (root / ".sr.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RehearsalError("A run or reset is already active in this checkout") from exc
        yield


def block_number():
    request = Request(
        RPC_URL,
        data=b'{"jsonrpc":"2.0","id":1,"method":"chain_getHeader","params":[]}',
        headers={"Content-Type": "application/json"},
    )
    try:
        with RPC.open(request, timeout=2) as response:
            return int(json.load(response)["result"]["number"], 16)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise RehearsalError(f"Subtensor header RPC failed: {exc}") from exc


def wait_for_chain():
    deadline = time.monotonic() + 90
    previous = None
    while True:
        try:
            height = block_number()
            if previous is not None and height > previous:
                return
            previous = height
            detail = f"block height is {height}"
        except RehearsalError as exc:
            detail = str(exc)
        if time.monotonic() >= deadline:
            raise RehearsalError(f"Localnet did not produce blocks within 90s: {detail}")
        time.sleep(0.5)


def write_report(root, report):
    return report_mod.write_report(root, report)


def _parse_mem_usage_bytes(raw: str) -> int | None:
    head = raw.split("/", 1)[0].strip()
    match = _MEM_USAGE_PATTERN.match(head)
    if not match:
        return None
    value = float(match.group(1))
    unit = (match.group(2) or "b").lower()
    multiplier = _MEM_UNIT_MULTIPLIERS.get(unit)
    if multiplier is None:
        return None
    return int(value * multiplier)


class _ContainerRamMonitor:
    """Measure peak container RAM via cgroup memory.peak or docker stats polling."""

    def __init__(self, root: Path, poll_interval_s: float = 1.0) -> None:
        self._root = root
        self._poll_interval_s = poll_interval_s
        self._container_id: str | None = None
        self._peak_stats_bytes: int | None = None
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        try:
            cid = compose(self._root, "ps", "-q", "subtensor", timeout=10).strip()
        except RehearsalError:
            cid = ""
        if not cid:
            return
        self._container_id = cid.splitlines()[0].strip()
        self._sample_stats()
        self._thread = threading.Thread(
            target=self._poll_loop, name="sr-ram-monitor", daemon=True
        )
        self._thread.start()

    def _sample_stats(self) -> None:
        if not self._container_id:
            return
        try:
            out = command(
                "docker",
                "stats",
                "--no-stream",
                "--format",
                "{{.MemUsage}}",
                self._container_id,
                timeout=5,
            )
            parsed = _parse_mem_usage_bytes(out)
            if parsed is not None and (
                self._peak_stats_bytes is None or parsed > self._peak_stats_bytes
            ):
                self._peak_stats_bytes = parsed
        except RehearsalError:
            return

    def _poll_loop(self) -> None:
        while not self._stop_event.wait(self._poll_interval_s):
            self._sample_stats()

    def _read_cgroup_peak(self) -> tuple[int, str] | None:
        if not self._container_id:
            return None
        for path, label in (
            ("/sys/fs/cgroup/memory.peak", "cgroup:memory.peak"),
            ("/sys/fs/cgroup/memory/memory.max_usage_in_bytes", "cgroup:memory.max_usage_in_bytes"),
        ):
            try:
                raw = command("docker", "exec", self._container_id, "cat", path, timeout=5)
                val = int(raw.strip())
                if val > 0:
                    return val, label
            except (RehearsalError, ValueError):
                continue
        return None

    def stop_and_measure(self) -> tuple[int | None, str]:
        self._stop_event.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=2.0)
        cgroup = self._read_cgroup_peak()
        if cgroup is not None:
            return cgroup
        if self._peak_stats_bytes is not None:
            return self._peak_stats_bytes, "docker_stats_poll"
        return None, "unavailable"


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


async def _execute_rehearsal(
    scenario_spec: scenarios.ScenarioSpec,
    report_data: dict[str, Any],
    *,
    validator_factory: Any = Validator,
    version_key_override: int | None = None,
    commit_reveal_override: bool | None = None,
    map_hotkeys: bool = False,
) -> dict[str, Any]:
    telemetry = chain.AttemptTelemetry()
    signers = chain.create_ephemeral_dev_signers(namespace=report_data.get("run_id"))

    def _record_telemetry(tel: chain.AttemptTelemetry) -> None:
        nonlocal telemetry
        telemetry = telemetry.merge(tel)
        report_data.update(telemetry.to_dict())

    try:
        report_data["stage"] = "connect_subtensor"
        async with chain.connect_subtensor(WS_URL) as client:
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


def run(
    root,
    scenario,
    *,
    validator_factory=Validator,
    version_key: int | None = None,
    commit_reveal: bool | None = None,
    map_hotkeys: bool = False,
):
    run_id = uuid.uuid4().hex[:12]
    report_data: dict[str, Any] = {
        "schema_version": report_mod.SCHEMA_VERSION,
        "run_id": run_id,
        "scenario": scenario,
        "stage": "preflight",
        "retry_count": 0,
        "attempts": 0,
        "carrier_fee_rao": 0,
        "dispatch_error": None,
    }
    run_start = time.monotonic()
    ram_monitor: _ContainerRamMonitor | None = None

    try:
        with checkout_lock(root):
            try:
                scenario_spec = scenarios.get_scenario(scenario)
                check_port_preflight(root)
                report_data["stage"] = "start_chain"
                compose(root, "up", "--detach", "subtensor", timeout=300)
                report_data["stage"] = "wait_for_chain"
                wait_for_chain()
                ram_monitor = _ContainerRamMonitor(root)
                ram_monitor.start()
                asyncio.run(
                    _execute_rehearsal(
                        scenario_spec,
                        report_data,
                        validator_factory=validator_factory,
                        version_key_override=version_key,
                        commit_reveal_override=commit_reveal,
                        map_hotkeys=map_hotkeys,
                    )
                )
            except (scenarios.ScenarioAssertionError, chain.WeightVerificationError) as exc:
                report_data.update(
                    status="fail",
                    exit_code=1,
                    error=report_mod.redact_text(str(exc)),
                )
            except Exception as exc:  # noqa: BLE001 - all operational errors must emit JSON exit 2
                report_data.update(
                    status="error",
                    exit_code=2,
                    error=report_mod.redact_text(str(exc)),
                )
            except KeyboardInterrupt:
                report_data.update(
                    status="error",
                    exit_code=2,
                    error="Run interrupted",
                )
            finally:
                if ram_monitor is not None:
                    peak_bytes, peak_method = ram_monitor.stop_and_measure()
                    report_data["peak_ram_bytes"] = peak_bytes
                    report_data["peak_ram_method"] = peak_method
                try:
                    compose(root, "down", "--volumes", "--remove-orphans")
                except (OSError, RehearsalError) as exc:
                    report_data.update(
                        status="error",
                        exit_code=2,
                        cleanup_error=report_mod.redact_text(str(exc)),
                    )
                report_data["duration_ms"] = round((time.monotonic() - run_start) * 1000, 3)
                diags = diagnostics_mod.diagnose_report(report_data)
                report_data["diagnostics"] = diags
                if report_data.get("status") != "pass":
                    report_data["retryable"] = diagnostics_mod.is_retryable(
                        diags,
                        status=report_data.get("status"),
                        cleanup_error=report_data.get("cleanup_error"),
                    )
                if report_data.get("_offline_status") in {"pass", "fail"}:
                    local_status = (
                        "pass"
                        if report_data.get("status") == "pass"
                        else "fail"
                        if report_data.get("status") == "fail"
                        else "error"
                    )
                    offline_status = report_data["_offline_status"]
                    report_data["divergence_summary"] = {
                        "scenario": scenario,
                        "offline_source": (
                            "mock scoring check (adapter.score vs expected_weights, no chain)"
                        ),
                        "offline_status": offline_status,
                        "localnet_status": local_status,
                        "divergent": offline_status == "pass" and local_status == "fail",
                        "expected_weights": report_data.get("expected_weights", {}),
                        "observed_weights": report_data.get("observed_weights", {}),
                        "diagnostic_code": diags[0]["code"] if diags else None,
                    }
                sanitized_pre = report_mod.serialize_report(report_data)
                report_data["evidence_manifest"] = evidence_mod.build_evidence_manifest(
                    root, sanitized_pre, sdk_version=REQUIRED_SDK_VERSION
                )
                sanitized = write_report(root, report_data)
                sanitized["report"] = "report.json"
            return sanitized
    except Exception as exc:  # noqa: BLE001 - lock/setup errors must emit JSON exit 2
        report_data["duration_ms"] = round((time.monotonic() - run_start) * 1000, 3)
        report_data.update(
            status="error",
            exit_code=2,
            error=report_mod.redact_text(str(exc)),
        )
        diags = diagnostics_mod.diagnose_report(report_data)
        report_data["diagnostics"] = diags
        report_data["retryable"] = diagnostics_mod.is_retryable(
            diags,
            status="error",
            cleanup_error=report_data.get("cleanup_error"),
        )
        return report_mod.serialize_report(report_data)


def reset(root):
    with checkout_lock(root):
        compose(root, "down", "--volumes", "--remove-orphans")
        (root / "report.json").unlink(missing_ok=True)
        for stale_tmp in root.glob(".report-*.tmp"):
            stale_tmp.unlink(missing_ok=True)
    return {"status": "pass", "exit_code": 0}


def main(argv=None):
    parser = argparse.ArgumentParser(prog="sr", description=__doc__)
    subparsers = parser.add_subparsers(dest="action", required=True)
    subparsers.add_parser("doctor", help="Check local prerequisites")
    run_parser = subparsers.add_parser("run", help="Run a scenario and write report.json")
    run_parser.add_argument("scenario", choices=SCENARIOS)
    run_parser.add_argument(
        "--adapter",
        default="http-latency",
        help="Adapter alias (http-latency, challenge-quality) or '<module_or_file.py>:<Class>'",
    )
    run_parser.add_argument(
        "--version-key",
        type=int,
        default=None,
        help="Override the submitted weights version_key (e.g. stale-version pass pair)",
    )
    run_parser.add_argument(
        "--commit-reveal",
        choices=["on", "off"],
        default=None,
        help="Override commit_reveal_weights_enabled hyperparameter for the run",
    )
    run_parser.add_argument(
        "--map-hotkeys",
        action="store_true",
        help="For uid-reuse: map score-time hotkeys to current UIDs instead of cached UIDs",
    )
    init_parser = subparsers.add_parser(
        "init", help="Scaffold adapter, config, and test in a directory without overwriting"
    )
    init_parser.add_argument(
        "--dir", dest="target_dir", default=".", help="Target directory (default: current)"
    )
    subparsers.add_parser("reset", help="Remove localnet containers, volumes and report")
    report_parser = subparsers.add_parser("report", help="Render report.json to HTML or Markdown")
    report_parser.add_argument("--input", default="report.json", help="Input JSON report path")
    report_parser.add_argument("--html", dest="html_out", help="Output self-contained HTML path")
    report_parser.add_argument("--markdown", dest="md_out", help="Output Markdown summary path")
    report_parser.add_argument(
        "--baseline",
        dest="baseline_path",
        help="Optional baseline report.json to compute and embed sr compare diff",
    )
    report_parser.add_argument(
        "--compare",
        dest="compare_path",
        help="Optional pre-computed sr compare JSON diff to embed",
    )
    audit_parser = subparsers.add_parser(
        "audit", help="Run fast offline adversarial suite (no Docker required)"
    )
    audit_parser.add_argument(
        "--adapter",
        default=None,
        help="Adapter alias (http-latency, challenge-quality) or '<module_or_file.py>:<Class>'",
    )
    audit_parser.add_argument("--config", dest="config_path", help="Path to rehearsal.toml")
    audit_parser.add_argument(
        "--checks",
        help="Comma-separated subset of audit checks to run",
    )
    audit_parser.add_argument(
        "--strict-sybil",
        action="store_true",
        help="Fail (exit 1) when duplicate responses receive unpenalized reward",
    )
    compare_parser = subparsers.add_parser(
        "compare", help="Compare baseline and current report.json files for drift"
    )
    compare_parser.add_argument("--baseline", required=True, help="Baseline report.json path")
    compare_parser.add_argument("--current", required=True, help="Current report.json path")
    compare_parser.add_argument(
        "--max-weight-drift",
        type=float,
        default=0.05,
        help="Maximum allowed absolute weight drift per UID (default: 0.05)",
    )
    compare_parser.add_argument(
        "--max-latency-ratio",
        type=float,
        default=None,
        help="Optional maximum allowed current/baseline latency ratio",
    )
    compare_parser.add_argument(
        "--max-retry-delta",
        type=int,
        default=None,
        help="Optional maximum allowed increase in MEV Shield retry_count",
    )
    compare_parser.add_argument("--html", dest="html_out", help="Output HTML diff path")
    compare_parser.add_argument("--markdown", dest="md_out", help="Output Markdown diff path")
    lifecycle_parser = subparsers.add_parser(
        "lifecycle", help="Run multi-round healthy -> degraded -> recovered verification"
    )
    lifecycle_parser.add_argument(
        "--adapter",
        default="http-latency",
        help="Adapter alias or '<module_or_file.py>:<Class>'",
    )
    verify_parser = subparsers.add_parser(
        "verify-evidence", help="Verify SHA-256 tamper-evident manifest in report.json"
    )
    verify_parser.add_argument("path", help="Path to report.json")
    for subparser in subparsers.choices.values():
        subparser.add_argument("--json", action="store_true", help="Emit a single JSON object")
    args = parser.parse_args(argv)

    try:
        root = Path.cwd()
        if args.action == "doctor":
            result = doctor(root)
        elif args.action == "run":
            adapter_obj = load_adapter(args.adapter)
            commit_reveal_override = (
                None
                if args.commit_reveal is None
                else args.commit_reveal == "on"
            )
            result = run(
                root,
                args.scenario,
                validator_factory=lambda: Validator(adapter=adapter_obj),
                version_key=args.version_key,
                commit_reveal=commit_reveal_override,
                map_hotkeys=args.map_hotkeys,
            )
        elif args.action == "init":
            result = init_mod.init_project(Path(args.target_dir))
        elif args.action == "audit":
            cfg = config_mod.load_config(Path(args.config_path) if args.config_path else None)
            adapter_spec = args.adapter or cfg.adapter or "http-latency"
            adapter_obj = load_adapter(adapter_spec)
            selected_checks = (
                [c.strip() for c in args.checks.split(",") if c.strip()]
                if args.checks
                else (list(cfg.audit_checks) if cfg.audit_checks else None)
            )
            result = audit_mod.run_audit(
                adapter_obj,
                checks=selected_checks,
                strict_sybil=args.strict_sybil or cfg.strict_sybil,
            )
        elif args.action == "compare":
            result = compare_mod.compare_report_files(
                Path(args.baseline),
                Path(args.current),
                max_weight_drift=args.max_weight_drift,
                max_latency_ratio=args.max_latency_ratio,
                max_retry_delta=args.max_retry_delta,
            )
            html_out = Path(args.html_out) if args.html_out else None
            md_out = Path(args.md_out) if args.md_out else None
            outputs = render_mod.render_compare_files(
                result, html_path=html_out, markdown_path=md_out
            )
            if outputs:
                result["outputs"] = outputs
        elif args.action == "lifecycle":
            adapter_obj = load_adapter(args.adapter)
            result = asyncio.run(
                scenarios.run_lifecycle_verification(validator=Validator(adapter=adapter_obj))
            )
        elif args.action == "verify-evidence":
            result = evidence_mod.verify_evidence_file(Path(args.path))
        elif args.action == "report":
            html_out = Path(args.html_out) if args.html_out else None
            md_out = Path(args.md_out) if args.md_out else None
            if html_out is None and md_out is None:
                html_out = Path("rehearsal-report.html")
            baseline_path = Path(args.baseline_path) if args.baseline_path else None
            compare_path = Path(args.compare_path) if args.compare_path else None
            result = render_mod.render_report_files(
                Path(args.input),
                html_path=html_out,
                markdown_path=md_out,
                baseline_path=baseline_path,
                compare_path=compare_path,
            )
        else:
            result = reset(root)
    except (OSError, RehearsalError, ValueError, TypeError, json.JSONDecodeError) as exc:
        message = report_mod.redact_text(str(exc))
        diags = diagnostics_mod.diagnose_error(message, status="error")
        result = {
            "status": "error",
            "exit_code": 2,
            "error": message,
            "retryable": diagnostics_mod.is_retryable(diags, status="error"),
        }

    if args.json:
        print(json.dumps(result))
    else:
        print(f"{args.action}: {result['status']}")
        for name, item in result.get("checks", {}).items():
            print(f"  {name}: {item.get('error', 'ok')}")
        if "latency_ms" in result:
            budget = result.get("latency_budget_ms", LATENCY_BUDGET_MS)
            print(f"  latency: {result['latency_ms']} ms (budget {budget} ms)")
        for key in ("error", "cleanup_error", "report"):
            if key in result:
                print(f"  {key}: {result[key]}")
        if "outputs" in result and isinstance(result["outputs"], dict):
            for out_kind, out_path in result["outputs"].items():
                print(f"  {out_kind}: {out_path}")
    return result["exit_code"]


if __name__ == "__main__":
    raise SystemExit(main())
