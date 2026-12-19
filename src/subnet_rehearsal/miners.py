"""Local loopback HTTP miner servers with scenario-configured response delays."""

from __future__ import annotations

import ipaddress
import json
import socket
import threading
import time
from collections.abc import Sequence
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Self

MAX_REQUEST_BYTES = 1024 * 1024


def _validate_loopback_bind(host: str) -> str:
    if host == "localhost":
        return host
    try:
        if ipaddress.ip_address(host).is_loopback:
            return host
    except ValueError as exc:
        raise ValueError(f"Miner host must be loopback, got {host!r}") from exc
    raise ValueError(f"Miner host must be loopback, got {host!r}")


VALID_FAULT_MODES: frozenset[str] = frozenset(
    {
        "none",
        "http_500",
        "malformed_json",
        "oversized",
        "timeout",
        "wrong_answer",
        "duplicate_answer",
    }
)


@dataclass(frozen=True)
class MinerConfig:
    """Configuration for a single local HTTP miner server."""

    name: str
    uid: int
    delay_ms: int = 0
    host: str = "127.0.0.1"
    port: int = 0
    quality_score: float = 1.0
    fault_mode: str = "none"
    status_code: int = 200

    def __post_init__(self) -> None:
        _validate_loopback_bind(self.host)
        if self.delay_ms < 0:
            raise ValueError("delay_ms must be non-negative")
        if self.port < 0:
            raise ValueError("port must be non-negative")
        if self.fault_mode not in VALID_FAULT_MODES:
            raise ValueError(
                f"Invalid fault_mode {self.fault_mode!r}; expected one of {sorted(VALID_FAULT_MODES)}"
            )


class _MinerHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, server_address: tuple[str, int], config: MinerConfig) -> None:
        self.miner_config = config
        if ":" in server_address[0]:
            self.address_family = socket.AF_INET6
        super().__init__(server_address, _MinerRequestHandler)


class _MinerRequestHandler(BaseHTTPRequestHandler):
    server: _MinerHTTPServer

    def log_message(self, format: str, *args: Any) -> None:
        # Suppress default stderr logging so --json CLI output and test logs stay clean.
        return

    def _apply_configured_delay(self) -> None:
        delay_ms = self.server.miner_config.delay_ms
        if delay_ms > 0:
            time.sleep(delay_ms / 1000.0)

    def _send_raw(
        self,
        status_code: int,
        encoded: bytes,
        content_type: str = "application/json",
    ) -> None:
        self.send_response(status_code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        try:
            self.wfile.write(encoded)
        except (BrokenPipeError, ConnectionResetError):
            # Client intentionally timed out or aborted after oversized header.
            return

    def _send_json(self, status_code: int, payload: dict[str, Any]) -> None:
        encoded = json.dumps(payload).encode("utf-8")
        self._send_raw(status_code, encoded)

    def _maybe_inject_fault(self, cfg: MinerConfig) -> bool:
        if cfg.fault_mode == "http_500":
            code = cfg.status_code if cfg.status_code >= 400 else 500
            self._send_json(code, {"error": "injected_server_error", "miner": cfg.name})
            return True
        if cfg.fault_mode == "malformed_json":
            self._send_raw(200, b'{"status": "ok", broken')
            return True
        if cfg.fault_mode == "oversized":
            padding = "x" * (1_048_576 + 4096)
            self._send_json(200, {"status": "ok", "answer": "ok", "padding": padding})
            return True
        if cfg.fault_mode == "timeout":
            sleep_s = (cfg.delay_ms / 1000.0) if cfg.delay_ms > 0 else 5.0
            time.sleep(sleep_s)
            self._send_json(200, {"status": "ok", "miner": cfg.name})
            return True
        return False

    def do_GET(self) -> None:
        if self.path not in {"/", "/health"}:
            self._send_json(404, {"error": "not_found"})
            return
        cfg = self.server.miner_config
        if self._maybe_inject_fault(cfg):
            return
        self._apply_configured_delay()
        self._send_json(
            200,
            {
                "miner": cfg.name,
                "uid": cfg.uid,
                "status": "ok",
                "injected_delay_ms": cfg.delay_ms,
            },
        )

    def do_POST(self) -> None:
        if self.path != "/evaluate":
            self._send_json(404, {"error": "not_found"})
            return
        raw_length = self.headers.get("Content-Length", "0") or "0"
        try:
            length = int(raw_length)
        except ValueError:
            self._send_json(400, {"error": "invalid_content_length"})
            return
        if length < 0 or length > MAX_REQUEST_BYTES:
            self._send_json(400, {"error": "invalid_content_length"})
            return
        raw = self.rfile.read(length) if length > 0 else b"{}"
        try:
            body = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            self._send_json(400, {"error": "invalid_json"})
            return
        if not isinstance(body, dict) or not isinstance(body.get("challenge"), str):
            self._send_json(400, {"error": "missing_challenge"})
            return

        cfg = self.server.miner_config
        if self._maybe_inject_fault(cfg):
            return
        self._apply_configured_delay()
        challenge = body["challenge"]
        answer = "wrong-answer" if cfg.fault_mode == "wrong_answer" else challenge[::-1]
        self._send_json(
            200,
            {
                "miner": cfg.name,
                "uid": cfg.uid,
                "answer": answer,
                "confidence": cfg.quality_score,
                "injected_delay_ms": cfg.delay_ms,
            },
        )


class LocalHttpMiner:
    """Managed local HTTP server representing one subnet miner."""

    def __init__(self, config: MinerConfig) -> None:
        self.config = config
        self._server: _MinerHTTPServer | None = None
        self._thread: threading.Thread | None = None

    @property
    def url(self) -> str:
        if self._server is None:
            raise RuntimeError(f"Miner {self.config.name} is not running")
        host, port = self._server.server_address[:2]
        if ":" in host and not host.startswith("["):
            return f"http://[{host}]:{port}"
        return f"http://{host}:{port}"

    @property
    def is_running(self) -> bool:
        return self._server is not None and self._thread is not None and self._thread.is_alive()

    def start(self) -> LocalHttpMiner:
        if self._server is not None:
            return self
        server = _MinerHTTPServer((self.config.host, self.config.port), self.config)
        thread = threading.Thread(
            target=server.serve_forever,
            kwargs={"poll_interval": 0.05},
            name=f"sr-miner-{self.config.name}",
            daemon=True,
        )
        self._server = server
        self._thread = thread
        thread.start()
        return self

    def stop(self, timeout_s: float = 5.0) -> None:
        server = self._server
        thread = self._thread
        self._server = None
        self._thread = None
        if server is not None:
            try:
                server.shutdown()
            finally:
                server.server_close()
        if thread is not None and thread.is_alive():
            thread.join(timeout=timeout_s)

    def __enter__(self) -> Self:
        return self.start()

    def __exit__(self, *args: object) -> None:
        self.stop()


class MinerPair:
    """Context manager managing a pair of local HTTP miners with guaranteed cleanup."""

    def __init__(self, configs: Sequence[MinerConfig]) -> None:
        if len(configs) != 2:
            raise ValueError(f"Expected exactly 2 miner configs, got {len(configs)}")
        self._miners = [LocalHttpMiner(cfg) for cfg in configs]

    @property
    def miners(self) -> tuple[LocalHttpMiner, LocalHttpMiner]:
        return self._miners[0], self._miners[1]

    def start(self) -> MinerPair:
        started: list[LocalHttpMiner] = []
        try:
            for miner in self._miners:
                miner.start()
                started.append(miner)
        except Exception:
            for miner in reversed(started):
                miner.stop()
            raise
        return self

    def stop(self) -> None:
        errors: list[Exception] = []
        for miner in reversed(self._miners):
            try:
                miner.stop()
            except Exception as exc:  # noqa: BLE001 - ensure second miner still stops
                errors.append(exc)
        if errors:
            raise errors[0]

    def __enter__(self) -> Self:
        return self.start()

    def __exit__(self, *args: object) -> None:
        self.stop()
