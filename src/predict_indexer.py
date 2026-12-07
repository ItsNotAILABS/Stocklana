import hashlib
import json
import os
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
DATA.mkdir(exist_ok=True)
DB = DATA / "predict-index.json"
LOCK = threading.RLock()

PROGRAM_ID = os.getenv("STOCKLANA_PREDICT_PROGRAM_ID", "GV1FMGHRYBjQLaghE5fnGuYCuCcpdt3GD5xEX3TwN16y")
MAINNET_USDC = os.getenv("STOCKLANA_PREDICT_MAINNET_USDC", "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v")
DEVNET_USDC = os.getenv("STOCKLANA_PREDICT_DEVNET_USDC", "3WQ8hCqTNwjrh8WzE2XyoZoUrd1miPcwWfMkmFPUMEWZ")
SWAP_FEE_BPS = int(os.getenv("STOCKLANA_PREDICT_SWAP_FEE_BPS", "200"))
MAX_PUBLIC_SIGNATURES = max(25, min(500, int(os.getenv("STOCKLANA_PREDICT_PUBLIC_INDEX_LIMIT", "250"))))


def _default():
    return {
        "version": 1,
        "programId": PROGRAM_ID,
        "clusters": {},
        "updatedAt": None,
    }


def _load():
    if not DB.exists():
        return _default()
    try:
        data = json.loads(DB.read_text(encoding="utf-8"))
        base = _default()
        base.update(data)
        base.setdefault("clusters", {})
        return base
    except Exception:
        return _default()


def _save(data):
    data["updatedAt"] = int(time.time() * 1000)
    tmp = DB.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2, sort_keys=True), encoding="utf-8")
    tmp.replace(DB)


def _cluster(cluster):
    c = str(cluster or "mainnet-beta").strip().lower()
    if c in {"mainnet", "mainnet-beta"}:
        return {
            "cluster": "mainnet-beta",
            "rpc": os.getenv("STOCKLANA_PREDICT_MAINNET_RPC_URL", os.getenv("SOLANA_RPC_URL", "https://api.mainnet-beta.solana.com")),
            "collateralMint": MAINNET_USDC,
        }
    if c == "devnet":
        return {
            "cluster": "devnet",
            "rpc": os.getenv("STOCKLANA_PREDICT_DEVNET_RPC_URL", "https://api.devnet.solana.com"),
            "collateralMint": DEVNET_USDC,
        }
    raise ValueError("unsupported_predict_cluster")


def _rpc(cluster, method, params, timeout=18):
    cfg = _cluster(cluster)
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode()
    req = urllib.request.Request(
        cfg["rpc"],
        data=body,
        headers={"content-type": "application/json", "User-Agent": "StocklanaPredictIndexer/1.0"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as response:
        payload = json.loads(response.read().decode())
    if payload.get("error"):
        raise RuntimeError(f"solana_rpc_error:{payload['error']}")
    return payload.get("result")


def _raw_amount(row):
    token = row.get("uiTokenAmount") or {}
    try:
        return int(token.get("amount") or 0), int(token.get("decimals") or 0)
    except Exception:
        return 0, 0


def _owner_collateral_deltas(meta, collateral_mint):
    deltas = {}
    decimals = 6
    for sign, rows in ((-1, meta.get("preTokenBalances") or []), (1, meta.get("postTokenBalances") or [])):
        for row in rows:
            if row.get("mint") != collateral_mint or not row.get("owner"):
                continue
            raw, dec = _raw_amount(row)
            decimals = dec
            owner = str(row["owner"])
            deltas[owner] = deltas.get(owner, 0) + sign * raw
    return deltas, decimals


def _instruction_names(logs):
    out = []
    for line in logs or []:
        marker = "Instruction: "
        if marker not in str(line):
            continue
        name = str(line).split(marker, 1)[1].strip()
        if name and name not in out:
            out.append(name)
    return out


def _action_kind(names):
    lowered = {str(x).replace("_", "").replace("-", "").lower() for x in names}
    if "swap" in lowered:
        return "SWAP"
    if "createmarket" in lowered or "initialize" in lowered:
        return "CREATE_MARKET"
    if "depositliquidity" in lowered or "addliquidity" in lowered:
        return "LIQUIDITY_DEPOSIT"
    if "withdrawliquidity" in lowered or "removeliquidity" in lowered:
        return "LIQUIDITY_WITHDRAW"
    if "resolvemarket" in lowered or "resolve" in lowered:
        return "RESOLVE"
    if "claimwinnings" in lowered or "claim" in lowered or "redeem" in lowered:
        return "CLAIM"
    return "PROGRAM_ACTIVITY"


def _signers(tx):
    keys = (((tx or {}).get("transaction") or {}).get("message") or {}).get("accountKeys") or []
    out = []
    for row in keys:
        if isinstance(row, dict) and row.get("signer") and row.get("pubkey"):
            out.append(str(row["pubkey"]))
    return out


def event_from_transaction(cluster, market, signature, tx):
    cfg = _cluster(cluster)
    if not tx:
        return None
    meta = tx.get("meta") or {}
    logs = meta.get("logMessages") or []
    if not any(PROGRAM_ID in str(line) for line in logs):
        return None
    names = _instruction_names(logs)
    deltas, decimals = _owner_collateral_deltas(meta, cfg["collateralMint"])
    absolute = sum(abs(int(v)) for v in deltas.values())
    gross_raw = absolute // 2
    return {
        "signature": signature,
        "cluster": cfg["cluster"],
        "market": market,
        "slot": int(tx.get("slot") or 0),
        "blockTime": tx.get("blockTime"),
        "success": meta.get("err") is None,
        "kind": _action_kind(names),
        "instructions": names,
        "signers": _signers(tx),
        "collateralMint": cfg["collateralMint"],
        "collateralDecimals": decimals,
        "collateralOwnerDeltasRaw": deltas,
        "collateralGrossFlowRaw": gross_raw,
        "collateralGrossFlow": gross_raw / float(10 ** decimals),
        "feeEstimate": (gross_raw / float(10 ** decimals)) * SWAP_FEE_BPS / 10_000.0 if _action_kind(names) == "SWAP" else 0.0,
        "feeBps": SWAP_FEE_BPS,
    }


def _canonical(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":")).encode()


def _rebuild_commitments(events):
    prev = "0" * 128
    ordered = sorted(events.values(), key=lambda row: (int(row.get("slot") or 0), str(row.get("signature") or "")))
    for row in ordered:
        clean = {k: v for k, v in row.items() if k not in {"commitment", "prevCommitment"}}
        body = {"prev": prev, "event": clean}
        commitment = hashlib.blake2b(_canonical(body), digest_size=64).hexdigest()
        row["prevCommitment"] = prev
        row["commitment"] = commitment
        prev = commitment
    return prev


def _market_record(db, cluster, market):
    clusters = db.setdefault("clusters", {})
    c = clusters.setdefault(cluster, {"markets": {}})
    markets = c.setdefault("markets", {})
    return markets.setdefault(market, {
        "market": market,
        "cluster": cluster,
        "events": {},
        "firstIndexedAt": int(time.time() * 1000),
        "lastIndexedAt": None,
        "ledgerHead": "0" * 128,
    })


def summarize_record(record):
    events = list((record or {}).get("events", {}).values())
    successful = [e for e in events if e.get("success")]
    swaps = [e for e in successful if e.get("kind") == "SWAP"]
    traders = sorted({s for e in swaps for s in (e.get("signers") or [])})
    volume = sum(float(e.get("collateralGrossFlow") or 0) for e in swaps)
    fees = sum(float(e.get("feeEstimate") or 0) for e in swaps)
    kinds = {}
    for event in successful:
        kind = event.get("kind") or "UNKNOWN"
        kinds[kind] = kinds.get(kind, 0) + 1
    slots = [int(e.get("slot") or 0) for e in successful if int(e.get("slot") or 0) > 0]
    return {
        "market": (record or {}).get("market"),
        "cluster": (record or {}).get("cluster"),
        "indexedTransactions": len(events),
        "successfulTransactions": len(successful),
        "successfulSwaps": len(swaps),
        "uniqueSwapSigners": len(traders),
        "uniqueSwapSignerAddresses": traders,
        "grossObservedCollateralFlow": volume,
        "estimatedSwapFees": fees,
        "feeBps": SWAP_FEE_BPS,
        "actions": kinds,
        "firstSlot": min(slots) if slots else None,
        "lastSlot": max(slots) if slots else None,
        "firstIndexedAt": (record or {}).get("firstIndexedAt"),
        "lastIndexedAt": (record or {}).get("lastIndexedAt"),
        "ledgerHead": (record or {}).get("ledgerHead"),
        "metricStatus": "RECEIPT_DERIVED",
        "volumeMethod": "sum(abs(owner collateral deltas))/2 per successful swap",
    }


def summary(cluster, market):
    cfg = _cluster(cluster)
    db = _load()
    record = (((db.get("clusters") or {}).get(cfg["cluster"]) or {}).get("markets") or {}).get(str(market))
    if not record:
        return {
            "market": str(market),
            "cluster": cfg["cluster"],
            "indexedTransactions": 0,
            "successfulTransactions": 0,
            "successfulSwaps": 0,
            "uniqueSwapSigners": 0,
            "grossObservedCollateralFlow": 0.0,
            "estimatedSwapFees": 0.0,
            "feeBps": SWAP_FEE_BPS,
            "actions": {},
            "ledgerHead": "0" * 128,
            "metricStatus": "NOT_INDEXED",
        }
    return summarize_record(record)


def evidence(cluster, market, limit=50):
    cfg = _cluster(cluster)
    db = _load()
    record = (((db.get("clusters") or {}).get(cfg["cluster"]) or {}).get("markets") or {}).get(str(market))
    if not record:
        return {"summary": summary(cluster, market), "events": []}
    events = sorted(
        record.get("events", {}).values(),
        key=lambda row: (int(row.get("slot") or 0), str(row.get("signature") or "")),
        reverse=True,
    )
    return {"summary": summarize_record(record), "events": events[:max(1, min(500, int(limit)))]}


def _fetch_transaction(cluster, signature):
    tx = _rpc(cluster, "getTransaction", [
        signature,
        {"encoding": "jsonParsed", "commitment": "confirmed", "maxSupportedTransactionVersion": 0},
    ])
    return signature, tx


def sync_market(cluster, market, max_signatures=250, before=None):
    cfg = _cluster(cluster)
    market = str(market or "").strip()
    if not market:
        raise ValueError("missing_predict_market")
    max_signatures = max(1, min(MAX_PUBLIC_SIGNATURES, int(max_signatures or MAX_PUBLIC_SIGNATURES)))
    params = [market, {"limit": max_signatures, "commitment": "confirmed"}]
    if before:
        params[1]["before"] = str(before)
    signatures = _rpc(cfg["cluster"], "getSignaturesForAddress", params) or []
    candidates = [row for row in signatures if row.get("signature")]

    with LOCK:
        db = _load()
        record = _market_record(db, cfg["cluster"], market)
        existing = set(record.get("events", {}).keys())

    unseen = [row["signature"] for row in candidates if row["signature"] not in existing]
    fetched = []
    errors = []
    if unseen:
        workers = max(1, min(8, len(unseen)))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = {pool.submit(_fetch_transaction, cfg["cluster"], sig): sig for sig in unseen}
            for future in as_completed(futures):
                sig = futures[future]
                try:
                    fetched.append(future.result())
                except Exception as exc:
                    errors.append({"signature": sig, "error": str(exc)})

    with LOCK:
        db = _load()
        record = _market_record(db, cfg["cluster"], market)
        events = record.setdefault("events", {})
        added = 0
        ignored = 0
        for signature, tx in fetched:
            event = event_from_transaction(cfg["cluster"], market, signature, tx)
            if not event:
                ignored += 1
                continue
            events[signature] = event
            added += 1
        record["lastIndexedAt"] = int(time.time() * 1000)
        record["lastScan"] = {
            "requestedSignatures": max_signatures,
            "returnedSignatures": len(candidates),
            "unseenSignatures": len(unseen),
            "addedEvents": added,
            "ignoredNonProgramTransactions": ignored,
            "errors": errors[:25],
            "before": before,
            "oldestReturnedSignature": candidates[-1]["signature"] if candidates else None,
            "newestReturnedSignature": candidates[0]["signature"] if candidates else None,
        }
        record["ledgerHead"] = _rebuild_commitments(events)
        _save(db)
        result = summarize_record(record)
        result["scan"] = record["lastScan"]
        return result


def list_markets(cluster=None):
    db = _load()
    clusters = db.get("clusters") or {}
    selected = [_cluster(cluster)["cluster"]] if cluster else sorted(clusters.keys())
    rows = []
    for name in selected:
        for market, record in ((clusters.get(name) or {}).get("markets") or {}).items():
            rows.append(summarize_record(record))
    return sorted(rows, key=lambda row: int(row.get("lastIndexedAt") or 0), reverse=True)


def capabilities():
    return {
        "version": 1,
        "programId": PROGRAM_ID,
        "clusters": ["mainnet-beta", "devnet"],
        "durable": True,
        "idempotency": "transaction-signature",
        "commitmentChain": "BLAKE2b-512",
        "swapFeeBps": SWAP_FEE_BPS,
        "publicSyncLimit": MAX_PUBLIC_SIGNATURES,
        "database": str(DB.relative_to(ROOT)),
    }
