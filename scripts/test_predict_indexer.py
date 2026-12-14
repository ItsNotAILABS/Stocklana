#!/usr/bin/env python3
import importlib.util
import json
import pathlib
import tempfile

ROOT=pathlib.Path(__file__).resolve().parents[1]
import sys
sys.path.insert(0,str(ROOT/'src'))
spec=importlib.util.spec_from_file_location('predict_indexer',ROOT/'src'/'predict_indexer.py')
idx=importlib.util.module_from_spec(spec); spec.loader.exec_module(idx)

MARKET='Market111111111111111111111111111111111111'
TRADER='Trader111111111111111111111111111111111111'
CREATOR='Creator11111111111111111111111111111111111'
USDC=idx.MAINNET_USDC

def tx(slot=123,success=True,swap=True):
    logs=[f'Program {idx.PROGRAM_ID} invoke [1]']
    logs.append('Program log: Instruction: Swap' if swap else 'Program log: Instruction: DepositLiquidity')
    logs.append(f'Program {idx.PROGRAM_ID} success')
    return {
      'slot':slot,'blockTime':1700000000,
      'transaction':{'message':{'accountKeys':[
        {'pubkey':TRADER,'signer':True,'writable':True},
        {'pubkey':MARKET,'signer':False,'writable':True}
      ]}},
      'meta':{
        'err':None if success else {'InstructionError':[0,'Custom']},
        'logMessages':logs,
        'preTokenBalances':[
          {'mint':USDC,'owner':TRADER,'uiTokenAmount':{'amount':'10000000','decimals':6}},
          {'mint':USDC,'owner':CREATOR,'uiTokenAmount':{'amount':'1000000','decimals':6}}
        ],
        'postTokenBalances':[
          {'mint':USDC,'owner':TRADER,'uiTokenAmount':{'amount':'5000000','decimals':6}},
          {'mint':USDC,'owner':CREATOR,'uiTokenAmount':{'amount':'6000000','decimals':6}}
        ]
      }
    }

e=idx.event_from_transaction('mainnet-beta',MARKET,'sig1',tx())
assert e['kind']=='SWAP'
assert e['success'] is True
assert e['signers']==[TRADER]
assert abs(e['collateralGrossFlow']-5.0)<1e-9
assert abs(e['feeEstimate']-0.1)<1e-9

lp=idx.event_from_transaction('mainnet-beta',MARKET,'sig2',tx(swap=False))
assert lp['kind']=='LIQUIDITY_DEPOSIT'
assert lp['feeEstimate']==0

failed=idx.event_from_transaction('mainnet-beta',MARKET,'sig3',tx(success=False))
assert failed['success'] is False

record={'market':MARKET,'cluster':'mainnet-beta','events':{'sig1':e,'sig2':lp,'sig3':failed},'firstIndexedAt':1,'lastIndexedAt':2,'ledgerHead':'x'}
summary=idx.summarize_record(record)
assert summary['successfulTransactions']==2
assert summary['successfulSwaps']==1
assert summary['uniqueSwapSigners']==1
assert abs(summary['grossObservedCollateralFlow']-5.0)<1e-9
assert abs(summary['estimatedSwapFees']-0.1)<1e-9

events={'sig1':dict(e),'sig2':dict(lp)}
head1=idx._rebuild_commitments(events)
head2=idx._rebuild_commitments(events)
assert head1==head2
assert events['sig1']['commitment']
assert events['sig2']['prevCommitment']

print(json.dumps({'status':'PASS','checks':12,'market':MARKET,'ledgerHead':head2},indent=2))


# Pagination/dedup invariants.
orig_rpc=idx._rpc
orig_fetch=idx._fetch_transaction
orig_db=idx.DB
import tempfile
tmp=tempfile.TemporaryDirectory()
idx.DB=pathlib.Path(tmp.name)/'predict-index.json'
pagination_calls=[]
pages={
  None:[{'signature':'p3'},{'signature':'p2'}],
  'p2':[{'signature':'p1'}],
}
def fake_rpc(cluster,method,params,timeout=18):
    assert method=='getSignaturesForAddress'
    before=(params[1] or {}).get('before')
    pagination_calls.append(before)
    return pages.get(before,[])
def fake_fetch(cluster,signature):
    slot={'p1':1,'p2':2,'p3':3}[signature]
    return signature,tx(slot=slot,success=True,swap=True)
idx._rpc=fake_rpc
idx._fetch_transaction=fake_fetch
first=idx.sync_market_history('mainnet-beta',MARKET,page_size=2,max_pages=5,reset=True)
assert first['historyComplete'] is True
assert first['indexedTransactions']==3
assert pagination_calls==[None,'p2']
again=idx.sync_market_history('mainnet-beta',MARKET,page_size=2,max_pages=5)
assert again['indexedTransactions']==3
agg=idx.aggregate('mainnet-beta')
assert agg['marketCount']==1
assert agg['successfulSwaps']==3
assert agg['uniqueSwapSigners']==1
fan=idx.sync_markets('mainnet-beta',[MARKET,MARKET],False,2,1)
assert fan['requestedMarkets']==1
assert fan['succeeded']==1
idx._rpc=orig_rpc
idx._fetch_transaction=orig_fetch
idx.DB=orig_db
tmp.cleanup()

print(json.dumps({'pagination':'PASS','calls':pagination_calls,'aggregateSwaps':agg['successfulSwaps']},indent=2))


# Exact PREDICT swap decoding + fee semantics pinned to upstream source.
import predict_protocol as proto

def exact_tx(direction=0, amount=5_000_000):
    keys=[
      {'pubkey':TRADER,'signer':True,'writable':True},
      {'pubkey':MARKET,'signer':False,'writable':True},
      {'pubkey':USDC,'signer':False,'writable':False},
      {'pubkey':'Yes11111111111111111111111111111111111111','signer':False,'writable':True},
      {'pubkey':'No111111111111111111111111111111111111111','signer':False,'writable':True},
      {'pubkey':MARKET,'signer':False,'writable':True},
      {'pubkey':'UserUsdc1111111111111111111111111111111111','signer':False,'writable':True},
      {'pubkey':'UserYes11111111111111111111111111111111111','signer':False,'writable':True},
      {'pubkey':'UserNo111111111111111111111111111111111111','signer':False,'writable':True},
      {'pubkey':proto.PROTOCOL_DAO,'signer':False,'writable':True},
      {'pubkey':CREATOR,'signer':False,'writable':True},
      {'pubkey':'TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA','signer':False,'writable':False},
      {'pubkey':proto.PROGRAM_ID,'signer':False,'writable':False},
    ]
    raw=proto.SWAP_DISCRIMINATOR+bytes([direction])+int(amount).to_bytes(8,'little')+(1).to_bytes(8,'little')
    fee=proto.fee_of(amount)
    dao=fee//2
    creator=fee-dao
    pre=[
      {'mint':USDC,'owner':TRADER,'uiTokenAmount':{'amount':'10000000','decimals':6}},
      {'mint':USDC,'owner':MARKET,'uiTokenAmount':{'amount':'1000000','decimals':6}},
      {'mint':USDC,'owner':proto.PROTOCOL_DAO,'uiTokenAmount':{'amount':'0','decimals':6}},
      {'mint':USDC,'owner':CREATOR,'uiTokenAmount':{'amount':'0','decimals':6}},
    ]
    post=[
      {'mint':USDC,'owner':TRADER,'uiTokenAmount':{'amount':str(10_000_000-amount),'decimals':6}},
      {'mint':USDC,'owner':MARKET,'uiTokenAmount':{'amount':str(1_000_000+(amount-fee)),'decimals':6}},
      {'mint':USDC,'owner':proto.PROTOCOL_DAO,'uiTokenAmount':{'amount':str(dao),'decimals':6}},
      {'mint':USDC,'owner':CREATOR,'uiTokenAmount':{'amount':str(creator),'decimals':6}},
    ]
    return {
      'slot':999,'blockTime':1700000001,
      'transaction':{'message':{'accountKeys':keys,'instructions':[{
        'programId':proto.PROGRAM_ID,
        'accounts':list(range(12)),
        'data':proto.b58encode(raw)
      }]}},
      'meta':{
        'err':None,
        'logMessages':[f'Program {proto.PROGRAM_ID} invoke [1]','Program log: Instruction: Swap',f'Program {proto.PROGRAM_ID} success'],
        'preTokenBalances':pre,
        'postTokenBalances':post
      }
    }

market_meta={'authority':CREATOR}
et=idx.event_from_transaction('mainnet-beta',MARKET,'exact1',exact_tx(),market_meta)
fa=et['feeAccounting']
assert fa['status']=='EXACT'
assert fa['grossUsdcRaw']==5_000_000
assert fa['totalFeeRaw']==100_000
assert fa['daoFeeRaw']==50_000 and fa['creatorFeeRaw']==50_000
assert fa['daoVerified'] is True and fa['creatorVerified'] is True
assert fa['fullyReceiptVerified'] is True
assert abs(et['collateralGrossFlow']-5.0)<1e-9
assert abs(et['feeEstimate']-0.1)<1e-9

# YES<->NO carries no USDC fee.
token_swap=idx.event_from_transaction('mainnet-beta',MARKET,'exact2',exact_tx(direction=4),market_meta)
assert token_swap['feeAccounting']['status']=='EXACT'
assert token_swap['feeAccounting']['totalFeeRaw']==0

print(json.dumps({
  'exactFeeSemantics':'PASS',
  'sourceCommit':proto.SOURCE_COMMIT,
  'feeRaw':fa['totalFeeRaw'],
  'daoRaw':fa['daoFeeRaw'],
  'creatorRaw':fa['creatorFeeRaw']
},indent=2))


# Completed history must still ingest newly-arrived head transactions.
orig_rpc=idx._rpc
orig_fetch=idx._fetch_transaction
orig_db=idx.DB
tmp2=tempfile.TemporaryDirectory()
idx.DB=pathlib.Path(tmp2.name)/'predict-index.json'
phase={'n':0}
def live_rpc(cluster,method,params,timeout=18):
    assert method=='getSignaturesForAddress'
    before=(params[1] or {}).get('before')
    if before:
        return []
    return ([{'signature':'live2'},{'signature':'live1'}] if phase['n'] else [{'signature':'live1'}])
def live_fetch(cluster,signature):
    slot={'live1':10,'live2':11}[signature]
    return signature,tx(slot=slot,success=True,swap=True)
idx._rpc=live_rpc
idx._fetch_transaction=live_fetch
first_live=idx.sync_market_history('mainnet-beta',MARKET,page_size=5,max_pages=2,reset=True)
assert first_live['historyComplete'] is True
assert first_live['indexedTransactions']==1
phase['n']=1
second_live=idx.sync_market_history('mainnet-beta',MARKET,page_size=5,max_pages=2)
assert second_live['historyComplete'] is True
assert second_live['indexedTransactions']==2
assert second_live['successfulSwaps']==2
idx._rpc=orig_rpc
idx._fetch_transaction=orig_fetch
idx.DB=orig_db
tmp2.cleanup()
print(json.dumps({'continuousHeadRefresh':'PASS','indexedTransactions':second_live['indexedTransactions']},indent=2))


# Global discovery sync is single-flight: overlapping cycles must not race cursors.
idx.SYNC_LOCK.acquire()
try:
    skipped=idx.sync_discovered('mainnet-beta',False,25,1,False)
    assert skipped['skipped'] is True
    assert skipped['reason']=='sync_already_running'
finally:
    idx.SYNC_LOCK.release()
print(json.dumps({'singleFlight':'PASS'},indent=2))


# Heartbeat preserves last successful cycle across later failures.
orig_hb=idx.HEARTBEAT
tmp3=tempfile.TemporaryDirectory()
idx.HEARTBEAT=pathlib.Path(tmp3.name)/'hb.json'
ok=idx.write_worker_heartbeat({'ok':True,'service':'stocklana-api','cycle':1})
assert ok['lastSuccessAt']
failed_hb=idx.write_worker_heartbeat({'ok':False,'service':'stocklana-api','cycle':2,'failureStreak':1,'error':'rpc'})
assert failed_hb['lastSuccessAt']==ok['lastSuccessAt']
status=idx.worker_status(180)
assert status['status']=='FAILED'
assert status['healthy'] is False
idx.HEARTBEAT=orig_hb
tmp3.cleanup()
print(json.dumps({'heartbeatRecovery':'PASS'},indent=2))


# Evidence bundle is deterministic over current materialized state and carries a commitment.
tmp4=tempfile.TemporaryDirectory()
orig_db=idx.DB
orig_hb=idx.HEARTBEAT
idx.DB=pathlib.Path(tmp4.name)/'predict-index.json'
idx.HEARTBEAT=pathlib.Path(tmp4.name)/'hb.json'
db=idx._default()
rec=idx._market_record(db,'mainnet-beta',MARKET)
rec['events']={'exact1':et}
rec['historyComplete']=True
rec['ledgerHead']=idx._rebuild_commitments(rec['events'])
idx._save(db)
idx.write_worker_heartbeat({'ok':True,'service':'stocklana-api'})
bundle=idx.evidence_bundle('mainnet-beta')
assert bundle['aggregate']['marketCount']==1
assert bundle['aggregate']['successfulSwaps']==1
assert len(bundle['evidenceCommitment'])==128
assert bundle['marketLedgerHeads'][0]['ledgerHead']==rec['ledgerHead']
idx.DB=orig_db
idx.HEARTBEAT=orig_hb
tmp4.cleanup()
print(json.dumps({'evidenceBundle':'PASS','commitment':bundle['evidenceCommitment']},indent=2))


# Evidence commitment must be stable across volatile runtime timestamps.
tmp5=tempfile.TemporaryDirectory()
orig_db=idx.DB
orig_hb=idx.HEARTBEAT
idx.DB=pathlib.Path(tmp5.name)/'predict-index.json'
idx.HEARTBEAT=pathlib.Path(tmp5.name)/'hb.json'
db=idx._default()
rec=idx._market_record(db,'mainnet-beta',MARKET)
rec['events']={'exact1':et}
rec['historyComplete']=True
rec['ledgerHead']=idx._rebuild_commitments(rec['events'])
idx._save(db)
idx.write_worker_heartbeat({'ok':True,'service':'stocklana-api'})
b1=idx.evidence_bundle('mainnet-beta')
time_marker=b1['runtime']['generatedAt']
idx.write_worker_heartbeat({'ok':True,'service':'stocklana-api','cycle':99})
b2=idx.evidence_bundle('mainnet-beta')
assert b1['evidenceCommitment']==b2['evidenceCommitment']
assert 'worker' not in b1
assert 'worker' in b1['runtime']
idx.DB=orig_db
idx.HEARTBEAT=orig_hb
tmp5.cleanup()
print(json.dumps({'stableEvidenceCommitment':'PASS','commitment':b1['evidenceCommitment']},indent=2))
