import json
import socket
from types import SimpleNamespace

import pytest

from subnet_rehearsal import cli

_REAL_SOCKET = socket.socket


@pytest.fixture
def passing_env(monkeypatch, tmp_path):
    (tmp_path / "docker-compose.yml").write_text(
        'services:\n  subtensor:\n    image: ghcr.io/raofoundation/subtensor-localnet@sha256:6199daa887c28a3fcbc6524ba4e34a714ab9c0c9e181d1da90eca97c2f27cd9e\n    ports:\n      - "127.0.0.1:9944:9944"\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(cli.platform, "system", lambda: "Linux")
    monkeypatch.setattr(cli.platform, "machine", lambda: "x86_64")

    def fake_command(*args, timeout=15):
        if args[:2] == ("docker", "info"):
            return f"linux x86_64 {8 * cli.GIB}"
        if args[:3] == ("docker", "compose", "version"):
            return "5.8.1"
        raise AssertionError(f"Unexpected command: {args}")

    monkeypatch.setattr(cli, "command", fake_command)
    monkeypatch.setattr(
        cli.shutil,
        "disk_usage",
        lambda _root: SimpleNamespace(total=20 * cli.GIB, used=5 * cli.GIB, free=15 * cli.GIB),
    )
    monkeypatch.setattr(cli.sys, "version_info", (3, 12, 15, "final", 0))
    monkeypatch.setattr(
        cli.importlib,
        "import_module",
        lambda name: SimpleNamespace(
            __version__="11.3.11",
            Subtensor=object,
            SetWeights=object,
            SetHyperparameter=object,
        )
        if name == "bittensor"
        else None,
    )

    class FakeSocket:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def setsockopt(self, *args):
            pass

        def bind(self, addr):
            assert addr == ("127.0.0.1", 9944)

    monkeypatch.setattr(cli.socket, "socket", lambda *args, **kwargs: FakeSocket())
    return tmp_path


def test_doctor_pass_contract(passing_env, monkeypatch, capsys):
    monkeypatch.chdir(passing_env)
    rc = cli.main(["doctor", "--json"])
    assert rc == 0
    lines = capsys.readouterr().out.strip().splitlines()
    assert len(lines) == 1
    payload = json.loads(lines[0])
    assert payload["status"] == "pass"
    assert payload["exit_code"] == 0
    assert set(payload["checks"]) == {
        "platform",
        "docker",
        "compose",
        "disk",
        "ram",
        "python",
        "sdk",
        "sdk_localnet_compat",
        "port",
    }
    assert all(check["ok"] is True for check in payload["checks"].values())
    assert payload["checks"]["python"]["version"] == "3.12.15"
    assert payload["checks"]["sdk"] == {"ok": True, "name": "bittensor", "version": "11.3.11"}
    assert payload["checks"]["port"] == {
        "ok": True,
        "host": "127.0.0.1",
        "port": 9944,
        "loopback": True,
    }


@pytest.mark.parametrize(
    ("version_info", "expected_ok"),
    [
        ((3, 11, 9, "final", 0), False),
        ((3, 12, 0, "final", 0), True),
        ((3, 13, 2, "final", 0), True),
        ((3, 14, 0, "final", 0), False),
    ],
)
def test_doctor_python_compatibility(passing_env, monkeypatch, version_info, expected_ok):
    monkeypatch.setattr(cli.sys, "version_info", version_info)
    result = cli.doctor(passing_env)
    assert result["checks"]["python"]["ok"] is expected_ok
    if expected_ok:
        assert result["exit_code"] == 0
    else:
        assert result["status"] == "error"
        assert result["exit_code"] == 2
        assert ">=3.12,<3.14" in result["checks"]["python"]["error"]


def test_doctor_sdk_import_error(passing_env, monkeypatch):
    def fail_import(_name):
        raise ImportError("No module named 'bittensor'")

    monkeypatch.setattr(cli.importlib, "import_module", fail_import)
    result = cli.doctor(passing_env)
    assert result["status"] == "error"
    assert result["exit_code"] == 2
    assert result["checks"]["sdk"]["ok"] is False
    assert "bittensor" in result["checks"]["sdk"]["error"]


def test_doctor_sdk_version_mismatch(passing_env, monkeypatch):
    monkeypatch.setattr(
        cli.importlib,
        "import_module",
        lambda _name: SimpleNamespace(__version__="11.3.10", Subtensor=object),
    )
    result = cli.doctor(passing_env)
    assert result["status"] == "error"
    assert result["exit_code"] == 2
    assert result["checks"]["sdk"]["ok"] is False
    assert "11.3.11" in result["checks"]["sdk"]["error"]


def test_doctor_sdk_missing_subtensor(passing_env, monkeypatch):
    monkeypatch.setattr(
        cli.importlib,
        "import_module",
        lambda _name: SimpleNamespace(__version__="11.3.11"),
    )
    result = cli.doctor(passing_env)
    assert result["status"] == "error"
    assert result["exit_code"] == 2
    assert result["checks"]["sdk"]["ok"] is False
    assert "Subtensor" in result["checks"]["sdk"]["error"]


def test_doctor_port_unavailable(passing_env, monkeypatch):
    class BusySocket:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def setsockopt(self, *args):
            pass

        def bind(self, _addr):
            raise OSError("Address already in use")

    monkeypatch.setattr(cli.socket, "socket", lambda *args, **kwargs: BusySocket())
    result = cli.doctor(passing_env)
    assert result["status"] == "error"
    assert result["exit_code"] == 2
    assert result["checks"]["port"]["ok"] is False
    assert "9944" in result["checks"]["port"]["error"]


def test_doctor_non_loopback_endpoint_rejected(passing_env, monkeypatch):
    monkeypatch.setattr(cli, "RPC_URL", "http://0.0.0.0:9944")
    result = cli.doctor(passing_env)
    assert result["status"] == "error"
    assert result["exit_code"] == 2
    assert result["checks"]["port"]["ok"] is False
    assert "loopback" in result["checks"]["port"]["error"]


def test_doctor_non_loopback_compose_port_rejected(passing_env):
    (passing_env / "docker-compose.yml").write_text(
        'services:\n  subtensor:\n    image: ghcr.io/raofoundation/subtensor-localnet@sha256:6199daa887c28a3fcbc6524ba4e34a714ab9c0c9e181d1da90eca97c2f27cd9e\n    ports:\n      - "9944:9944"\n',
        encoding="utf-8",
    )
    result = cli.doctor(passing_env)
    assert result["status"] == "error"
    assert result["exit_code"] == 2
    assert result["checks"]["port"]["ok"] is False
    assert "loopback" in result["checks"]["port"]["error"]


def _install_fake_rehearsal_chain(monkeypatch, *, weights_override=None, interrupt_on=None):
    from bittensor.result import ExtrinsicResult

    from subnet_rehearsal import chain, scenarios
    from subnet_rehearsal import report as report_mod

    monkeypatch.setattr(cli.socket, "socket", _REAL_SOCKET)
    monkeypatch.setattr(
        cli,
        "check_port_preflight",
        lambda _root: {"host": "127.0.0.1", "port": 9944, "loopback": True},
    )

    compose_calls = []

    def fake_compose(root, *args, timeout=30):
        compose_calls.append(args)
        if args[:2] == ("ps", "-q"):
            return "fake-cid-123"
        return ""

    monkeypatch.setattr(cli, "compose", fake_compose)
    monkeypatch.setattr(cli, "wait_for_chain", lambda: None)

    class FakeRamMonitor:
        def __init__(self, root, poll_interval_s=1.0):
            pass

        def start(self):
            pass

        def stop_and_measure(self):
            return 512 * 1024 * 1024, "cgroup:memory.peak"

    monkeypatch.setattr(cli, "_ContainerRamMonitor", FakeRamMonitor)

    class FakeSubnets:
        def __init__(self):
            self.created = False
            self.started = False

        async def all(self):
            if not self.created:
                return []
            return [SimpleNamespace(netuid=2, owner=self._owner)]

        async def state(self, netuid):
            return "started" if self.started else "waiting"

    class FakeNeurons:
        def __init__(self):
            self.uids = {}

        async def uid(self, hotkey_ss58, netuid):
            return self.uids.get((netuid, hotkey_ss58))

    class FakeWeights:
        def __init__(self, client, block_num=None):
            self._client = client
            self._block_num = block_num

        async def timelocked_weight_commits(self, netuid):
            return {}

        async def weights(self, netuid):
            if self._block_num is not None and self._block_num < 107:
                return {}
            if weights_override is not None:
                return {0: weights_override}
            return {0: self._client.submitted_weights}

    class FakeSnapshot:
        def __init__(self, client, block_num):
            self.block = block_num
            self.weights = FakeWeights(client, block_num)

    class FakeClient:
        def __init__(self):
            self.subnets = FakeSubnets()
            self.neurons = FakeNeurons()
            self.weights = FakeWeights(self)
            self.epochs = SimpleNamespace(blocks_since_last_update=lambda _n, _u: _async_val(100))
            self.hyperparameters = SimpleNamespace(weights_rate_limit=lambda _n: _async_val(100))
            self.submitted_weights = {}
            self._next_uid = 0

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def block(self):
            return 106

        async def finalized_block(self):
            return 107

        async def at(self, block_num):
            return FakeSnapshot(self, block_num)

        async def execute(self, intent, wallet, **kwargs):
            name = type(intent).__name__
            if interrupt_on == name:
                raise KeyboardInterrupt()
            if name == "RegisterSubnet":
                self.subnets.created = True
                self.subnets._owner = wallet.coldkey.ss58_address
                return ExtrinsicResult(
                    success=True,
                    extrinsic_id="10-1",
                    data={"netuid": 2, "shield_carrier_fee_rao": 100},
                )
            if name == "BurnedRegister":
                uid = self._next_uid
                self._next_uid += 1
                self.neurons.uids[(intent.netuid, intent.hotkey_ss58)] = uid
                return ExtrinsicResult(success=True, extrinsic_id=f"1{uid}-1", data={"uid": uid})
            if name == "StartCall":
                self.subnets.started = True
                return ExtrinsicResult(success=True, extrinsic_id="15-1")
            if name == "SetWeights":
                self.submitted_weights = dict(zip(intent.uids, intent.weights, strict=True))
                return ExtrinsicResult(
                    success=True,
                    extrinsic_id="106-1",
                    data={"reveal_round": 34755605, "block_number": 106},
                )
            raise AssertionError(f"Unexpected intent: {name}")

    async def _async_val(v):
        return v

    monkeypatch.setattr(chain, "connect_subtensor", lambda _url=chain.DEFAULT_WS_URL: FakeClient())
    return compose_calls, report_mod, scenarios


@pytest.mark.parametrize("scenario", ["healthy", "slow-miner", "role-swap"])
def test_run_scenarios_json_and_report_contract(passing_env, monkeypatch, capsys, scenario):
    compose_calls, report_mod, _ = _install_fake_rehearsal_chain(monkeypatch)
    monkeypatch.chdir(passing_env)

    rc = cli.main(["run", scenario, "--json"])
    assert rc == 0

    lines = capsys.readouterr().out.strip().splitlines()
    assert len(lines) == 1
    stdout_payload = json.loads(lines[0])
    assert stdout_payload["status"] == "pass"
    assert stdout_payload["exit_code"] == 0
    assert stdout_payload["report"] == "report.json"

    report_file = passing_env / "report.json"
    assert report_file.is_file()
    report = json.loads(report_file.read_text(encoding="utf-8"))
    assert set(report.keys()).issubset(report_mod.REPORT_ALLOWLIST)
    assert report["run_id"] == stdout_payload["run_id"]
    assert report["scenario"] == scenario
    assert report["stage"] == "completed"
    assert report["netuid"] == 2
    assert report["validator_uid"] == 0
    assert report["extrinsic_id"] == "106-1"
    assert report["tx_block"] == 106
    assert report["finalized_block"] == 107
    assert report["reveal_round"] == 34755605
    assert report["peak_ram_bytes"] == 512 * 1024 * 1024
    assert report["peak_ram_method"] == "cgroup:memory.peak"
    assert report["duration_ms"] >= 0
    assert len(report["miners"]) == 2
    assert len(report["observed_weights"]) == 2
    assert ("down", "--volumes", "--remove-orphans") in compose_calls


def test_run_bugged_validator_returns_exit_1(passing_env, monkeypatch):
    _install_fake_rehearsal_chain(monkeypatch)
    from subnet_rehearsal.scenarios import BuggedLatencyValidator

    result = cli.run(passing_env, "slow-miner", validator_factory=BuggedLatencyValidator)
    assert result["status"] == "fail"
    assert result["exit_code"] == 1
    assert result["report"] == "report.json"

    report = json.loads((passing_env / "report.json").read_text(encoding="utf-8"))
    assert report["status"] == "fail"
    assert report["exit_code"] == 1
    assert report["error"]


def test_checkout_lock_rejects_concurrent_run_and_reset(passing_env, monkeypatch):
    monkeypatch.chdir(passing_env)
    sentinel = {"run_id": "active-run-123", "status": "pass", "exit_code": 0}
    (passing_env / "report.json").write_text(json.dumps(sentinel), encoding="utf-8")

    with cli.checkout_lock(passing_env):
        run_res = cli.run(passing_env, "healthy")
        assert run_res["status"] == "error"
        assert run_res["exit_code"] == 2
        assert "report" not in run_res
        assert "active" in run_res["error"].lower()

        rc_reset = cli.main(["reset", "--json"])
        assert rc_reset == 2

    # Active run's report.json must remain untouched
    assert json.loads((passing_env / "report.json").read_text(encoding="utf-8")) == sentinel


def test_port_collision_rejects_before_compose_up(passing_env, monkeypatch):
    class BusySocket:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def setsockopt(self, *args):
            pass

        def bind(self, _addr):
            raise OSError("Address already in use")

    compose_calls = []

    def fake_compose(root, *args, timeout=30):
        compose_calls.append(args)
        return ""

    monkeypatch.setattr(cli.socket, "socket", lambda *args, **kwargs: BusySocket())
    monkeypatch.setattr(cli, "compose", fake_compose)

    result = cli.run(passing_env, "healthy")
    assert result["status"] == "error"
    assert result["exit_code"] == 2
    assert "9944" in result["error"]
    assert not any(call[0] == "up" for call in compose_calls)


def test_scoped_cleanup_and_idempotent_reset(passing_env, monkeypatch):
    recorded_cmds = []

    def fake_command(*args, timeout=15):
        recorded_cmds.append(args)
        return ""

    monkeypatch.setattr(cli, "command", fake_command)
    (passing_env / "report.json").write_text("{}", encoding="utf-8")
    (passing_env / ".report-leftover.tmp").write_text("tmp", encoding="utf-8")

    res1 = cli.reset(passing_env)
    res2 = cli.reset(passing_env)
    assert res1 == {"status": "pass", "exit_code": 0}
    assert res2 == {"status": "pass", "exit_code": 0}
    assert not (passing_env / "report.json").exists()
    assert not (passing_env / ".report-leftover.tmp").exists()

    expected_project = cli.compose_project_name(passing_env)
    for cmd in recorded_cmds:
        assert cmd[:4] == ("docker", "compose", "--project-name", expected_project)
        assert "prune" not in cmd


def test_stale_report_replaced_on_new_run(passing_env, monkeypatch):
    _install_fake_rehearsal_chain(monkeypatch)
    stale = {"run_id": "stale-old-run", "scenario": "healthy", "status": "pass", "exit_code": 0}
    (passing_env / "report.json").write_text(json.dumps(stale), encoding="utf-8")

    result = cli.run(passing_env, "healthy")
    assert result["status"] == "pass"
    assert result["run_id"] != "stale-old-run"

    fresh = json.loads((passing_env / "report.json").read_text(encoding="utf-8"))
    assert fresh["run_id"] == result["run_id"]
    assert fresh["run_id"] != "stale-old-run"


def test_interrupt_cleanup_returns_exit_2_and_cleans_up(passing_env, monkeypatch):
    compose_calls, _, _ = _install_fake_rehearsal_chain(
        monkeypatch, interrupt_on="StartCall"
    )
    result = cli.run(passing_env, "healthy")
    assert result["status"] == "error"
    assert result["exit_code"] == 2
    assert result["error"] == "Run interrupted"
    assert ("down", "--volumes", "--remove-orphans") in compose_calls


def test_report_redaction_strips_secrets_and_signer_uris(tmp_path):
    from subnet_rehearsal import report as report_mod

    (tmp_path / "docker-compose.yml").write_text("services: {}\n", encoding="utf-8")
    raw = {
        "run_id": "abc123",
        "scenario": "healthy",
        "status": "error",
        "exit_code": 2,
        "seed": "abandon ability able",
        "mnemonic": "word1 word2",
        "signer_uri": "//Bob//validator",
        "extra_unlisted_field": "should-be-dropped",
        "error": (
            "Failed signing with //Bob//validator//run-123 and //Charlie//miner-a//run-123 "
            "on ws://127.0.0.1:9944 seed=mysecretseed 0x" + "ab" * 32
        ),
        "dispatch_error": {
            "module": "SubtensorModule",
            "name": "Stale",
            "signer_uri": "//Alice",
            "message": "Nonce stale for //Alice",
        },
    }
    written = report_mod.write_report(tmp_path, raw)
    text = (tmp_path / "report.json").read_text(encoding="utf-8")

    assert "extra_unlisted_field" not in written
    assert "seed" not in written
    assert "mnemonic" not in written
    assert "signer_uri" not in written
    assert "//Bob" not in text
    assert "//Charlie" not in text
    assert "//Alice" not in text
    assert "run-123" not in text
    assert "mysecretseed" not in text
    assert "ab" * 32 not in text
    assert "ws://127.0.0.1:9944" in text
    assert "[REDACTED_URI]" in text


def test_execute_rehearsal_passes_run_id_as_signer_namespace(monkeypatch):
    import asyncio
    from contextlib import asynccontextmanager

    from subnet_rehearsal import chain, scenarios

    seen_namespaces: list[str | None] = []
    orig_create = chain.create_ephemeral_dev_signers

    def recording_create(namespace=None):
        seen_namespaces.append(namespace)
        return orig_create(namespace=namespace)

    @asynccontextmanager
    async def failing_connect(_ws_url):
        raise chain.ChainOperationError("stop-after-signers")
        yield  # pragma: no cover

    monkeypatch.setattr(chain, "create_ephemeral_dev_signers", recording_create)
    monkeypatch.setattr(chain, "connect_subtensor", failing_connect)

    spec = scenarios.get_scenario("healthy")
    for rid in ("run-alpha", "run-beta"):
        with pytest.raises(chain.ChainOperationError, match="stop-after-signers"):
            asyncio.run(cli._execute_rehearsal(spec, {"run_id": rid}))

    assert seen_namespaces == ["run-alpha", "run-beta"]


def test_report_stage_is_allowlisted_and_sanitized(tmp_path):
    from subnet_rehearsal import report as report_mod

    assert "stage" in report_mod.REPORT_ALLOWLIST
    written = report_mod.write_report(
        tmp_path,
        {
            "run_id": "abc123",
            "scenario": "healthy",
            "stage": "register_miner_b //Alice seed=secret123",
            "status": "error",
            "exit_code": 2,
        },
    )
    assert "//Alice" not in written["stage"]
    assert "secret123" not in written["stage"]
    assert "[REDACTED_URI]" in written["stage"]


@pytest.mark.parametrize(
    ("fail_at", "expected_stage"),
    [
        ("register_subnet", "register_subnet"),
        ("register_validator", "register_validator"),
        ("register_miner_a", "register_miner_a"),
        ("register_miner_b", "register_miner_b"),
        ("start_call", "start_call"),
        ("validate_miners", "validate_miners"),
        ("wait_weights_window", "wait_weights_window"),
        ("submit_weights", "submit_weights"),
        ("poll_finalized_weights", "poll_finalized_weights"),
    ],
)
def test_run_operational_failure_records_exact_stage(
    passing_env, monkeypatch, fail_at, expected_stage
):
    from subnet_rehearsal import chain

    _install_fake_rehearsal_chain(monkeypatch)
    reg_calls = 0

    async def boom(*_args, **_kwargs):
        raise chain.ChainOperationError(f"boom at {fail_at}")

    if fail_at == "register_subnet":
        monkeypatch.setattr(chain, "register_subnet", boom)
    elif fail_at in {"register_validator", "register_miner_a", "register_miner_b"}:
        orig_burned = chain.burned_register
        target_call = {
            "register_validator": 1,
            "register_miner_a": 2,
            "register_miner_b": 3,
        }[fail_at]

        async def fail_on_nth_burned(client, netuid, wallet, *args, **kwargs):
            nonlocal reg_calls
            reg_calls += 1
            if reg_calls == target_call:
                raise chain.ChainOperationError(f"boom at {fail_at}")
            return await orig_burned(client, netuid, wallet, *args, **kwargs)

        monkeypatch.setattr(chain, "burned_register", fail_on_nth_burned)
    elif fail_at == "start_call":
        monkeypatch.setattr(chain, "start_call", boom)
    elif fail_at == "validate_miners":

        class FailingValidator:
            async def evaluate(self, _targets):
                raise RuntimeError("boom at validate_miners")

        result = cli.run(passing_env, "healthy", validator_factory=FailingValidator)
        assert result["status"] == "error"
        assert result["exit_code"] == 2
        assert result["stage"] == expected_stage
        saved = json.loads((passing_env / "report.json").read_text(encoding="utf-8"))
        assert saved["stage"] == expected_stage
        return
    elif fail_at == "wait_weights_window":
        monkeypatch.setattr(chain, "wait_for_weights_window", boom)
    elif fail_at == "submit_weights":
        monkeypatch.setattr(chain, "submit_weights", boom)
    elif fail_at == "poll_finalized_weights":
        monkeypatch.setattr(chain, "poll_finalized_weights", boom)

    result = cli.run(passing_env, "healthy")
    assert result["status"] == "error"
    assert result["exit_code"] == 2
    assert result["stage"] == expected_stage
    saved = json.loads((passing_env / "report.json").read_text(encoding="utf-8"))
    assert saved["stage"] == expected_stage


def test_run_catches_unexpected_exception_as_json_exit_2(passing_env, monkeypatch):
    _install_fake_rehearsal_chain(monkeypatch)

    class KeyErrorValidator:
        async def evaluate(self, _targets):
            raise KeyError("unexpected missing key")

    result = cli.run(passing_env, "healthy", validator_factory=KeyErrorValidator)
    assert result["status"] == "error"
    assert result["exit_code"] == 2
    assert "unexpected missing key" in result["error"]


def test_cli_report_bad_json_and_non_json_outputs(tmp_path, capsys):
    bad = tmp_path / "bad.json"
    bad.write_text("{not valid json", encoding="utf-8")
    html_out = tmp_path / "out.html"

    rc = cli.main(["report", "--input", str(bad), "--html", str(html_out), "--json"])
    assert rc == 2
    captured = capsys.readouterr()
    payload = json.loads(captured.out.strip())
    assert payload["status"] == "error"
    assert payload["exit_code"] == 2

    good = tmp_path / "good.json"
    good.write_text(json.dumps({"status": "pass", "exit_code": 0, "scenario": "healthy"}), encoding="utf-8")
    rc_ok = cli.main(["report", "--input", str(good), "--html", str(html_out)])
    assert rc_ok == 0
    captured_ok = capsys.readouterr()
    assert f"html: {html_out}" in captured_ok.out


def test_compose_project_name_resolves_symlinks(tmp_path):
    real_dir = tmp_path / "real_checkout"
    real_dir.mkdir()
    link_dir = tmp_path / "symlink_checkout"
    link_dir.symlink_to(real_dir)
    assert cli.compose_project_name(real_dir) == cli.compose_project_name(link_dir)


def test_adapter_rejects_bool_nan_inf_negative_weights_and_oversized_body(monkeypatch):
    import asyncio
    import math
    from urllib.request import urlopen

    from subnet_rehearsal import adapter as adapter_mod

    with pytest.raises(ValueError, match="non-negative"):
        adapter_mod.HttpLatencyAdapter(fast_weight=-0.1)
    with pytest.raises(ValueError, match="non-negative"):
        adapter_mod.HttpLatencyAdapter(slow_weight=float("nan"))

    for bad_conf in (True, False, float("nan"), float("inf"), float("-inf")):
        async def fake_to_thread(*_args, conf=bad_conf, **_kwargs):
            return 200, 5.0, {"answer": "lasraeher", "confidence": conf}

        monkeypatch.setattr(asyncio, "to_thread", fake_to_thread)
        obs = asyncio.run(adapter_mod.ChallengeQualityAdapter().query("http://127.0.0.1:9999"))
        assert obs.ok is False
        assert obs.score_signal == 0.0

    class OversizedResponse:
        status = 200

        def read(self, n=-1):
            return b"x" * (adapter_mod.MAX_RESPONSE_BYTES + 1)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

    monkeypatch.setattr(adapter_mod._NO_PROXY_OPENER, "open", lambda *_a, **_kw: OversizedResponse())
    with pytest.raises(ValueError, match="exceeded"):
        adapter_mod._http_request_sync("http://127.0.0.1:9999/health")
    assert math.isfinite(1.0) and urlopen is not None


def test_miners_invalid_content_length_and_ipv6_url():
    import urllib.error
    import urllib.request

    from subnet_rehearsal import miners as miners_mod

    with miners_mod.LocalHttpMiner(miners_mod.MinerConfig(name="m1", uid=1)) as miner:
        req = urllib.request.Request(
            f"{miner.url}/evaluate",
            data=b"{}",
            method="POST",
            headers={"Content-Length": "not-a-number"},
        )
        with pytest.raises(urllib.error.HTTPError) as exc_info:
            urllib.request.urlopen(req, timeout=2.0)
        assert exc_info.value.code == 400

    # Verify IPv6 URL bracketing logic directly
    fake_miner = miners_mod.LocalHttpMiner(miners_mod.MinerConfig(name="m6", uid=6, host="::1"))

    class FakeServer:
        server_address = ("::1", 12345, 0, 0)

    fake_miner._server = FakeServer()  # type: ignore[assignment]
    assert fake_miner.url == "http://[::1]:12345"


def test_doctor_sdk_localnet_compat_reports_digest_and_warning(passing_env, monkeypatch):
    result = cli.doctor(passing_env)
    compat = result["checks"]["sdk_localnet_compat"]
    assert compat["ok"] is True
    assert compat["sdk_version"] == "11.3.11"
    assert compat["version_key_supported"] is True
    assert compat["commit_reveal_supported"] is True
    assert compat["digest_matches_tested"] is True
    assert "warning" not in compat

    drifted = "ghcr.io/raofoundation/subtensor-localnet@sha256:" + "0" * 64
    (passing_env / "docker-compose.yml").write_text(
        f"services:\n  subtensor:\n    image: {drifted}\n    ports:\n      - \"127.0.0.1:9944:9944\"\n",
        encoding="utf-8",
    )
    drifted_result = cli.doctor(passing_env)
    drifted_compat = drifted_result["checks"]["sdk_localnet_compat"]
    assert drifted_compat["ok"] is True
    assert drifted_compat["digest_matches_tested"] is False
    assert "warning" in drifted_compat
    assert drifted_compat["pinned_image_digest"] == drifted


def test_doctor_sdk_localnet_compat_requires_pinned_digest(passing_env):
    (passing_env / "docker-compose.yml").write_text(
        "services:\n  subtensor:\n    image: ghcr.io/raofoundation/subtensor-localnet:latest\n"
        "    ports:\n      - \"127.0.0.1:9944:9944\"\n",
        encoding="utf-8",
    )
    result = cli.doctor(passing_env)
    assert result["status"] == "error"
    assert result["exit_code"] == 2
    assert result["checks"]["sdk_localnet_compat"]["ok"] is False
    assert "sha256" in result["checks"]["sdk_localnet_compat"]["error"]


def test_run_payload_hook_reports_payload_source(passing_env, monkeypatch, capsys):
    _install_fake_rehearsal_chain(monkeypatch)
    adapter = passing_env / "hook_adapter.py"
    adapter.write_text(
        "from subnet_rehearsal.adapter import HttpLatencyAdapter, Observation\n"
        "class HookAdapter:\n"
        "    name = 'hook-adapter'\n"
        "    integration_type = 'production_import'\n"
        "    def __init__(self):\n"
        "        self._probe = HttpLatencyAdapter()\n"
        "        self.timeout_s = self._probe.timeout_s\n"
        "    async def query(self, endpoint):\n"
        "        return await self._probe.query(endpoint)\n"
        "    def score(self, observations):\n"
        "        return self._probe.score(observations)\n"
        "    def build_weights_payload(self, scores, metagraph_view):\n"
        "        uids = sorted(scores)\n"
        "        return uids, [scores[uid] for uid in uids], 0\n",
        encoding="utf-8",
    )
    monkeypatch.chdir(passing_env)
    rc = cli.main(["run", "healthy", "--adapter", f"{adapter}:HookAdapter", "--json"])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["payload_source"] == "adapter"
    assert out["integration_type"] == "production_import"


def test_run_invalid_hook_payload_returns_exit_2_with_diagnostic(
    passing_env, monkeypatch, capsys
):
    _install_fake_rehearsal_chain(monkeypatch)
    adapter = passing_env / "bad_hook_adapter.py"
    adapter.write_text(
        "from subnet_rehearsal.adapter import HttpLatencyAdapter\n"
        "class BadHookAdapter:\n"
        "    name = 'bad-hook'\n"
        "    integration_type = 'custom'\n"
        "    def __init__(self):\n"
        "        self._probe = HttpLatencyAdapter()\n"
        "        self.timeout_s = self._probe.timeout_s\n"
        "    async def query(self, endpoint):\n"
        "        return await self._probe.query(endpoint)\n"
        "    def score(self, observations):\n"
        "        return self._probe.score(observations)\n"
        "    def build_weights_payload(self, scores, metagraph_view):\n"
        "        return [1], [0.5, 0.5], 0\n",
        encoding="utf-8",
    )
    monkeypatch.chdir(passing_env)
    rc = cli.main(["run", "healthy", "--adapter", f"{adapter}:BadHookAdapter", "--json"])
    assert rc == 2
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "error"
    assert payload["exit_code"] == 2
    assert payload["retryable"] is False
    assert "INVALID_WEIGHTS_PAYLOAD" in payload["error"]
    assert payload["diagnostics"][0]["code"] == "INVALID_WEIGHTS_PAYLOAD"
