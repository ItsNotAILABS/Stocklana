import hashlib
import hmac
import json
import os
import secrets
import threading
import time
import uuid
import urllib.request
import urllib.error
import calendar
import datetime
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
DATA=Path(os.getenv("STOCKLANA_DATA_DIR",str(ROOT/"data"))).expanduser().resolve()
DATA.mkdir(parents=True,exist_ok=True)
DB=DATA/"partner-api.json"
LOCK=threading.RLock()

PLANS={
    "developer":{"rpm":60,"daily":10000,"monthlyIncludedUnits":100000},
    "growth":{"rpm":300,"daily":100000,"monthlyIncludedUnits":1000000},
    "enterprise":{"rpm":2000,"daily":1000000,"monthlyIncludedUnits":10000000},
}

METER_BY_ROUTE={
    "/api/v1/capabilities":"api.request",
    "/api/v1/prestocks":"prestocks.read",
    "/api/v1/markets":"markets.read",
    "/api/v1/predict/markets":"predict.markets.read",
    "/api/v1/predict/evidence":"predict.evidence",
    "/api/v1/solana/swap-order":"solana.swap_order",
    "/api/v1/solana/pay-request":"solana.pay_request",
    "/api/v1/webhooks":"webhooks.api",
    "/api/v1/webhooks/disable":"webhooks.api",
    "/api/v1/webhooks/test":"webhooks.api",
}

PRODUCTS={
    "data":{"meters":["api.request","prestocks.read","markets.read"],"default":True},
    "predict":{"meters":["predict.markets.read","predict.evidence"],"default":True},
    "solana":{"meters":["solana.swap_order","solana.pay_request"],"default":False},
    "webhooks":{"meters":["webhooks.api","webhook.delivery"],"default":False},
}
DEFAULT_SCOPES=[
    "capabilities:read",
    "predict:read",
    "prestocks:read",
    "markets:read",
]

def _default():
    return {
        "version":1,
        "keys":{},
        "usage":{},
        "receipts":[],
        "receiptHead":"0"*128,
        "webhooks":{},
        "events":{},
        "deliveries":{},
        "deliveryReceipts":[],
        "deliveryReceiptHead":"0"*128,
        "organizations":{},
        "billingEvents":{},
        "billingReceiptHead":"0"*128,
        "updatedAt":None,
    }

def _load():
    try:
        data=json.loads(DB.read_text()) if DB.exists() else _default()
    except Exception:
        data=_default()
    base=_default();base.update(data)
    base.setdefault("keys",{});base.setdefault("usage",{});base.setdefault("receipts",[])
    base.setdefault("receiptHead","0"*128)
    base.setdefault("webhooks",{});base.setdefault("events",{});base.setdefault("deliveries",{})
    base.setdefault("deliveryReceipts",[]);base.setdefault("deliveryReceiptHead","0"*128)
    base.setdefault("organizations",{});base.setdefault("billingEvents",{});base.setdefault("billingReceiptHead","0"*128)
    return base

def _save(data):
    data["updatedAt"]=int(time.time()*1000)
    tmp=DB.with_suffix(".tmp")
    tmp.write_text(json.dumps(data,indent=2,sort_keys=True))
    tmp.replace(DB)

def _hash_key(raw):
    return hashlib.sha256(str(raw).encode()).hexdigest()

def _public(rec):
    return {k:v for k,v in rec.items() if k not in {"keyHash"}}

def _plan(name):
    return PLANS.get(str(name or "developer"),PLANS["developer"])


def _default_entitlements(plan):
    base={"data","predict"}
    if plan in {"growth","enterprise"}: base.add("solana")
    if plan=="enterprise": base.add("webhooks")
    return sorted(base)

def create_organization(tenant,display_name=None,plan="developer",entitlements=None,metadata=None):
    tenant=str(tenant or "").strip()
    if not tenant: raise ValueError("tenant_required")
    if plan not in PLANS: raise ValueError("invalid_partner_plan")
    with LOCK:
        db=_load()
        if tenant in db["organizations"]: raise ValueError("organization_exists")
        rec={
            "tenant":tenant,
            "displayName":str(display_name or tenant),
            "plan":plan,
            "entitlements":sorted(set(entitlements or _default_entitlements(plan))),
            "status":"ACTIVE",
            "createdAt":int(time.time()),
            "metadata":metadata or {},
        }
        unknown=[x for x in rec["entitlements"] if x not in PRODUCTS]
        if unknown: raise ValueError("invalid_entitlement:"+unknown[0])
        db["organizations"][tenant]=rec;_save(db);return dict(rec)

def ensure_organization(tenant,display_name=None,plan="developer"):
    with LOCK:
        db=_load();existing=db["organizations"].get(str(tenant))
    if existing:return dict(existing)
    return create_organization(tenant,display_name,plan)

def organization(tenant):
    rec=_load()["organizations"].get(str(tenant))
    if not rec: raise KeyError("organization_not_found")
    return dict(rec)

def list_organizations():
    rows=list(_load()["organizations"].values())
    return sorted(rows,key=lambda x:int(x.get("createdAt") or 0),reverse=True)

def update_organization_plan(tenant,plan,entitlements=None):
    if plan not in PLANS: raise ValueError("invalid_partner_plan")
    with LOCK:
        db=_load();rec=db["organizations"].get(str(tenant))
        if not rec: raise KeyError("organization_not_found")
        new_entitlements=sorted(set(entitlements or _default_entitlements(plan)))
        unknown=[x for x in new_entitlements if x not in PRODUCTS]
        if unknown: raise ValueError("invalid_entitlement:"+unknown[0])
        rec["plan"]=plan;rec["entitlements"]=new_entitlements;rec["updatedAt"]=int(time.time())
        for key in db["keys"].values():
            if key.get("tenant")==tenant and key.get("status")=="ACTIVE": key["plan"]=plan
        if "webhooks" not in set(new_entitlements):
            for webhook in db["webhooks"].values():
                if webhook.get("tenant")==tenant and webhook.get("status")=="ACTIVE":
                    webhook["status"]="DISABLED"
                    webhook["disabledAt"]=int(time.time())
                    webhook["disabledReason"]="product_entitlement_removed"
        _save(db);return dict(rec)

def _meter_for_route(route):
    return METER_BY_ROUTE.get(str(route),"api.request")

def _meter_product(meter):
    for product,info in PRODUCTS.items():
        if meter in info["meters"]: return product
    return "data"

def _append_billing_event(db,tenant,key_id,route,request_id,at=None,quantity=1,meter=None,source="api"):
    at=int(at or time.time())
    meter=meter or _meter_for_route(route)
    product=_meter_product(meter)
    idem=str(request_id or uuid.uuid4())
    event_key=hashlib.sha256(f"{tenant}|{meter}|{idem}|{source}".encode()).hexdigest()
    existing=db["billingEvents"].get(event_key)
    if existing:return existing
    org=db["organizations"].get(tenant)
    if not org:
        org={
            "tenant":tenant,"displayName":tenant,"plan":"developer",
            "entitlements":_default_entitlements("developer"),"status":"ACTIVE","createdAt":at,"metadata":{}
        }
        db["organizations"][tenant]=org
    if product not in set(org.get("entitlements") or []):
        raise PermissionError("partner_product_not_entitled")
    prev=db.get("billingReceiptHead") or "0"*128
    event={
        "id":"bill_"+uuid.uuid4().hex[:20],
        "tenant":tenant,
        "keyId":key_id,
        "meter":meter,
        "product":product,
        "quantity":int(quantity),
        "route":route,
        "requestId":idem,
        "source":source,
        "at":at,
        "prevCommitment":prev,
    }
    event["commitment"]=hashlib.blake2b(json.dumps(event,sort_keys=True,separators=(",",":")).encode(),digest_size=64).hexdigest()
    db["billingEvents"][event_key]=event
    db["billingReceiptHead"]=event["commitment"]
    return event

def _period_bounds(period=None):
    if period:
        year,month=[int(x) for x in str(period).split("-",1)]
    else:
        now=datetime.datetime.now(datetime.timezone.utc);year,month=now.year,now.month
    start=datetime.datetime(year,month,1,tzinfo=datetime.timezone.utc)
    last=calendar.monthrange(year,month)[1]
    end=datetime.datetime(year,month,last,23,59,59,tzinfo=datetime.timezone.utc)
    return f"{year:04d}-{month:02d}",int(start.timestamp()),int(end.timestamp())

def billing_summary(tenant,period=None):
    db=_load();org=db["organizations"].get(str(tenant))
    if not org: raise KeyError("organization_not_found")
    period,start,end=_period_bounds(period)
    events=[e for e in db["billingEvents"].values() if e.get("tenant")==tenant and start<=int(e.get("at") or 0)<=end]
    meters={}
    for event in events:
        meter=event["meter"];meters[meter]=meters.get(meter,0)+int(event.get("quantity") or 0)
    total=sum(meters.values());included=int(_plan(org.get("plan")).get("monthlyIncludedUnits") or 0)
    return {
        "tenant":tenant,"period":period,"plan":org.get("plan"),"entitlements":org.get("entitlements") or [],
        "meters":dict(sorted(meters.items())),"totalUnits":total,
        "includedUnits":included,"overageUnits":max(0,total-included),
        "billingReceiptHead":db.get("billingReceiptHead"),
    }

def billing_export(tenant,period=None):
    summary=billing_summary(tenant,period)
    db=_load();_,start,end=_period_bounds(summary["period"])
    events=sorted([
        e for e in db["billingEvents"].values()
        if e.get("tenant")==tenant and start<=int(e.get("at") or 0)<=end
    ],key=lambda x:(int(x.get("at") or 0),str(x.get("id") or "")))
    stable={
        "version":1,"tenant":tenant,"period":summary["period"],"plan":summary["plan"],
        "meters":summary["meters"],"totalUnits":summary["totalUnits"],
        "includedUnits":summary["includedUnits"],"overageUnits":summary["overageUnits"],
        "eventCommitments":[e["commitment"] for e in events],
    }
    return {
        **stable,
        "exportCommitment":hashlib.blake2b(json.dumps(stable,sort_keys=True,separators=(",",":")).encode(),digest_size=64).hexdigest(),
        "events":events,
        "pricing":"EXTERNAL_OR_CONFIGURED_BILLING_PROVIDER",
    }

def issue_key(tenant,name=None,scopes=None,plan="developer",expires_at=None,metadata=None):
    tenant=str(tenant or "").strip()
    if not tenant: raise ValueError("tenant_required")
    if plan not in PLANS: raise ValueError("invalid_partner_plan")
    scopes=sorted(set(scopes or DEFAULT_SCOPES))
    if not scopes: raise ValueError("scopes_required")
    key_id="key_"+uuid.uuid4().hex[:16]
    prefix=secrets.token_hex(4)
    raw=f"sl_live_{prefix}_{secrets.token_urlsafe(32)}"
    rec={
        "id":key_id,
        "tenant":tenant,
        "name":str(name or tenant),
        "prefix":prefix,
        "keyHash":_hash_key(raw),
        "scopes":scopes,
        "plan":plan,
        "status":"ACTIVE",
        "createdAt":int(time.time()),
        "expiresAt":int(expires_at) if expires_at else None,
        "metadata":metadata or {},
    }
    ensure_organization(tenant,name,plan)
    with LOCK:
        db=_load();org=db["organizations"].get(tenant)
        rec["plan"]=org.get("plan",plan)
        db["keys"][key_id]=rec;_save(db)
    return {"apiKey":raw,"key":_public(rec),"reveal":"ONCE"}

def list_keys(tenant=None):
    db=_load()
    rows=[_public(v) for v in db["keys"].values() if not tenant or v.get("tenant")==tenant]
    return sorted(rows,key=lambda x:int(x.get("createdAt") or 0),reverse=True)

def revoke_key(key_id):
    with LOCK:
        db=_load();rec=db["keys"].get(str(key_id))
        if not rec: raise KeyError("partner_key_not_found")
        rec["status"]="REVOKED";rec["revokedAt"]=int(time.time());_save(db)
        return _public(rec)

def _lookup(raw):
    if not raw or not str(raw).startswith("sl_live_"): return None
    raw=str(raw)
    pieces=raw.split("_",3)
    if len(pieces)<4: return None
    prefix=pieces[2]
    digest=_hash_key(raw)
    for rec in _load()["keys"].values():
        if rec.get("prefix")==prefix and hmac.compare_digest(rec.get("keyHash",""),digest):
            return rec
    return None

def _scope_allowed(scopes,required):
    s=set(scopes or [])
    if "*" in s or required in s:return True
    domain=required.split(":",1)[0]+":*"
    return domain in s

def _usage_key(key_id,bucket):
    return f"{key_id}:{bucket}"

def _append_receipt(db,rec):
    prev=db.get("receiptHead") or "0"*128
    body={"prev":prev,**rec}
    commitment=hashlib.blake2b(json.dumps(body,sort_keys=True,separators=(",",":")).encode(),digest_size=64).hexdigest()
    out={**rec,"prevCommitment":prev,"commitment":commitment}
    db["receipts"].append(out)
    if len(db["receipts"])>10000: db["receipts"]=db["receipts"][-10000:]
    db["receiptHead"]=commitment
    return out

def authorize(raw_key,required_scope,route,request_id=None):
    with LOCK:
        db=_load()
        rec=None
        if raw_key and str(raw_key).startswith("sl_live_"):
            pieces=str(raw_key).split("_",3)
            prefix=pieces[2] if len(pieces)>2 else ""
            digest=_hash_key(raw_key)
            for row in db["keys"].values():
                if row.get("prefix")==prefix and hmac.compare_digest(row.get("keyHash",""),digest):
                    rec=row;break
        if not rec: raise PermissionError("partner_key_invalid")
        if rec.get("status")!="ACTIVE": raise PermissionError("partner_key_inactive")
        now=int(time.time())
        if rec.get("expiresAt") and now>=int(rec["expiresAt"]): raise PermissionError("partner_key_expired")
        if not _scope_allowed(rec.get("scopes"),required_scope): raise PermissionError("partner_scope_denied")
        org=db["organizations"].get(rec["tenant"])
        if not org:
            org={"tenant":rec["tenant"],"displayName":rec.get("name") or rec["tenant"],"plan":rec.get("plan","developer"),"entitlements":_default_entitlements(rec.get("plan","developer")),"status":"ACTIVE","createdAt":now,"metadata":{}}
            db["organizations"][rec["tenant"]]=org
        if org.get("status")!="ACTIVE": raise PermissionError("partner_organization_inactive")
        meter=_meter_for_route(route);product=_meter_product(meter)
        if product not in set(org.get("entitlements") or []): raise PermissionError("partner_product_not_entitled")

        request_id=str(request_id or uuid.uuid4())
        existing=next((r for r in reversed(db["receipts"]) if r.get("keyId")==rec["id"] and r.get("route")==route and r.get("requestId")==request_id),None)
        if existing:
            return {"tenant":rec["tenant"],"keyId":rec["id"],"plan":org.get("plan",rec.get("plan")),"scopes":rec["scopes"],"receipt":existing,"limits":_plan(org.get("plan",rec.get("plan"))),"idempotentReplay":True}

        limits=_plan(org.get("plan",rec.get("plan")))
        minute=str(now//60);day=str(now//86400)
        minute_key=_usage_key(rec["id"],"m"+minute)
        day_key=_usage_key(rec["id"],"d"+day)
        minute_count=int(db["usage"].get(minute_key,0))
        day_count=int(db["usage"].get(day_key,0))
        if minute_count>=limits["rpm"]: raise PermissionError("partner_minute_quota_exceeded")
        if day_count>=limits["daily"]: raise PermissionError("partner_daily_quota_exceeded")
        db["usage"][minute_key]=minute_count+1
        db["usage"][day_key]=day_count+1

        receipt=_append_receipt(db,{
            "id":"usage_"+uuid.uuid4().hex[:18],
            "tenant":rec["tenant"],
            "keyId":rec["id"],
            "scope":required_scope,
            "route":route,
            "requestId":request_id,
            "at":now,
            "minuteUsage":minute_count+1,
            "minuteLimit":limits["rpm"],
            "dailyUsage":day_count+1,
            "dailyLimit":limits["daily"],
        })
        billing_event=_append_billing_event(db,rec["tenant"],rec["id"],route,request_id,now)
        _save(db)
        return {
            "tenant":rec["tenant"],
            "keyId":rec["id"],
            "plan":org.get("plan",rec["plan"]),
            "scopes":rec["scopes"],
            "receipt":receipt,
            "limits":limits,
            "billingEvent":billing_event,
        }

def usage_summary(key_id):
    db=_load();rec=db["keys"].get(str(key_id))
    if not rec: raise KeyError("partner_key_not_found")
    now=int(time.time());limits=_plan(rec.get("plan"))
    minute=int(db["usage"].get(_usage_key(rec["id"],"m"+str(now//60)),0))
    day=int(db["usage"].get(_usage_key(rec["id"],"d"+str(now//86400)),0))
    receipts=[r for r in db["receipts"] if r.get("keyId")==rec["id"]][-100:]
    return {
        "key":_public(rec),
        "minute":{"used":minute,"limit":limits["rpm"],"remaining":max(0,limits["rpm"]-minute)},
        "day":{"used":day,"limit":limits["daily"],"remaining":max(0,limits["daily"]-day)},
        "receiptHead":db.get("receiptHead"),
        "recentReceipts":list(reversed(receipts)),
    }

def capabilities():
    return {
        "product":"Stocklana Infrastructure",
        "version":"v1",
        "auth":"X-Stocklana-Key",
        "keyFormat":"sl_live_<prefix>_<secret>",
        "plans":PLANS,
        "products":PRODUCTS,
        "meters":sorted(set(METER_BY_ROUTE.values())|{"webhook.delivery"}),
        "defaultScopes":DEFAULT_SCOPES,
        "receipts":"BLAKE2b-512 chained usage receipts",
        "webhooks":{
            "events":sorted(WEBHOOK_EVENT_TYPES),
            "signature":"HMAC-SHA256",
            "retryAttempts":8,
            "deliveryReceipts":"BLAKE2b-512 chained",
        },
        "authorityModel":"partner keys authorize API access only; wallet/provider authorization remains separate",
    }


WEBHOOK_EVENT_TYPES = {
    "solana.swap_order.created",
    "solana.pay_request.created",
    "predict.evidence.requested",
    "partner.test",
}

def _webhook_root():
    value=os.getenv("STOCKLANA_WEBHOOK_ROOT_SECRET","")
    if len(value)<32:
        raise ValueError("webhook_root_secret_not_configured")
    return value.encode()

def _webhook_secret(subscription_id):
    digest=hmac.new(_webhook_root(),str(subscription_id).encode(),hashlib.sha256).digest()
    return "slwhsec_"+digest.hex()

def _webhook_public(rec):
    return {k:v for k,v in rec.items() if k not in {"secretCommitment"}}

def create_webhook(tenant,url,event_types=None,description=None,metadata=None):
    tenant=str(tenant or "").strip()
    url=str(url or "").strip()
    if not tenant: raise ValueError("tenant_required")
    if not (url.startswith("https://") or (os.getenv("STOCKLANA_DEV_WEBHOOKS")=="1" and url.startswith("http://"))):
        raise ValueError("webhook_https_required")
    events=sorted(set(event_types or WEBHOOK_EVENT_TYPES))
    unknown=[x for x in events if x not in WEBHOOK_EVENT_TYPES]
    if unknown: raise ValueError("unsupported_webhook_event:"+unknown[0])
    sub_id="wh_"+uuid.uuid4().hex[:18]
    secret=_webhook_secret(sub_id)
    rec={
        "id":sub_id,
        "tenant":tenant,
        "url":url,
        "eventTypes":events,
        "description":str(description or ""),
        "status":"ACTIVE",
        "createdAt":int(time.time()),
        "metadata":metadata or {},
        "secretCommitment":hashlib.sha256(secret.encode()).hexdigest(),
    }
    with LOCK:
        db=_load();db["webhooks"][sub_id]=rec;_save(db)
    return {"webhook":_webhook_public(rec),"signingSecret":secret,"reveal":"ONCE"}

def list_webhooks(tenant):
    db=_load()
    rows=[_webhook_public(v) for v in db["webhooks"].values() if v.get("tenant")==tenant]
    return sorted(rows,key=lambda x:int(x.get("createdAt") or 0),reverse=True)

def disable_webhook(tenant,subscription_id):
    with LOCK:
        db=_load();rec=db["webhooks"].get(str(subscription_id))
        if not rec or rec.get("tenant")!=tenant: raise KeyError("webhook_not_found")
        rec["status"]="DISABLED";rec["disabledAt"]=int(time.time());_save(db)
        return _webhook_public(rec)

def _append_delivery_receipt(db,receipt):
    prev=db.get("deliveryReceiptHead") or "0"*128
    body={"prev":prev,**receipt}
    commitment=hashlib.blake2b(json.dumps(body,sort_keys=True,separators=(",",":")).encode(),digest_size=64).hexdigest()
    out={**receipt,"prevCommitment":prev,"commitment":commitment}
    db["deliveryReceipts"].append(out)
    if len(db["deliveryReceipts"])>20000: db["deliveryReceipts"]=db["deliveryReceipts"][-20000:]
    db["deliveryReceiptHead"]=commitment
    return out

def emit_event(tenant,event_type,data,idempotency_key=None):
    tenant=str(tenant or "").strip()
    if event_type not in WEBHOOK_EVENT_TYPES: raise ValueError("unsupported_webhook_event")
    event_key=str(idempotency_key or "")
    with LOCK:
        db=_load()
        if event_key:
            existing=next((e for e in db["events"].values() if e.get("tenant")==tenant and e.get("idempotencyKey")==event_key),None)
            if existing: return existing
        event_id="evt_"+uuid.uuid4().hex[:20]
        event={
            "id":event_id,
            "tenant":tenant,
            "type":event_type,
            "createdAt":int(time.time()),
            "idempotencyKey":event_key or None,
            "data":data or {},
        }
        db["events"][event_id]=event
        now=int(time.time())
        for sub in db["webhooks"].values():
            if sub.get("tenant")!=tenant or sub.get("status")!="ACTIVE": continue
            if event_type not in (sub.get("eventTypes") or []): continue
            delivery_id="del_"+uuid.uuid4().hex[:20]
            db["deliveries"][delivery_id]={
                "id":delivery_id,
                "tenant":tenant,
                "eventId":event_id,
                "webhookId":sub["id"],
                "status":"PENDING",
                "attempts":0,
                "nextAttemptAt":now,
                "createdAt":now,
                "lastError":None,
                "lastStatusCode":None,
            }
        _save(db)
        return event

def _delivery_body(event):
    return json.dumps({
        "id":event["id"],
        "type":event["type"],
        "createdAt":event["createdAt"],
        "tenant":event["tenant"],
        "data":event.get("data") or {},
    },sort_keys=True,separators=(",",":")).encode()

def _signature(subscription_id,timestamp,body):
    secret=_webhook_secret(subscription_id).encode()
    msg=str(timestamp).encode()+b"."+body
    return "v1="+hmac.new(secret,msg,hashlib.sha256).hexdigest()

def deliver_once(delivery_id,timeout=8):
    with LOCK:
        db=_load()
        delivery=db["deliveries"].get(str(delivery_id))
        if not delivery: raise KeyError("delivery_not_found")
        if delivery.get("status")=="DELIVERED": return delivery
        sub=db["webhooks"].get(delivery.get("webhookId"))
        event=db["events"].get(delivery.get("eventId"))
        if not sub or not event:
            delivery["status"]="FAILED";delivery["lastError"]="subscription_or_event_missing";_save(db);return delivery
        if sub.get("status")!="ACTIVE":
            delivery["status"]="CANCELLED";delivery["lastError"]="webhook_disabled";_save(db);return delivery
        attempt=int(delivery.get("attempts") or 0)+1
        body=_delivery_body(event)
        timestamp=int(time.time())
        signature=_signature(sub["id"],timestamp,body)
        url=sub["url"]

    status_code=None;error=None
    try:
        req=urllib.request.Request(
            url,data=body,method="POST",
            headers={
                "content-type":"application/json",
                "user-agent":"Stocklana-Webhooks/1.0",
                "X-Stocklana-Event-Id":event["id"],
                "X-Stocklana-Event-Type":event["type"],
                "X-Stocklana-Webhook-Id":sub["id"],
                "X-Stocklana-Timestamp":str(timestamp),
                "X-Stocklana-Signature":signature,
            },
        )
        with urllib.request.urlopen(req,timeout=timeout) as response:
            status_code=int(response.status)
            if status_code<200 or status_code>=300:
                error="http_"+str(status_code)
    except urllib.error.HTTPError as exc:
        status_code=int(exc.code);error="http_"+str(exc.code)
    except Exception as exc:
        error=str(exc)

    with LOCK:
        db=_load();delivery=db["deliveries"].get(str(delivery_id))
        delivery["attempts"]=attempt
        delivery["lastAttemptAt"]=int(time.time())
        delivery["lastStatusCode"]=status_code
        delivery["lastError"]=error
        if error is None and status_code is not None and 200<=status_code<300:
            delivery["status"]="DELIVERED";delivery["deliveredAt"]=int(time.time());delivery["nextAttemptAt"]=None
            try:
                billing_event=_append_billing_event(db,delivery["tenant"],None,"webhook.delivery",delivery["id"],delivery["deliveredAt"],1,"webhook.delivery","webhook")
                delivery["billingEventCommitment"]=billing_event["commitment"]
                delivery["billingMeterError"]=None
            except Exception as billing_exc:
                delivery["billingMeterError"]=str(billing_exc)
        elif attempt>=8:
            delivery["status"]="DEAD_LETTER";delivery["nextAttemptAt"]=None
        else:
            delivery["status"]="RETRY"
            delay=min(3600,15*(2**min(attempt-1,8)))
            delivery["nextAttemptAt"]=int(time.time())+delay
        receipt=_append_delivery_receipt(db,{
            "id":"drcpt_"+uuid.uuid4().hex[:18],
            "deliveryId":delivery["id"],
            "eventId":delivery["eventId"],
            "webhookId":delivery["webhookId"],
            "tenant":delivery["tenant"],
            "attempt":attempt,
            "status":delivery["status"],
            "httpStatus":status_code,
            "at":int(time.time()),
            "error":error,
        })
        delivery["lastReceiptCommitment"]=receipt["commitment"]
        _save(db)
        return dict(delivery)

def deliver_pending(limit=50):
    now=int(time.time())
    with LOCK:
        db=_load()
        ids=[
            d["id"] for d in db["deliveries"].values()
            if d.get("status") in {"PENDING","RETRY"}
            and int(d.get("nextAttemptAt") or 0)<=now
        ][:max(1,min(500,int(limit)))]
    out=[]
    for delivery_id in ids:
        try: out.append(deliver_once(delivery_id))
        except Exception as exc: out.append({"id":delivery_id,"status":"ERROR","error":str(exc)})
    return {"attempted":len(ids),"deliveries":out}

def webhook_delivery_status(tenant,limit=100):
    db=_load()
    deliveries=[d for d in db["deliveries"].values() if d.get("tenant")==tenant]
    deliveries.sort(key=lambda x:int(x.get("createdAt") or 0),reverse=True)
    receipts=[r for r in db["deliveryReceipts"] if r.get("tenant")==tenant][-max(1,min(500,int(limit))):]
    return {
        "subscriptions":list_webhooks(tenant),
        "deliveries":deliveries[:max(1,min(500,int(limit)))],
        "deliveryReceiptHead":db.get("deliveryReceiptHead"),
        "recentDeliveryReceipts":list(reversed(receipts)),
    }

def verify_webhook_signature(signing_secret,timestamp,body,signature,tolerance=300):
    now=int(time.time());ts=int(timestamp)
    if abs(now-ts)>int(tolerance): return False
    raw=body if isinstance(body,(bytes,bytearray)) else str(body).encode()
    expected="v1="+hmac.new(str(signing_secret).encode(),str(ts).encode()+b"."+raw,hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected,str(signature))
