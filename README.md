# SubnetRehearsal

> **SubnetRehearsal (`sr`)** tests Bittensor validator weights on a real local chain before you deploy.
> Unit tests mock the blockchain, and monitors only alert after broken weights hit mainnet — `sr` starts a clean, disposable Subtensor localnet in Docker, submits your validator's real `SetWeights` extrinsic, and verifies the **finalized weights on-chain** in one command with no wallet or testnet TAO.

**Links:** [Architecture](docs/architecture.md) · [Benchmarks](docs/benchmarks.md) · [Evidence Pack](docs/evidence/manifest.json) · [SDK & localnet notes](docs/subtensor-localnet-and-sdk.md) · [Case study](docs/case-study-bittensor-subnet-template.md) · [Agent Contract (`llms.txt`)](llms.txt)

## What It Catches (That Mocks Miss)

1. **Silent weight drop (`stale-version`):** With commit-reveal enabled, an outdated `version_key` returns `success` at submission time — yet the weights silently disappear at reveal (`{}`).
2. **Wrong miner gets paid (`uid-reuse`):** After pruning reassigns a UID to a stranger hotkey, a validator using cached UIDs still submits a valid transaction but pays the wrong miner (`UID_HOTKEY_DRIFT`, recommends `HOLD`).
3. **Stuck commit after hotkey swap (`swap-hotkey-trap`):** Swapping a hotkey while a weight commit is pending leaves the commit unrevealable (`COMMIT_UNREVEALABLE_AFTER_SWAP`).

## Regression Proof at a Glance

Measured on real local Subtensor (`bittensor==11.3.11`, pinned `subtensor-localnet` image) — including a 1-character bug (`==` → `!=` in `reward.py`) on [`bittensor-subnet-template` PR #1](https://github.com/otis-tran/bittensor-subnet-template/pull/1):

| Scenario / Run | Offline Mock | Real Local Chain (`sr`) | Exit | TX / Finalized Block | Observed vs Expected Weights | Duration |
| --- | --- | --- | ---: | --- | --- | ---: |
| **`stale-version`** (outdated `version_key`, commit-reveal on) | PASS | **FAIL** (`VERSION_KEY_STALE`) | `1` | `146 / 192` | Finalized `{}` (silent drop) | `78.32s` |
| **`uid-reuse`** (cached UID after pruning) | PASS | **FAIL** (`UID_HOTKEY_DRIFT`) | `1` | `578 / 584` | Stranger hotkey on UID 1 got `0.1000` | `210.22s` |
| **`swap-hotkey-trap`** (swap with pending commit) | PASS | **FAIL** (`COMMIT_UNREVEALABLE_AFTER_SWAP`) | `1` | `107 / 171` | Pending commit never applied | `72.08s` |
| **`bittensor-subnet-template` baseline (`main`)** | — | **PASS** | `0` | `104 / 110` (`104-0002`) | `{1: 1.0000}` (UID 2 `0.0` dropped) | `68.58s` |
| **`bittensor-subnet-template` PR #1 (`==` → `!=`)** | — | **FAIL** | `1` | `121 / 131` (`121-0002`) | UID 1 `0.0000` vs expected `1.0000` | `73.66s` |
| **Built-in `healthy` / `slow-miner` / `role-swap`** | PASS | **PASS** | `0` | `107–147 / 114–153` | Matches expected within u16 tolerance | `66.5–80.8s` |

Most Bittensor localnet failures happen *before* the first weight lands:
`MevShield` `ShieldInnerExpired` drops on fast blocks, `weights_rate_limit`
blocks early submissions, reading weights at `tx_block` returns `{}` before
finalization, and Subtensor omits zero-valued UIDs from finalized rows.
**SubnetRehearsal (`sr`)** turns that entire cycle into one repeatable CI
command with a self-contained HTML and Markdown report.

## Verified stack

| Layer | Pinned version |
| --- | --- |
| Subtensor localnet | `ghcr.io/raofoundation/subtensor-localnet@sha256:6199daa887c28a3fcbc6524ba4e34a714ab9c0c9e181d1da90eca97c2f27cd9e` |
| Python | `>=3.12,<3.14` (tested on CPython `3.12.15`) |
| Bittensor SDK | `bittensor==11.3.11` (`bt.Subtensor`, unified async API) |
| Env & lockfile | `uv` + `uv.lock` |

Requires Docker with Docker Compose v2+ (`5 GiB` free disk, `4 GiB` Docker RAM
checked by `sr doctor`). Verified on **Linux x86-64** and **macOS arm64 (Apple Silicon)**.

## Quick start

```sh
UV_PROJECT_ENVIRONMENT=.venv-sr312 uv sync --python 3.12 --extra test
source .venv-sr312/bin/activate

sr doctor --json
sr audit --json
sr run healthy --json
sr run slow-miner --json
sr run role-swap --json
sr run stale-version --json              # exit 1, VERSION_KEY_STALE (silent drop)
sr run stale-version --version-key 5 --json   # exit 0, PASS pair
sr run uid-reuse --json                  # exit 1, UID_HOTKEY_DRIFT
sr run uid-reuse --map-hotkeys --json    # exit 0, PASS pair
sr run swap-hotkey-trap --json           # exit 1, COMMIT_UNREVEALABLE_AFTER_SWAP
sr report --input report.json --html report.html --markdown report.md --json
sr compare --baseline baseline.json --current report.json --html diff.html --markdown diff.md --json
sr reset --json
```

### Two-tier testing & reusable GitHub Action

- **Tier 1 (fast offline adversarial audit, no Docker):**
  `sr audit [--adapter <alias|module:Class|file.py:Class>] [--config rehearsal.toml] [--strict-sybil] --json`
  runs `timeout-flap`, `http-500`, `malformed-json`, `oversized-payload` (`MAX_RESPONSE_BYTES = 1 MiB`), `nan-inf-guard`, `tie-fairness`, and `sybil-duplicate` (advisory by default, `exit 1` with `--strict-sybil`).
- **Tier 2 (live Subtensor localnet rehearsal, Docker):**
  `sr run <scenario> [--adapter <spec>] --json` boots the digest-pinned localnet and verifies finalized on-chain weights without modifying `chain.py`.
  Built-in scenarios: `healthy`, `slow-miner`, `role-swap`, `stale-version`, `uid-reuse`, `swap-hotkey-trap`.
- **Submit hook (`build_weights_payload`):** adapters without the hook keep the default flow (`payload_source: "sr_default"`); adapters with it submit their own validated `(uids, weights, version_key[, raw_u16])` payload (`payload_source: "adapter"`). See [examples/custom_submit_adapter.py](examples/custom_submit_adapter.py).
- **Agent & integration metadata:** every error report carries top-level `retryable` plus per-diagnostic `retryable`; reports record `integration_type` (`builtin`, `reference_rewrite`, `production_import`, `custom`) and `payload_source`. `chutes-sn64`/`apex-sn1` are explicitly `reference_rewrite` adapters, not production imports.
- **Silent-drop & drift evidence:** `stale-version` records a `timeline` (`tx_block`, `chain_weights_version`, `submitted_version_key`, `reveal_window`); `uid-reuse` records a `drift` table (`UID → hotkey` at score vs finalized); both render a **Mock-vs-Chain Divergence Card** in HTML/Markdown.
- **Preflight compatibility & scaffolding:** `sr doctor --json` adds `sdk_localnet_compat` (SDK symbols, pinned digest warning without network/Docker); `sr init [--json] [--dir DIR]` scaffolds adapter/config/test and refuses to overwrite existing files (`exit 2`).
- **Baseline drift gate:**
  `sr compare --baseline main.json --current report.json [--max-weight-drift 0.05] --html diff.html --markdown diff.md --json` catches weight drift, latency ratio spikes, and MEV Shield retry regressions.
- **Multi-round recovery rehearsal:**
  `sr lifecycle [--adapter <spec>] --json` runs a 3-round `healthy -> degraded -> recovered` sequence verifying both penalty and recovery without UID bias.
- **Auto diagnostics & SHA-256 evidence manifest:**
  Every `report.json` attaches root-cause remediation hints (`diagnostics`) and a canonical SHA-256 fingerprint (`evidence_manifest`). Verify integrity anytime with `sr verify-evidence report.json --json` (`exit 1` if tampered).
- **Built-in `pytest` plugin:**
  Once installed, `pytest` automatically registers `@pytest.mark.rehearsal` plus `sr_audit` and `sr_compare` fixtures via the `pytest11` entry point.
- **Reusable GitHub Action (`action.yml`):**
  ```yaml
  permissions:
    contents: read
  jobs:
    rehearsal:
      runs-on: ubuntu-latest
      steps:
        - uses: actions/checkout@v4
        - uses: otis-tran/subnet-rehearsal@main
          with:
            adapter: ./examples/adapter_template.py:TemplateAdapter
            mode: audit # or e2e / both
  ```
  > **Security note:** Never trigger `action.yml` with `pull_request_target` on untrusted fork PRs when loading a custom Python `--adapter`, and never pass wallet secrets into the rehearsal job. See [examples/adapter_template.py](examples/adapter_template.py) and [examples/rehearsal.toml](examples/rehearsal.toml).

`subnet-rehearsal` is an alias for `sr`. Each `sr run <scenario> --json`:

1. Acquires a checkout-scoped lock (`flock`) and checks loopback port `9944`.
2. Boots the digest-pinned localnet on `127.0.0.1:9944` and waits for blocks.
3. Creates ephemeral dev signers (`//Alice`, `//Bob`, `//Charlie`, `//Dave` — never written
   to disk or `report.json`), registers a subnet, validator, and two miners, and
   calls `StartCall`. On the pinned fast-block localnet, setup `BurnedRegister`
   submits directly without MEV Shield (`period=128`) to avoid the era-8
   `BurnedRegister` blocker; `SetWeights` keeps using the public shielded path
   with bounded `ShieldInnerExpired`/`Stale` retries.
4. Runs two loopback HTTP miners (`healthy`: both fast; `slow-miner`: miner B
   delayed `1,500 ms`; `role-swap`: miner A delayed `1,500 ms`) and scores
   against a `1,000 ms` latency budget.
5. Waits for the weights window (`block >= 100`), submits `SetWeights`, polls
   finalized snapshots via `await client.at(int_block_number)`, and verifies
   observed weights against u16 quantization tolerance (including dropped zeros).
6. Tears down only its checkout-scoped Compose stack (`sr-<hash>`) and writes
   a sanitized, allowlisted `report.json`.

## Exit codes

| Exit | Status | Meaning |
| ---: | --- | --- |
| `0` | `pass` | Checks passed, scenario invariants and finalized weights verified, or reset succeeded |
| `1` | `fail` | Proven scenario or finalized on-chain weight mismatch (validator regression) |
| `2` | `error` | Usage, prerequisites, lock, port collision, SDK, RPC, finality, or cleanup error |

## Measured live E2E evidence (Linux x86-64)

| Scenario | Platform | Exit | TX / Finalized block | Observed weights | Duration | Peak RAM (`cgroup:memory.peak`) |
| --- | --- | ---: | --- | --- | ---: | ---: |
| `healthy` | Linux x86-64 | `0` | `130 / 134` | `{1: 0.5, 2: 0.5}` | `76.97s` | `1.65 GiB` |
| `slow-miner` | Linux x86-64 | `0` | `147 / 153` | `{1: 0.9000, 2: 0.1000}` | `80.78s` | `1.67 GiB` |
| `role-swap` | Linux x86-64 | `0` | `107 / 114` | `{1: 0.1000, 2: 0.9000}` | `66.54s` | `1.63 GiB` |
| `healthy` (`7` MEV retries) | macOS arm64 | `0` | `120 / 123` | `{1: 0.5, 2: 0.5}` | `66.91s` | `1.71 GiB` |
| Bugged validator (live regression, `slow-miner`) | Linux x86-64 | `1` | `107 / 114` | UID 1 observed `0.1000` vs expected `0.9000` | `68.25s` | `1.63 GiB` |

## Reuse proof: `bittensor-subnet-template` integration

An independent public fork demonstrates wrapping a real subnet's `reward()`
function through the `SubnetAdapter` protocol with **zero changes to
`subnet_rehearsal/chain.py`**:

- Fork: [`otis-tran/bittensor-subnet-template`](https://github.com/otis-tran/bittensor-subnet-template)
  (note: upstream `RaoFoundation/bittensor-subnet-template` is archived/superseded
  by Bittensor 11 as of commit `539b77c`; the adapter runs its unmodified
  `template/validator/reward.py` verbatim on v11 with scoped `bt.logging` and
  `numpy` shims).
- Regression PR (inverted `==` → `!=` in `reward.py`):
  [PR #1](https://github.com/otis-tran/bittensor-subnet-template/pull/1)
  - Baseline (`main`): **PASS (exit `0`)**, `extrinsic 104-0002`, blocks `104 / 110`, `68.58s`, `1.64 GiB` RAM, `4` MEV Shield retries recovered automatically.
  - Regression (`demo/reward-regression`): **FAIL (exit `1`)**, `extrinsic 121-0002`, blocks `121 / 131`, `73.66s`, `1.63 GiB` RAM, `7` retries recovered automatically, catching UID 1 `0.0000` vs expected `1.0000`.

### Bring your own `SubnetAdapter`

Implement `query(endpoint)` and `score(observations)` to plug any subnet validator into `Validator` and `cli.run(..., validator_factory=...)`:

```python
from subnet_rehearsal.adapter import Observation, SubnetAdapter
from subnet_rehearsal.validator import Validator

class MySubnetAdapter:
    name = "my-subnet"

    async def query(self, endpoint: str) -> Observation:
        # Probe miner endpoint and return Observation(endpoint=endpoint, ok=True, score_signal=...)
        ...

    def score(self, observations: list[Observation]) -> dict[int, float]:
        total = sum(o.score_signal or 0.0 for o in observations if o.ok) or 1.0
        return {o.uid: (o.score_signal or 0.0) / total for o in observations}

validator = Validator(adapter=MySubnetAdapter())  # satisfies SubnetAdapter protocol
```

## Human-readable reports & CI

`sr report` converts any sanitized `report.json` into:

- **`report.html`**: self-contained single file (zero external CDN requests,
  offline-safe, Dark / Light / System theme toggle, inline SVG charts,
  one-click **Copy PR summary** button, full XSS escaping).
- **`report.md`**: concise Markdown reconciliation table for PR comments and
  `$GITHUB_STEP_SUMMARY`, including diagnostics (`retryable`), divergence card,
  timeline and UID/hotkey drift table when present.

`.github/workflows/rehearsal.yml` runs on manual **`workflow_dispatch`** by
default (0 minutes consumed until triggered), executes unit tests, Ruff, and
optional live localnet E2E, cleans up with `sr reset`, and uploads JSON/HTML/MD
artifacts with `if: always()`.

## Testing

```sh
# Offline unit tests
pytest -q -m "not e2e"

# Live Subtensor localnet E2E (requires Docker)
SR_RUN_E2E=1 pytest -q -m e2e tests/test_e2e.py
```

## Scope and limitations

SubnetRehearsal verifies validator behavior on an isolated, disposable local
Subtensor chain; it does not claim mainnet emission or consensus results.
Runtime behavior depends on the digest-pinned image in `docker-compose.yml`, so
re-run the rehearsals after changing the pin. `chutes-sn64` and `apex-sn1` are
`reference_rewrite` adapters that mirror subnet scoring patterns rather than
importing production subnet code; production imports should declare
`integration_type = "production_import"` (or use `build_weights_payload`).

See [SKILL.md](SKILL.md) for the JSON contract,
[docs/architecture.md](docs/architecture.md) for module boundaries and contributor
guidance, [docs/subtensor-localnet-and-sdk.md](docs/subtensor-localnet-and-sdk.md)
for runtime details, [docs/benchmarks.md](docs/benchmarks.md) for measured results,
[docs/evidence/manifest.json](docs/evidence/manifest.json) for the evidence
index, [docs/case-study-bittensor-subnet-template.md](docs/case-study-bittensor-subnet-template.md)
for an integration case study, and [LICENSE](LICENSE) (MIT).
