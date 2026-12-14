#!/usr/bin/env python3
import importlib.util, pathlib, tempfile, time

ROOT=pathlib.Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location("partner_api",ROOT/"src"/"partner_api.py")
api=importlib.util.module_from_spec(spec); spec.loader.exec_module(api)

tmp=tempfile.TemporaryDirectory()
orig_db=api.DB
api.DB=pathlib.Path(tmp.name)/"partner-api.json"

issued=api.issue_key("acme-fintech","Acme",["capabilities:read","predict:*"],"developer")
raw=issued["apiKey"]; key=issued["key"]
assert raw.startswith("sl_live_")
assert "keyHash" not in key
assert key["tenant"]=="acme-fintech"
assert issued["reveal"]=="ONCE"

authz=api.authorize(raw,"capabilities:read","/api/v1/capabilities","req-1")
assert authz["tenant"]=="acme-fintech"
assert authz["receipt"]["requestId"]=="req-1"
assert len(authz["receipt"]["commitment"])==128

authz2=api.authorize(raw,"predict:read","/api/v1/predict/evidence","req-2")
assert authz2["receipt"]["prevCommitment"]==authz["receipt"]["commitment"]

summary=api.usage_summary(key["id"])
assert summary["minute"]["used"]==2
assert summary["day"]["used"]==2
assert summary["recentReceipts"][0]["requestId"]=="req-2"

try:
    api.authorize(raw,"solana:construct","/api/v1/solana/swap-order","req-3")
    raise AssertionError("scope denial expected")
except PermissionError as exc:
    assert "partner_scope_denied" in str(exc)

revoked=api.revoke_key(key["id"])
assert revoked["status"]=="REVOKED"
try:
    api.authorize(raw,"capabilities:read","/api/v1/capabilities","req-4")
    raise AssertionError("revoked key should fail")
except PermissionError as exc:
    assert "partner_key_inactive" in str(exc)

expired=api.issue_key("expired","Expired",["capabilities:read"],"developer",int(time.time())-1)
try:
    api.authorize(expired["apiKey"],"capabilities:read","/api/v1/capabilities","req-expired")
    raise AssertionError("expired key should fail")
except PermissionError as exc:
    assert "partner_key_expired" in str(exc)

api.DB=orig_db
tmp.cleanup()
print("partner api verification passed")
