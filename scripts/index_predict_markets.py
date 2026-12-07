#!/usr/bin/env python3
import argparse,json,sys
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'src'))
import predict_indexer

def main():
    p=argparse.ArgumentParser(description='Index multiple PREDICT markets and print aggregate competition metrics.')
    p.add_argument('--cluster',default='mainnet-beta',choices=['mainnet-beta','devnet'])
    p.add_argument('--market',action='append',dest='markets',required=True,help='Repeat for each market PDA.')
    p.add_argument('--full-history',action='store_true')
    p.add_argument('--page-size',type=int,default=250)
    p.add_argument('--max-pages',type=int,default=20)
    a=p.parse_args()
    out=predict_indexer.sync_markets(a.cluster,a.markets,a.full_history,a.page_size,a.max_pages)
    print(json.dumps(out,indent=2))
if __name__=='__main__':
    main()
