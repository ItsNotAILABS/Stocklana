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
