#!/usr/bin/env python3
import argparse
import json
import os
import sys
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'src'))
import predict_indexer

def main():
    p=argparse.ArgumentParser(description='Index durable PREDICT market activity from Solana receipts.')
    p.add_argument('--cluster',default='mainnet-beta',choices=['mainnet-beta','devnet'])
    p.add_argument('--market',required=True)
    p.add_argument('--max-signatures',type=int,default=250)
    p.add_argument('--before',default=None)
    p.add_argument('--full-history',action='store_true')
    p.add_argument('--max-pages',type=int,default=20)
    p.add_argument('--evidence-limit',type=int,default=25)
    a=p.parse_args()
    result=(predict_indexer.sync_market_history(a.cluster,a.market,a.max_signatures,a.max_pages) if a.full_history else predict_indexer.sync_market(a.cluster,a.market,a.max_signatures,a.before))
    evidence=predict_indexer.evidence(a.cluster,a.market,a.evidence_limit)
    print(json.dumps({'sync':result,'evidence':evidence},indent=2))

if __name__=='__main__':
    main()
