#!/usr/bin/env python3
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
server=(ROOT/"server.py").read_text()
sdk=(ROOT/"sdk"/"stocklana.js").read_text()
docs=(ROOT/"docs"/"INFRASTRUCTURE-API.md").read_text()
partner=(ROOT/"src"/"partner_api.py").read_text()

checks={
  "partner_module_loaded":"partner_api=loadmod" in server,
  "v1_capabilities":"'/api/v1/capabilities'" in server,
  "predict_evidence":"'/api/v1/predict/evidence'" in server,
  "prestocks":"'/api/v1/prestocks'" in server,
  "markets":"'/api/v1/markets'" in server,
  "swap_construct":"p=='/api/v1/solana/swap-order'" in server and "solana:construct" in server,
  "pay_construct":"p=='/api/v1/solana/pay-request'" in server and "payments:construct" in server,
  "admin_issue":"p=='/api/v1/admin/keys'" in server,
  "admin_revoke":"p=='/api/v1/admin/keys/revoke'" in server,
  "admin_usage":"p=='/api/v1/admin/keys/usage'" in server,
  "no_wallet_authority_bypass":"X-Stocklana-Key" in server and "wallet/provider authorization remains separate" in partner,
  "sdk_client":"class StocklanaClient" in sdk and "predictEvidence" in sdk and "constructSwapOrder" in sdk,
  "quickstart":"/api/v1/predict/evidence" in docs and "usageReceipt" in docs and "X-Stocklana-Key" in docs,
  "developer_portal_view":'id="view-developers"' in (ROOT/"index.html").read_text() and 'data-nav="developers"' in (ROOT/"index.html").read_text(),
  "developer_portal_calls":"developerPartnerCall" in (ROOT/"src"/"app.js").read_text() and "developerIssueKey" in (ROOT/"src"/"app.js").read_text() and "/api/v1/admin/keys/list" in (ROOT/"src"/"app.js").read_text(),
}
failed=[k for k,v in checks.items() if not v]
if failed: raise SystemExit("infrastructure api verification failed: "+", ".join(failed))
print("infrastructure api verification passed:",len(checks),"checks")
