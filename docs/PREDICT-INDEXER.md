# PREDICT Durable Indexer

Status: **PARTIAL / RECEIPT-DERIVED / SERVER-PERSISTED**

Stocklana's browser traction panel is useful for a quick proof scan, but competition evidence cannot depend on a browser's local storage or a fixed recent-signature window. The durable indexer persists PREDICT market activity on the backend.

## What it records

For each indexed market and cluster:

- Solana transaction signature
- slot and block time
- transaction success/failure
- detected PREDICT instruction class
- transaction signers
- collateral owner deltas
- reconstructed gross collateral flow
- swap fee estimate using the configured protocol fee basis points
- a BLAKE2b-512 hash chain across persisted events

Idempotency is by transaction signature. Re-scanning the same signature does not double count it.

## API

Read-only:

- `GET /api/predict/indexer`
- `GET /api/predict/indexer/markets?cluster=mainnet-beta`
- `GET /api/predict/indexer/market/<market>?cluster=mainnet-beta&limit=50`

Mutation:

- `POST /api/predict/indexer/sync`

The sync endpoint requires `X-Stocklana-Indexer` to match `STOCKLANA_INDEXER_TOKEN`. For local development only, `STOCKLANA_DEV_INDEXER=1` can enable it without the production token.

Example body:

```json
{
  "cluster": "mainnet-beta",
  "market": "<PREDICT market PDA>",
  "maxSignatures": 250
}
```

## CLI

```bash
python3 scripts/index_predict_market.py \
  --cluster mainnet-beta \
  --market <PREDICT market PDA> \
  --max-signatures 250
```

Run the command repeatedly or from a scheduler. Because the ledger keys transactions by signature, already-indexed events are skipped.

## Metric semantics

`grossObservedCollateralFlow` is reconstructed as half the sum of absolute collateral-owner deltas for a successful swap. This removes the double counting that would result from summing both the payer and receiver side of the same token movement.

`estimatedSwapFees` applies the configured PREDICT swap fee basis points to reconstructed gross collateral flow. It remains an estimate until fee-account deltas are decoded explicitly.

These metrics are **receipt-derived**, not seeded. They should not be described as protocol-wide all-time analytics unless the indexing job has actually traversed the complete relevant signature history.

## Next hardening

- cursor through complete signature history, not only one bounded RPC page
- explicit instruction discriminator decoding rather than log-name classification
- exact creator/protocol fee-account delta decoding
- persistent scheduler/worker lane on Railway
- market registry fan-out so new PREDICT markets are discovered and indexed automatically


## Full-history and fan-out

The indexer now supports durable cursor progression through signature history and multi-market fan-out.

- `POST /api/predict/indexer/sync-history` continues a market from its persisted `historyCursor`.
- `POST /api/predict/indexer/sync-markets` indexes a deduplicated list of market PDAs.
- `GET /api/predict/indexer/aggregate?cluster=mainnet-beta` unions unique swap signers and sums indexed swaps, collateral flow and fee estimates across persisted markets.
- Ignored/non-program signatures are stored in `seenSignatures` so repeated runs do not fetch the same irrelevant transaction forever.
- `historyComplete` is only set when an RPC page returns fewer than the requested page size.

CLI examples:

```bash
python3 scripts/index_predict_market.py --cluster mainnet-beta --market <PDA> --full-history --max-pages 20

python3 scripts/index_predict_markets.py \
  --cluster mainnet-beta \
  --full-history \
  --market <PDA_1> \
  --market <PDA_2>
```

This still does not claim complete protocol history until every desired market has `historyComplete=true`.


## Automatic discovery and exact fee evidence

The indexer now discovers PREDICT markets directly from Solana program accounts using the Anchor `Market` account discriminator and filters them to the configured collateral mint for the selected cluster.

New routes:

- `GET /api/predict/indexer/registry?cluster=mainnet-beta`
- `POST /api/predict/indexer/discover`
- `POST /api/predict/indexer/sync-discovered`

Fee decoding is pinned to upstream PREDICT commit:

`d5b407b6dbb83272e7dcd5b767270d5fd64786f1`

For decoded swaps the indexer follows the deployed source semantics:

- 2% fee on the USDC leg only.
- `fee = floor(gross_usdc_raw * 200 / 10_000)`.
- DAO share is `floor(total_fee / 2)`.
- Creator share is the remainder.
- YES↔NO swaps have no USDC fee.
- If the market creator is the swapper, the creator half is retained rather than transferred.

Every indexed swap records a `feeAccounting` evidence object. `fullyReceiptVerified=true` is only emitted when observed token-balance deltas agree with the decoded DAO/creator split. Ambiguous shapes are kept as `UNAVAILABLE` rather than promoted to exact evidence.

## Worker mode

`scripts/predict_indexer_worker.py` is the scheduler/container entry point. One-shot mode performs discovery and indexing once. `--watch` repeats the cycle at the configured interval.

Recommended production environment:

- `STOCKLANA_PREDICT_INDEXER_CLUSTER=mainnet-beta`
- `STOCKLANA_PREDICT_INDEX_INTERVAL=60`
- `STOCKLANA_PREDICT_PAGE_SIZE=250`
- `STOCKLANA_PREDICT_MAX_PAGES=20`
- dedicated RPC endpoint through `STOCKLANA_PREDICT_MAINNET_RPC_URL`

The worker still requires persistent storage for `data/predict-index.json`; ephemeral container storage must not be called durable production history.


## Railway worker deployment

The indexer state path is configurable through `STOCKLANA_DATA_DIR`. Production should mount persistent storage and point `STOCKLANA_DATA_DIR` at the mounted path. Without this variable, the worker runs against container-local state and must not be called durable production history.

The worker writes `predict-indexer-heartbeat.json` after every cycle, including failures. The API exposes:

`GET /api/predict/indexer/worker-status?maxAge=180`

Use `railway-worker.json` for a separate worker service. Configure a persistent volume and the environment in `deploy/predict-indexer.env.example`. The API and worker must share the same durable state if the API is expected to read the worker's local JSON ledger; otherwise move the index to a shared durable datastore before claiming cross-service durability.


## Embedded production indexer

The normal `stocklana-api` process now starts the PREDICT indexer in a daemon thread by default. This removes the requirement for a second Railway service.

Runtime loop:

1. Discover PREDICT markets directly from Solana program accounts.
2. Bootstrap historical receipts on the first cycle.
3. Continue indexing on a fixed interval.
4. Persist the evidence projection and heartbeat.
5. Rebuild the projection from Solana after a fresh-container restart.
6. Feed the judge proof room through the existing aggregate API.

Configuration:

- `STOCKLANA_PREDICT_EMBEDDED_INDEXER=1`
- `STOCKLANA_PREDICT_INDEXER_CLUSTER=mainnet-beta`
- `STOCKLANA_PREDICT_INDEX_INTERVAL=60`
- `STOCKLANA_PREDICT_PAGE_SIZE=250`
- `STOCKLANA_PREDICT_MAX_PAGES=4`
- `STOCKLANA_PREDICT_BOOTSTRAP_MAX_PAGES=20`
- `STOCKLANA_PREDICT_FULL_HISTORY=1`

Solana is the durable source of truth; the local JSON index is a rebuildable materialized evidence cache. A mounted volume improves restart speed but is no longer a correctness dependency.


## Self-repair and evidence export

The embedded API can rebuild its materialized index directly from Solana without a filesystem restore.

Read-only evidence export:

`GET /api/predict/indexer/evidence?cluster=mainnet-beta`

The response contains aggregate competition metrics, readiness, latest receipts, every market ledger head, the pinned PREDICT source commit and a BLAKE2b-512 `evidenceCommitment` over the exported bundle.

Operator repair:

`POST /api/predict/indexer/rehydrate`

This endpoint is protected by `X-Stocklana-Indexer` / `STOCKLANA_INDEXER_TOKEN`. It rediscovers PREDICT markets, resets only historical cursors/completion markers, preserves already-indexed receipt events, and replays chain history through the normal idempotent transaction-signature path.
