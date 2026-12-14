import hashlib
import hmac
import json
import os
import secrets
import threading
import time
import uuid
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
DATA=Path(os.getenv("STOCKLANA_DATA_DIR",str(ROOT/"data"))).expanduser().resolve()
DATA.mkdir(parents=True,exist_ok=True)
DB=DATA/"partner-api.json"
LOCK=threading.RLock()

PLANS={
    "developer":{"rpm":60,"daily":10000},
    "growth":{"rpm":300,"daily":100000},
    "enterprise":{"rpm":2000,"daily":1000000},
}
DEFAULT_SCOPES=[
    "capabilities:read",
    "predict:read",
    "prestocks:read",
    "markets:read",
]

def _default():
    return {"version":1,"keys":{},"usage":{},"receipts":[],"receiptHead":"0"*128,"updatedAt":None}

def _load():
    try:
        data=json.loads(DB.read_text()) if DB.exists() else _default()
    except Exception:
        data=_default()
    base=_default();base.update(data)
    base.setdefault("keys",{});base.setdefault("usage",{});base.setdefault("receipts",[])
    base.setdefault("receiptHead","0"*128)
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
    with LOCK:
        db=_load();db["keys"][key_id]=rec;_save(db)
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

        limits=_plan(rec.get("plan"))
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
            "requestId":str(request_id or uuid.uuid4()),
            "at":now,
            "minuteUsage":minute_count+1,
            "minuteLimit":limits["rpm"],
            "dailyUsage":day_count+1,
            "dailyLimit":limits["daily"],
        })
        _save(db)
        return {
            "tenant":rec["tenant"],
            "keyId":rec["id"],
            "plan":rec["plan"],
            "scopes":rec["scopes"],
            "receipt":receipt,
            "limits":limits,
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
        "defaultScopes":DEFAULT_SCOPES,
        "receipts":"BLAKE2b-512 chained usage receipts",
        "authorityModel":"partner keys authorize API access only; wallet/provider authorization remains separate",
    }
