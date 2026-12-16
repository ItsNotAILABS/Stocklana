export class StocklanaClient {
  constructor({ baseUrl, apiKey, fetchImpl = fetch }) {
    this.baseUrl = String(baseUrl || "").replace(/\/$/, "");
    this.apiKey = apiKey;
    this.fetch = fetchImpl;
  }
  async request(path, { method = "GET", body, headers = {} } = {}) {
    const res = await this.fetch(this.baseUrl + path, {
      method,
      headers: {
        "content-type": "application/json",
        "X-Stocklana-Key": this.apiKey,
        "X-Request-Id": globalThis.crypto?.randomUUID?.() || String(Date.now()),
        ...headers,
      },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      const err = new Error(data.error || ("stocklana_http_" + res.status));
      err.status = res.status;
      err.body = data;
      throw err;
    }
    return data;
  }
  capabilities() { return this.request("/api/v1/capabilities"); }
  prestocks() { return this.request("/api/v1/prestocks"); }
  markets() { return this.request("/api/v1/markets"); }
  predictMarkets(cluster = "mainnet-beta") {
    return this.request("/api/v1/predict/markets?cluster=" + encodeURIComponent(cluster));
  }
  predictEvidence(cluster = "mainnet-beta") {
    return this.request("/api/v1/predict/evidence?cluster=" + encodeURIComponent(cluster));
  }
  constructSwapOrder({ inputMint, outputMint, amountAtomic, taker }) {
    return this.request("/api/v1/solana/swap-order", {
      method: "POST",
      body: { inputMint, outputMint, amountAtomic, taker },
    });
  }
  createSolanaPayRequest({ recipient, amount, mint, label, message, memo }) {
    return this.request("/api/v1/solana/pay-request", {
      method: "POST",
      body: { recipient, amount, mint, label, message, memo },
    });
  }
  webhooks() { return this.request("/api/v1/webhooks"); }
  createWebhook({ url, eventTypes, description, metadata }) {
    return this.request("/api/v1/webhooks", { method: "POST", body: { url, eventTypes, description, metadata } });
  }
  disableWebhook(webhookId) {
    return this.request("/api/v1/webhooks/disable", { method: "POST", body: { webhookId } });
  }
  testWebhook(data = {}, idempotencyKey) {
    return this.request("/api/v1/webhooks/test", {
      method: "POST",
      headers: idempotencyKey ? { "Idempotency-Key": idempotencyKey } : {},
      body: { data, idempotencyKey },
    });
  }
  organization() { return this.request("/api/v1/organization"); }
  billing(period) {
    return this.request("/api/v1/billing" + (period ? "?period=" + encodeURIComponent(period) : ""));
  }
  billingExport(period) {
    return this.request("/api/v1/billing/export" + (period ? "?period=" + encodeURIComponent(period) : ""));
  }
}
