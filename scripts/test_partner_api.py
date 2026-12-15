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


# Webhook registration, signing, idempotency and delivery-receipt semantics.
import os
old_root=os.environ.get("STOCKLANA_WEBHOOK_ROOT_SECRET")
os.environ["STOCKLANA_WEBHOOK_ROOT_SECRET"]="x"*48
wh=api.create_webhook("acme-fintech","https://example.com/stocklana",["partner.test"],"test")
assert wh["webhook"]["tenant"]=="acme-fintech"
assert wh["signingSecret"].startswith("slwhsec_")
event1=api.emit_event("acme-fintech","partner.test",{"ok":True},"idem-1")
event2=api.emit_event("acme-fintech","partner.test",{"ok":True},"idem-1")
assert event1["id"]==event2["id"]
raw=api._delivery_body(event1)
ts=int(time.time())
sig=api._signature(wh["webhook"]["id"],ts,raw)
assert api.verify_webhook_signature(wh["signingSecret"],ts,raw,sig)
status=api.webhook_delivery_status("acme-fintech")
assert len(status["subscriptions"])==1
assert len(status["deliveries"])==1
api.disable_webhook("acme-fintech",wh["webhook"]["id"])
if old_root is None: os.environ.pop("STOCKLANA_WEBHOOK_ROOT_SECRET",None)
else: os.environ["STOCKLANA_WEBHOOK_ROOT_SECRET"]=old_root
print("webhook verification passed")
