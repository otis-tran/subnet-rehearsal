# Subtensor localnet and Python SDK

## Docker image

SubnetRehearsal’s Compose manifest pins the verified Rao Foundation localnet image:

- `ghcr.io/raofoundation/subtensor-localnet@sha256:6199daa887c28a3fcbc6524ba4e34a714ab9c0c9e181d1da90eca97c2f27cd9e`
- Publishes RPC/WS strictly on loopback `127.0.0.1:9944`. [Compose manifest](../docker-compose.yml)

The default entrypoint starts fast blocks (0.25 seconds). Older images (such as `spec_version=424` causing `DissolveCleanupQueue`) are excluded by digest pinning.

## Readiness and health

- The Rao Foundation Dockerfile on `main` declares a healthcheck sending `chain_getHeader` over HTTP to loopback port 9944. [Dockerfile-localnet](https://github.com/RaoFoundation/subtensor/blob/main/Dockerfile-localnet) · [Healthcheck script](https://raw.githubusercontent.com/RaoFoundation/subtensor/main/scripts/localnet_healthcheck.sh)
- SubnetRehearsal checks readiness from the host via `wait_for_chain()`, polling `chain_getHeader` on `http://127.0.0.1:9944` and requiring the block height to **increase** across observations. [Implementation](../src/subnet_rehearsal/cli.py)

## Python SDK calls (`bittensor==11.3.11`)

SubnetRehearsal pins `bittensor==11.3.11` on Python `>=3.12,<3.14` and connects explicitly to `ws://127.0.0.1:9944` with empty `fallback_endpoints=[]` and `archive_endpoints=[]` so the client never rotates to external endpoints.

```python
import bittensor as bt

async with bt.Subtensor(
    "ws://127.0.0.1:9944",
    fallback_endpoints=[],
    archive_endpoints=[],
) as client:
    height = await client.block()
    finalized = await client.finalized_block()
    snapshot = await client.at(int(finalized))
    weights = await snapshot.weights.weights(netuid)
```

Verified `Client` namespaces and intents used in [chain.py](../src/subnet_rehearsal/chain.py):

- **Intents (`await client.execute(intent, wallet)`)**: `bt.RegisterSubnet()`, `bt.BurnedRegister(netuid=..., hotkey_ss58=...)` (setup uses direct `_substrate.submit(..., period=128)` on fast blocks), `bt.StartCall(netuid=...)`, `bt.SetWeights(netuid=..., uids=..., weights=..., version_key=..., raw_u16=...)`, `bt.SetHyperparameter(netuid=..., name=..., value=...)`, `bt.SwapHotkey(...)`.
- **Raw/root calls**: `AdminUtils.sudo_set_min_allowed_uids` and `sudo_set_min_non_immune_uids` wrapped in `bt.calls.Sudo.sudo(...)` and submitted with `client.submit_call(..., shielded=False, period=128)` using the ephemeral dev root `//Alice`; owners set `weights_version`, `immunity_period`, `max_allowed_uids`, and `commit_reveal_weights_enabled` through `bt.SetHyperparameter` with bounded retries for `AdminActionProhibitedDuringWeightsWindow` and `TxRateLimitExceeded`.
- **Typed reads**: `client.subnets.all()`, `client.subnets.state(netuid)`, `client.neurons.uid(hotkey_ss58, netuid)`, `client.neurons.neurons(netuid)` (UID → hotkey at a finalized block via `client.at(block)`), `client.hyperparameters.weights_rate_limit(netuid)`, `client.epochs.blocks_since_last_update(netuid, validator_uid)`, `client.weights.timelocked_weight_commits(netuid)`, `client.query(("SubtensorModule", "WeightsVersionKey"), [netuid])`, and `snapshot.weights.weights(netuid)`.

## Runtime limitations and policies

- **Commit-reveal & weights window**: `commit_reveal_weights_enabled=True` is preserved by default. Localnet requires `block >= 100` (`MIN_WEIGHTS_BLOCK = 100`) and `blocks_since_last_update >= weights_rate_limit` before `SetWeights` succeeds. `stale-version` sets `weights_version=5` and demonstrates the silent drop: with commit-reveal on, a stale `version_key=0` extrinsic succeeds but finalized weights stay empty; with commit-reveal off the chain returns `IncorrectWeightVersionKey`.
- **MEV Shield setup workaround**: the pinned image rejects shielded `BurnedRegister` (era 8 blocks expires before inclusion). `chain.burned_register` wraps a single helper that submits `BurnedRegister` via `client._substrate.submit(call, wallet.coldkey, period=128, ...)`, with unit tests for retry/error handling and fallback to `execute_with_retry` when `_substrate` is absent (test doubles). Only setup registration bypasses Shield; `SetWeights` does not.
- **UID reuse & swap_hotkey trap**: `uid-reuse` registers miner B first, raises `max_allowed_uids=3`, forces a stranger registration to evict miner B, raises capacity to 4, re-registers miner B, and compares finalized weights keyed by hotkey (drift table). `swap-hotkey-trap` submits a pending weight commit then swaps the validator hotkey; on the pinned image the pending commit disappears without applying weights (`COMMIT_UNREVEALABLE_AFTER_SWAP`).
- **Finalized readback**: On commit-reveal subnets, `snapshot.weights.weights(netuid)` at `tx_block` may be empty (`{}`) until the commit reveals in a later finalized block; `poll_finalized_weights()` polls `await client.at(int_block)` across finalized blocks until the validator row appears.
- **Bounded retries, era window & nonces**: `bittensor==11.3.11` defaults the MEV Shield inner era to 8 blocks (~2s on 0.25s fast blocks), which can expire (`ShieldInnerExpired`, observed at `register_miner_a` / `register_miner_b`). `execute_with_retry()` does not inject a custom era `period` (preserving the SDK default when omitted or `None`), prohibits `period=64` before execution due to `Stale` nonce, relies on bounded retries (`MAX_RETRIES = 8`) and on-chain state reconciliation on `Stale` / `ShieldInnerExpired` errors, and tracks `retry_count`, `attempts`, `carrier_fee_rao`, and decoded `dispatch_error`.
- **Separate ephemeral signers**: Validator (`//Bob`), miner A (`//Charlie`), and miner B (`//Alice`) use separate coldkeys and ephemeral in-memory `Keypair` instances; signer URIs are never written to `report.json` or stdout.
