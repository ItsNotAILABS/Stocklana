import json
import urllib.parse
import urllib.request
import uuid

class StocklanaClient:
    def __init__(self, base_url, api_key, timeout=20):
        self.base_url=str(base_url).rstrip("/")
        self.api_key=str(api_key)
        self.timeout=timeout

    def _request(self, path, method="GET", body=None):
        data=json.dumps(body).encode() if body is not None else None
        req=urllib.request.Request(
            self.base_url+path,
            data=data,
            method=method,
            headers={
                "content-type":"application/json",
                "X-Stocklana-Key":self.api_key,
                "X-Request-Id":str(uuid.uuid4()),
                "User-Agent":"stocklana-python/0.1",
            },
        )
        try:
            with urllib.request.urlopen(req,timeout=self.timeout) as res:
                return json.loads(res.read().decode())
        except urllib.error.HTTPError as exc:
            raw=exc.read().decode() if exc.fp else ""
            try: payload=json.loads(raw or "{}")
            except Exception: payload={"error":raw or f"http_{exc.code}"}
            raise RuntimeError(payload.get("error") or f"stocklana_http_{exc.code}") from exc

    def capabilities(self): return self._request("/api/v1/capabilities")
    def prestocks(self): return self._request("/api/v1/prestocks")
    def markets(self): return self._request("/api/v1/markets")
    def predict_markets(self, cluster="mainnet-beta"):
        return self._request("/api/v1/predict/markets?cluster="+urllib.parse.quote(cluster))
    def predict_evidence(self, cluster="mainnet-beta"):
        return self._request("/api/v1/predict/evidence?cluster="+urllib.parse.quote(cluster))
    def construct_swap_order(self, input_mint, output_mint, amount_atomic, taker):
        return self._request("/api/v1/solana/swap-order","POST",{
            "inputMint":input_mint,"outputMint":output_mint,
            "amountAtomic":int(amount_atomic),"taker":taker,
        })
    def create_solana_pay_request(self, recipient, amount, mint=None, label=None, message=None, memo=None):
        body={"recipient":recipient,"amount":amount}
        for k,v in {"mint":mint,"label":label,"message":message,"memo":memo}.items():
            if v is not None: body[k]=v
        return self._request("/api/v1/solana/pay-request","POST",body)

    def webhooks(self):
        return self._request("/api/v1/webhooks")

    def create_webhook(self, url, event_types=None, description=None, metadata=None):
        return self._request("/api/v1/webhooks","POST",{
            "url":url,"eventTypes":event_types,"description":description,"metadata":metadata
        })

    def disable_webhook(self, webhook_id):
        return self._request("/api/v1/webhooks/disable","POST",{"webhookId":webhook_id})

    def test_webhook(self, data=None, idempotency_key=None):
        return self._request("/api/v1/webhooks/test","POST",{
            "data":data or {},"idempotencyKey":idempotency_key
        })
