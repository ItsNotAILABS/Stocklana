#!/usr/bin/env python3
import argparse,json,os,sys,time
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'src'))
import predict_indexer

def run_once(args):
    started=time.time()
    out=predict_indexer.sync_discovered(
        args.cluster,
        args.full_history,
        args.page_size,
        args.max_pages,
        True,
    )
    body = {
        'ok':True,
        'at':int(time.time()),
        'durationMs':int((time.time()-started)*1000),
        'cluster':args.cluster,
        'fullHistory':bool(args.full_history),
        'aggregate':out.get('aggregate'),
        'registry':out.get('registry'),
    }
    predict_indexer.write_worker_heartbeat(body)
    return body

def main():
    p=argparse.ArgumentParser(description='Automatic PREDICT market discovery + durable indexing worker.')
    p.add_argument('--cluster',default=os.getenv('STOCKLANA_PREDICT_INDEXER_CLUSTER','mainnet-beta'),choices=['mainnet-beta','devnet'])
    p.add_argument('--full-history',action='store_true',default=os.getenv('STOCKLANA_PREDICT_FULL_HISTORY','0')=='1')
    p.add_argument('--page-size',type=int,default=int(os.getenv('STOCKLANA_PREDICT_PAGE_SIZE','250')))
    p.add_argument('--max-pages',type=int,default=int(os.getenv('STOCKLANA_PREDICT_MAX_PAGES','20')))
    p.add_argument('--watch',action='store_true')
    p.add_argument('--interval',type=int,default=int(os.getenv('STOCKLANA_PREDICT_INDEX_INTERVAL','60')))
    args=p.parse_args()

    while True:
        try:
            print(json.dumps(run_once(args),separators=(',',':')),flush=True)
        except Exception as exc:
            failure={'ok':False,'at':int(time.time()),'cluster':args.cluster,'error':str(exc)}
            predict_indexer.write_worker_heartbeat(failure)
            print(json.dumps(failure,separators=(',',':')),flush=True)
            if not args.watch:
                raise
        if not args.watch:
            return
        time.sleep(max(15,args.interval))

if __name__=='__main__':
    main()
