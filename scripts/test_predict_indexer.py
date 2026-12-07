#!/usr/bin/env python3
import importlib.util
import json
import pathlib
import tempfile

ROOT=pathlib.Path(__file__).resolve().parents[1]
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
