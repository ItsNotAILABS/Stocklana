import hashlib
import json
import os
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import predict_protocol

ROOT = Path(__file__).resolve().parents[1]
DATA = Path(os.getenv("STOCKLANA_DATA_DIR", str(ROOT / "data"))).expanduser().resolve()
DATA.mkdir(parents=True, exist_ok=True)
DB = DATA / "predict-index.json"
HEARTBEAT = DATA / "predict-indexer-heartbeat.json"
LOCK = threading.RLock()
SYNC_LOCK = threading.Lock()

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


def event_from_transaction(cluster, market, signature, tx, market_meta=None):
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
    kind = _action_kind(names)
    exact = predict_protocol.exact_swap_economics(
        tx, market, market_meta or {}, deltas, decimals, SWAP_FEE_BPS
    ) if kind == "SWAP" else {"status":"NOT_APPLICABLE"}
    exact_gross = exact.get("grossUsdc") if exact.get("status") == "EXACT" else None
    exact_fee = exact.get("totalFee") if exact.get("status") == "EXACT" else None
    return {
        "signature": signature,
        "cluster": cfg["cluster"],
        "market": market,
        "slot": int(tx.get("slot") or 0),
        "blockTime": tx.get("blockTime"),
        "success": meta.get("err") is None,
        "kind": kind,
        "instructions": names,
        "signers": _signers(tx),
        "collateralMint": cfg["collateralMint"],
        "collateralDecimals": decimals,
        "collateralOwnerDeltasRaw": deltas,
        "collateralGrossFlowRaw": gross_raw,
        "collateralGrossFlow": exact_gross if exact_gross is not None else gross_raw / float(10 ** decimals),
        "feeEstimate": exact_fee if exact_fee is not None else ((gross_raw / float(10 ** decimals)) * SWAP_FEE_BPS / 10_000.0 if kind == "SWAP" else 0.0),
        "feeBps": SWAP_FEE_BPS,
        "feeAccounting": exact,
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
    record = markets.setdefault(market, {
        "market": market,
        "cluster": cluster,
        "events": {},
        "seenSignatures": {},
        "marketMeta": {},
        "firstIndexedAt": int(time.time() * 1000),
        "lastIndexedAt": None,
        "ledgerHead": "0" * 128,
        "historyCursor": None,
        "historyComplete": False,
    })
    record.setdefault("seenSignatures", {})
    record.setdefault("marketMeta", {})
    record.setdefault("historyCursor", None)
    record.setdefault("historyComplete", False)
    return record


def summarize_record(record):
    events = list((record or {}).get("events", {}).values())
    successful = [e for e in events if e.get("success")]
    swaps = [e for e in successful if e.get("kind") == "SWAP"]
    traders = sorted({s for e in swaps for s in (e.get("signers") or [])})
    volume = sum(float(e.get("collateralGrossFlow") or 0) for e in swaps)
    fees = sum(float(e.get("feeEstimate") or 0) for e in swaps)
    exact_fees = [e for e in swaps if (e.get("feeAccounting") or {}).get("status") == "EXACT"]
    verified_fees = [e for e in exact_fees if (e.get("feeAccounting") or {}).get("fullyReceiptVerified")]
    exact_total = sum(float((e.get("feeAccounting") or {}).get("totalFee") or 0) for e in exact_fees)
    dao_total = sum(float((e.get("feeAccounting") or {}).get("daoFee") or 0) for e in exact_fees)
    creator_total = sum(float((e.get("feeAccounting") or {}).get("creatorFee") or 0) for e in exact_fees)
    latest_receipts = [
        {
            "signature": e.get("signature"),
            "slot": e.get("slot"),
            "blockTime": e.get("blockTime"),
            "kind": e.get("kind"),
            "feeStatus": (e.get("feeAccounting") or {}).get("status"),
            "feeReceiptVerified": bool((e.get("feeAccounting") or {}).get("fullyReceiptVerified")),
        }
        for e in sorted(successful, key=lambda row:(int(row.get("slot") or 0),str(row.get("signature") or "")), reverse=True)[:5]
    ]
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
        "exactSwapFees": exact_total,
        "exactDaoFees": dao_total,
        "exactCreatorFees": creator_total,
        "exactFeeSwaps": len(exact_fees),
        "receiptVerifiedFeeSwaps": len(verified_fees),
        "latestReceipts": latest_receipts,
        "feeBps": SWAP_FEE_BPS,
        "actions": kinds,
        "firstSlot": min(slots) if slots else None,
        "lastSlot": max(slots) if slots else None,
        "firstIndexedAt": (record or {}).get("firstIndexedAt"),
        "lastIndexedAt": (record or {}).get("lastIndexedAt"),
        "ledgerHead": (record or {}).get("ledgerHead"),
        "metricStatus": "RECEIPT_DERIVED",
        "historyComplete": bool((record or {}).get("historyComplete")),
        "historyCursor": (record or {}).get("historyCursor"),
        "seenSignatures": len((record or {}).get("seenSignatures", {})),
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


def discover_markets(cluster):
    cfg = _cluster(cluster)
    rows = _rpc(cfg["cluster"], "getProgramAccounts", [
        PROGRAM_ID,
        {
            "encoding":"base64",
            "commitment":"confirmed",
            "filters":[predict_protocol.market_memcmp_filter()],
        },
    ]) or []
    discovered = []
    for row in rows:
        try:
            meta = predict_protocol.parse_market_account(((row.get("account") or {}).get("data")))
        except Exception:
            continue
        if meta.get("collateralMint") != cfg["collateralMint"]:
            continue
        discovered.append({"market":str(row.get("pubkey") or ""),"meta":meta})
    discovered.sort(key=lambda x:int((x.get("meta") or {}).get("marketId") or 0))
    with LOCK:
        db = _load()
        cluster_db = db.setdefault("clusters",{}).setdefault(cfg["cluster"],{"markets":{}})
        registry = cluster_db.setdefault("registry",{})
        for row in discovered:
            market = row["market"]
            registry[market] = {**row["meta"],"market":market,"discoveredAt":int(time.time()*1000)}
            record = _market_record(db,cfg["cluster"],market)
            record["marketMeta"] = dict(registry[market])
        cluster_db["registryUpdatedAt"] = int(time.time()*1000)
        _save(db)
    return {
        "cluster":cfg["cluster"],
        "programId":PROGRAM_ID,
        "collateralMint":cfg["collateralMint"],
        "marketCount":len(discovered),
        "markets":[{**row["meta"],"market":row["market"]} for row in discovered],
        "source":"solana-getProgramAccounts-anchor-discriminator",
    }


def registry(cluster):
    cfg=_cluster(cluster)
    db=_load()
    cluster_db=(db.get("clusters") or {}).get(cfg["cluster"]) or {}
    rows=list((cluster_db.get("registry") or {}).values())
    rows.sort(key=lambda x:int(x.get("marketId") or 0))
    return {
        "cluster":cfg["cluster"],
        "updatedAt":cluster_db.get("registryUpdatedAt"),
        "marketCount":len(rows),
        "markets":rows,
    }


def sync_discovered(cluster, full_history=False, page_size=250, max_pages=20, refresh=True):
    if not SYNC_LOCK.acquire(blocking=False):
        return {
            "cluster":_cluster(cluster)["cluster"],
            "skipped":True,
            "reason":"sync_already_running",
            "aggregate":aggregate(cluster),
            "registry":registry(cluster),
        }
    try:
        reg=discover_markets(cluster) if refresh else registry(cluster)
        markets=[row.get("market") for row in reg.get("markets") or [] if row.get("market")]
        if not markets:
            return {"cluster":_cluster(cluster)["cluster"],"requestedMarkets":0,"succeeded":0,"failed":0,"results":[],"aggregate":aggregate(cluster),"registry":reg}
        out=sync_markets(cluster,markets,full_history,page_size,max_pages)
        out["registry"]=reg
        return out
    finally:
        SYNC_LOCK.release()


def sync_market(cluster, market, max_signatures=250, before=None, advance_history_cursor=True):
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
        existing = set(record.get("seenSignatures", {}).keys()) | set(record.get("events", {}).keys())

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
        seen = record.setdefault("seenSignatures", {})
        added = 0
        ignored = 0
        for signature, tx in fetched:
            if not tx:
                continue
            seen[signature] = {"at": int(time.time() * 1000)}
            event = event_from_transaction(cfg["cluster"], market, signature, tx, record.get("marketMeta") or {})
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
        if advance_history_cursor:
            record["historyCursor"] = candidates[-1]["signature"] if candidates else record.get("historyCursor")
            if len(candidates) < max_signatures:
                record["historyComplete"] = True
        record["ledgerHead"] = _rebuild_commitments(events)
        _save(db)
        result = summarize_record(record)
        result["scan"] = record["lastScan"]
        return result


def sync_market_history(cluster, market, page_size=250, max_pages=20, reset=False):
    cfg = _cluster(cluster)
    market = str(market or "").strip()
    if not market:
        raise ValueError("missing_predict_market")
    page_size = max(1, min(MAX_PUBLIC_SIGNATURES, int(page_size or MAX_PUBLIC_SIGNATURES)))
    max_pages = max(1, min(100, int(max_pages or 20)))
    if reset:
        with LOCK:
            db = _load()
            record = _market_record(db, cfg["cluster"], market)
            record["historyCursor"] = None
            record["historyComplete"] = False
            _save(db)

    pages = []
    # Always refresh the newest page first. A completed historical backfill must
    # continue ingesting newly-arrived swaps without rewinding the history cursor.
    head = sync_market(cfg["cluster"], market, page_size, None, False)
    head_scan = head.get("scan") or {}
    pages.append({"mode":"head-refresh", **head_scan})
    with LOCK:
        db = _load()
        record = _market_record(db, cfg["cluster"], market)
        if not record.get("historyComplete") and not record.get("historyCursor"):
            returned = int(head_scan.get("returnedSignatures") or 0)
            oldest = head_scan.get("oldestReturnedSignature")
            if returned < page_size:
                record["historyComplete"] = True
            elif oldest:
                record["historyCursor"] = oldest
            _save(db)
    for _ in range(max_pages):
        with LOCK:
            db = _load()
            record = _market_record(db, cfg["cluster"], market)
            if record.get("historyComplete"):
                break
            cursor = record.get("historyCursor")
        result = sync_market(cfg["cluster"], market, page_size, cursor, True)
        pages.append({"mode":"history-backfill", **(result.get("scan") or {})})
        scan = result.get("scan") or {}
        if not scan.get("returnedSignatures") or scan.get("returnedSignatures", 0) < page_size:
            break
        next_cursor = scan.get("oldestReturnedSignature")
        if not next_cursor or next_cursor == cursor:
            break

    out = summary(cfg["cluster"], market)
    out["historyRun"] = {
        "pagesAttempted": len(pages),
        "pageSize": page_size,
        "maxPages": max_pages,
        "historyComplete": out.get("historyComplete", False),
        "cursor": out.get("historyCursor"),
        "scans": pages,
    }
    return out


def proof_readiness(payload):
    market_count = int((payload or {}).get("marketCount") or 0)
    complete = int((payload or {}).get("historyCompleteMarkets") or 0)
    swaps = int((payload or {}).get("successfulSwaps") or 0)
    exact = int((payload or {}).get("exactFeeSwaps") or 0)
    verified = int((payload or {}).get("receiptVerifiedFeeSwaps") or 0)
    worker = (payload or {}).get("worker") or {}
    if market_count == 0:
        return {"state":"NO_DATA","rank":0,"reason":"no_indexed_markets"}
    if not worker.get("healthy"):
        return {"state":"WORKER_STALE","rank":1,"reason":"worker_not_healthy"}
    if complete < market_count:
        return {"state":"INDEXING","rank":2,"reason":"market_history_incomplete"}
    if swaps == 0:
        return {"state":"RECEIPT_DERIVED","rank":3,"reason":"history_complete_no_swaps"}
    if exact < swaps or verified < exact:
        return {"state":"RECEIPT_DERIVED","rank":3,"reason":"some_swap_fees_not_fully_verified"}
    return {"state":"FULLY_VERIFIED","rank":4,"reason":"all_indexed_swap_fees_receipt_verified"}


def aggregate(cluster=None):
    rows = list_markets(cluster)
    traders = set()
    actions = {}
    receipts = []
    for row in rows:
        traders.update(row.get("uniqueSwapSignerAddresses") or [])
        for kind, count in (row.get("actions") or {}).items():
            actions[kind] = actions.get(kind, 0) + int(count or 0)
        for receipt in row.get("latestReceipts") or []:
            receipts.append({**receipt, "market": row.get("market")})
    receipts.sort(key=lambda row:(int(row.get("slot") or 0),str(row.get("signature") or "")), reverse=True)
    result = {
        "cluster": _cluster(cluster)["cluster"] if cluster else "all",
        "marketCount": len(rows),
        "historyCompleteMarkets": sum(1 for row in rows if row.get("historyComplete")),
        "indexedTransactions": sum(int(row.get("indexedTransactions") or 0) for row in rows),
        "successfulTransactions": sum(int(row.get("successfulTransactions") or 0) for row in rows),
        "successfulSwaps": sum(int(row.get("successfulSwaps") or 0) for row in rows),
        "uniqueSwapSigners": len(traders),
        "grossObservedCollateralFlow": sum(float(row.get("grossObservedCollateralFlow") or 0) for row in rows),
        "estimatedSwapFees": sum(float(row.get("estimatedSwapFees") or 0) for row in rows),
        "exactSwapFees": sum(float(row.get("exactSwapFees") or 0) for row in rows),
        "exactDaoFees": sum(float(row.get("exactDaoFees") or 0) for row in rows),
        "exactCreatorFees": sum(float(row.get("exactCreatorFees") or 0) for row in rows),
        "exactFeeSwaps": sum(int(row.get("exactFeeSwaps") or 0) for row in rows),
        "receiptVerifiedFeeSwaps": sum(int(row.get("receiptVerifiedFeeSwaps") or 0) for row in rows),
        "latestReceipts": receipts[:12],
        "worker": worker_status(),
        "feeBps": SWAP_FEE_BPS,
        "actions": actions,
        "metricStatus": "RECEIPT_DERIVED",
        "markets": rows,
    }
    result["readiness"] = proof_readiness(result)
    return result


def sync_markets(cluster, markets, full_history=False, page_size=250, max_pages=20):
    unique = []
    seen = set()
    for market in markets or []:
        value = str(market or "").strip()
        if value and value not in seen:
            seen.add(value)
            unique.append(value)
    if not unique:
        raise ValueError("missing_predict_markets")
    if len(unique) > 100:
        raise ValueError("too_many_predict_markets")
    results = []
    for market in unique:
        try:
            if full_history:
                results.append({"market": market, "ok": True, "result": sync_market_history(cluster, market, page_size, max_pages)})
            else:
                results.append({"market": market, "ok": True, "result": sync_market(cluster, market, page_size)})
        except Exception as exc:
            results.append({"market": market, "ok": False, "error": str(exc)})
    return {
        "cluster": _cluster(cluster)["cluster"],
        "requestedMarkets": len(unique),
        "succeeded": sum(1 for row in results if row.get("ok")),
        "failed": sum(1 for row in results if not row.get("ok")),
        "results": results,
        "aggregate": aggregate(cluster),
    }


def list_markets(cluster=None):
    db = _load()
    clusters = db.get("clusters") or {}
    selected = [_cluster(cluster)["cluster"]] if cluster else sorted(clusters.keys())
    rows = []
    for name in selected:
        for market, record in ((clusters.get(name) or {}).get("markets") or {}).items():
            rows.append(summarize_record(record))
    return sorted(rows, key=lambda row: int(row.get("lastIndexedAt") or 0), reverse=True)


def evidence_bundle(cluster="mainnet-beta"):
    cfg=_cluster(cluster)
    agg=aggregate(cfg["cluster"])
    reg=registry(cfg["cluster"])
    market_heads=sorted([
        {
            "market":row.get("market"),
            "ledgerHead":row.get("ledgerHead"),
            "lastSlot":row.get("lastSlot"),
            "historyComplete":bool(row.get("historyComplete")),
        }
        for row in agg.get("markets") or []
    ], key=lambda row:str(row.get("market") or ""))
    evidence={
        "version":1,
        "cluster":cfg["cluster"],
        "programId":PROGRAM_ID,
        "protocolSourceCommit":predict_protocol.SOURCE_COMMIT,
        "readiness":agg.get("readiness"),
        "aggregate":{
            "marketCount":agg.get("marketCount",0),
            "historyCompleteMarkets":agg.get("historyCompleteMarkets",0),
            "successfulSwaps":agg.get("successfulSwaps",0),
            "uniqueSwapSigners":agg.get("uniqueSwapSigners",0),
            "grossObservedCollateralFlow":agg.get("grossObservedCollateralFlow",0),
            "exactSwapFees":agg.get("exactSwapFees",0),
            "exactDaoFees":agg.get("exactDaoFees",0),
            "exactCreatorFees":agg.get("exactCreatorFees",0),
            "receiptVerifiedFeeSwaps":agg.get("receiptVerifiedFeeSwaps",0),
        },
        "marketLedgerHeads":market_heads,
        "latestReceipts":agg.get("latestReceipts") or [],
    }
    commitment=hashlib.blake2b(_canonical(evidence),digest_size=64).hexdigest()
    return {
        **evidence,
        "evidenceCommitment":commitment,
        "runtime":{
            "generatedAt":int(time.time()),
            "registryUpdatedAt":reg.get("updatedAt"),
            "worker":agg.get("worker") or {},
        },
    }


def rehydrate_from_chain(cluster="mainnet-beta", page_size=250, max_pages=20):
    cfg=_cluster(cluster)
    if not SYNC_LOCK.acquire(blocking=False):
        return {"cluster":cfg["cluster"],"ok":False,"reason":"sync_already_running"}
    try:
        reg=discover_markets(cfg["cluster"])
        markets=[row.get("market") for row in reg.get("markets") or [] if row.get("market")]
        with LOCK:
            db=_load()
            for market in markets:
                record=_market_record(db,cfg["cluster"],market)
                record["historyCursor"]=None
                record["historyComplete"]=False
            _save(db)
        results=[]
        for market in markets:
            try:
                results.append({"market":market,"ok":True,"result":sync_market_history(cfg["cluster"],market,page_size,max_pages,False)})
            except Exception as exc:
                results.append({"market":market,"ok":False,"error":str(exc)})
        bundle=evidence_bundle(cfg["cluster"])
        return {
            "cluster":cfg["cluster"],
            "ok":all(row.get("ok") for row in results),
            "markets":len(markets),
            "succeeded":sum(1 for row in results if row.get("ok")),
            "failed":sum(1 for row in results if not row.get("ok")),
            "results":results,
            "evidence":bundle,
        }
    finally:
        SYNC_LOCK.release()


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
        "fullHistoryPagination": True,
        "multiMarketFanout": True,
        "aggregateMetrics": True,
        "automaticMarketDiscovery": True,
        "exactSwapInstructionDecoding": True,
        "exactFeeSplitSemantics": "2pct USDC leg; 50/50 DAO/creator; creator-swapper retains creator half",
        "protocolSourceCommit": predict_protocol.SOURCE_COMMIT,
        "dataDir": str(DATA),
        "database": str(DB),
        "heartbeat": str(HEARTBEAT),
        "persistentStorageConfigured": bool(os.getenv("STOCKLANA_DATA_DIR")),
    }


def write_worker_heartbeat(payload):
    now = int(time.time())
    previous = {}
    if HEARTBEAT.exists():
        try:
            previous = json.loads(HEARTBEAT.read_text(encoding="utf-8"))
        except Exception:
            previous = {}
    body = {
        "service": previous.get("service") or "stocklana-predict-indexer",
        "at": now,
        "dataDir": str(DATA),
        "database": str(DB),
        **(payload or {}),
    }
    if body.get("ok"):
        body["lastSuccessAt"] = now
        body["failureStreak"] = 0
    else:
        body["lastSuccessAt"] = previous.get("lastSuccessAt")
        body["failureStreak"] = int((payload or {}).get("failureStreak") or previous.get("failureStreak") or 0)
    tmp = HEARTBEAT.with_suffix(".tmp")
    tmp.write_text(json.dumps(body, indent=2, sort_keys=True), encoding="utf-8")
    tmp.replace(HEARTBEAT)
    return body


def worker_status(max_age=180):
    if not HEARTBEAT.exists():
        return {
            "service":"stocklana-predict-indexer",
            "status":"MISSING",
            "healthy":False,
            "dataDir":str(DATA),
            "database":str(DB),
            "heartbeat":str(HEARTBEAT),
        }
    try:
        body=json.loads(HEARTBEAT.read_text(encoding="utf-8"))
    except Exception as exc:
        return {
            "service":"stocklana-predict-indexer",
            "status":"CORRUPT",
            "healthy":False,
            "error":str(exc),
            "dataDir":str(DATA),
            "database":str(DB),
            "heartbeat":str(HEARTBEAT),
        }
    now=int(time.time())
    age=max(0,now-int(body.get("at") or 0))
    last_success=body.get("lastSuccessAt")
    success_age=(max(0,now-int(last_success)) if last_success else None)
    healthy=bool(body.get("ok")) and age<=int(max_age) and success_age is not None and success_age<=int(max_age)
    status="HEALTHY" if healthy else ("FAILED" if body.get("ok") is False and age<=int(max_age) else "STALE")
    return {
        **body,
        "ageSeconds":age,
        "lastSuccessAgeSeconds":success_age,
        "healthy":healthy,
        "status":status,
        "heartbeat":str(HEARTBEAT),
    }
