# Stocklana Infrastructure

Stocklana Infrastructure exposes versioned, tenant-scoped APIs over Stocklana's Solana, PREDICT, PreStocks and payment construction rails.

## Integration model

Partner API keys authorize access to Stocklana APIs. They **do not** authorize a user's wallet or move funds by themselves.

A typical integration is:

```
partner backend -> Stocklana API -> transaction/request construction -> user wallet/provider authorization -> chain/provider confirmation -> receipt
```

## Authentication

Send:

```
X-Stocklana-Key: sl_live_<prefix>_<secret>
```

API keys are revealed once at issuance and stored only as SHA-256 commitments server-side.

Every successful partner request returns a chained `usageReceipt` with tenant, scope, route, quotas and a BLAKE2b-512 commitment.

## Core routes

- `GET /api/v1/capabilities`
- `GET /api/v1/prestocks`
- `GET /api/v1/markets`
- `GET /api/v1/predict/markets?cluster=mainnet-beta`
- `GET /api/v1/predict/evidence?cluster=mainnet-beta`
- `POST /api/v1/solana/swap-order`
- `POST /api/v1/solana/pay-request`

Construction routes return unsigned/provider-prepared actions. They do not bypass wallet or provider authorization.

## Scopes

Default read scopes:

- `capabilities:read`
- `prestocks:read`
- `markets:read`
- `predict:read`

Optional construction scopes:

- `solana:construct`
- `payments:construct`

Wildcard forms such as `predict:*` are supported.

## Plans

Built-in defaults:

- Developer: 60 requests/minute, 10,000/day
- Growth: 300 requests/minute, 100,000/day
- Enterprise: 2,000 requests/minute, 1,000,000/day

## Admin key operations

Protected with `X-Stocklana-Admin` matching `STOCKLANA_PARTNER_ADMIN_TOKEN`.

- `POST /api/v1/admin/keys`
- `POST /api/v1/admin/keys/revoke`
- `POST /api/v1/admin/keys/usage`

## JavaScript

```js
import { StocklanaClient } from "./sdk/stocklana.js";

const stocklana = new StocklanaClient({
  baseUrl: "https://your-stocklana-api",
  apiKey: process.env.STOCKLANA_API_KEY,
});

const evidence = await stocklana.predictEvidence();
console.log(evidence.data.evidenceCommitment);
```
