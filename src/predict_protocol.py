import base64
import hashlib
import struct

SOURCE_COMMIT = "d5b407b6dbb83272e7dcd5b767270d5fd64786f1"
PROGRAM_ID = "GV1FMGHRYBjQLaghE5fnGuYCuCcpdt3GD5xEX3TwN16y"
PROTOCOL_DAO = "4qXyczAr5DuBVaHUwmZT5Xt6hgQ6RwqBYcFGtrv8QEph"
SWAP_FEE_BPS = 200
SWAP_DISCRIMINATOR = bytes([248,198,158,145,225,117,135,200])
MARKET_DISCRIMINATOR = hashlib.sha256(b"account:Market").digest()[:8]
B58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"

DIRECTIONS = {
    0: "USDC_TO_YES",
    1: "USDC_TO_NO",
    2: "YES_TO_USDC",
    3: "NO_TO_USDC",
    4: "YES_TO_NO",
    5: "NO_TO_YES",
}

def b58encode(data):
    if not data:
        return ""
    n=int.from_bytes(data,"big")
    out=""
    while n:
        n,r=divmod(n,58)
        out=B58[r]+out
    pad=len(data)-len(data.lstrip(b"\0"))
    return "1"*pad+(out or "")

def b58decode(value):
    n=0
    for ch in str(value):
        n=n*58+B58.index(ch)
    raw=n.to_bytes((n.bit_length()+7)//8,"big") if n else b""
    pad=len(str(value))-len(str(value).lstrip("1"))
    return b"\0"*pad+raw

def _pk(raw):
    if len(raw)!=32:
        raise ValueError("invalid_pubkey_bytes")
    return b58encode(raw)

def parse_market_account(encoded):
    if isinstance(encoded,(list,tuple)):
        encoded=encoded[0]
    raw=base64.b64decode(encoded)
    if len(raw)<176 or raw[:8]!=MARKET_DISCRIMINATOR:
        raise ValueError("not_predict_market_account")
    off=8
    authority=_pk(raw[off:off+32]); off+=32
    market_id=struct.unpack_from("<Q",raw,off)[0]; off+=8
    collateral=_pk(raw[off:off+32]); off+=32
    yes_mint=_pk(raw[off:off+32]); off+=32
    no_mint=_pk(raw[off:off+32]); off+=32
    vault=_pk(raw[off:off+32])
    return {
        "authority":authority,
        "marketId":market_id,
        "collateralMint":collateral,
        "yesMint":yes_mint,
        "noMint":no_mint,
        "vault":vault,
    }

def market_memcmp_filter():
    return {"memcmp":{"offset":0,"bytes":b58encode(MARKET_DISCRIMINATOR)}}

def _account_keys(tx):
    rows=(((tx or {}).get("transaction") or {}).get("message") or {}).get("accountKeys") or []
    out=[]
    for row in rows:
        if isinstance(row,dict):
            out.append(str(row.get("pubkey") or ""))
        else:
            out.append(str(row))
    return out

def _iter_instructions(tx):
    msg=((tx or {}).get("transaction") or {}).get("message") or {}
    for ix in msg.get("instructions") or []:
        yield ix
    for group in ((tx or {}).get("meta") or {}).get("innerInstructions") or []:
        for ix in group.get("instructions") or []:
            yield ix

def decode_swap_instruction(tx, program_id=PROGRAM_ID):
    keys=_account_keys(tx)
    for ix in _iter_instructions(tx):
        pid=ix.get("programId")
        if not pid and ix.get("programIdIndex") is not None:
            i=int(ix["programIdIndex"])
            pid=keys[i] if 0<=i<len(keys) else None
        if str(pid or "")!=program_id or not ix.get("data"):
            continue
        try:
            raw=b58decode(ix["data"])
        except Exception:
            continue
        if len(raw)<25 or raw[:8]!=SWAP_DISCRIMINATOR:
            continue
        direction=raw[8]
        if direction not in DIRECTIONS:
            continue
        amount_in=struct.unpack_from("<Q",raw,9)[0]
        min_output=struct.unpack_from("<Q",raw,17)[0]
        accounts=[]
        for a in ix.get("accounts") or []:
            if isinstance(a,int):
                accounts.append(keys[a] if 0<=a<len(keys) else str(a))
            else:
                accounts.append(str(a))
        return {
            "direction":direction,
            "directionName":DIRECTIONS[direction],
            "amountInRaw":amount_in,
            "minOutputRaw":min_output,
            "accounts":accounts,
        }
    return None

def fee_of(amount_raw, fee_bps=SWAP_FEE_BPS):
    return int(amount_raw)*int(fee_bps)//10000

def exact_swap_economics(tx, market, market_meta, owner_collateral_deltas, decimals, fee_bps=SWAP_FEE_BPS):
    swap=decode_swap_instruction(tx)
    if not swap:
        return {"status":"UNAVAILABLE","reason":"swap_instruction_not_decoded"}
    if ((tx or {}).get("meta") or {}).get("err") is not None:
        return {
            "status":"EXACT",
            "direction":swap["directionName"],
            "grossUsdcRaw":0,
            "grossUsdc":0.0,
            "totalFeeRaw":0,
            "totalFee":0.0,
            "daoFeeRaw":0,
            "creatorFeeRaw":0,
            "reason":"transaction_failed_atomic_rollback",
        }

    direction=swap["direction"]
    if direction in (0,1):
        gross=int(swap["amountInRaw"])
    elif direction in (2,3):
        market_delta=owner_collateral_deltas.get(str(market))
        if market_delta is None or int(market_delta)>=0:
            return {
                "status":"UNAVAILABLE",
                "direction":swap["directionName"],
                "reason":"market_vault_owner_delta_missing",
                "amountInRaw":swap["amountInRaw"],
            }
        gross=abs(int(market_delta))
    else:
        gross=0

    fee=fee_of(gross,fee_bps) if direction in (0,1,2,3) else 0
    dao=fee//2
    creator=fee-dao
    dao_observed=int(owner_collateral_deltas.get(PROTOCOL_DAO,0))
    authority=str((market_meta or {}).get("authority") or "")
    signers=[]
    for row in ((((tx or {}).get("transaction") or {}).get("message") or {}).get("accountKeys") or []):
        if isinstance(row,dict) and row.get("signer") and row.get("pubkey"):
            signers.append(str(row["pubkey"]))
    creator_is_signer=bool(authority and authority in signers)
    creator_observed=int(owner_collateral_deltas.get(authority,0)) if authority else 0

    dao_verified=(dao==0 and dao_observed==0) or dao_observed==dao
    if creator_is_signer:
        creator_verified=True
        creator_mode="RETAINED_BY_CREATOR_SWAPPER"
    else:
        creator_verified=(creator==0 and creator_observed==0) or creator_observed==creator
        creator_mode="TRANSFERRED_TO_CREATOR_ATA"

    scale=float(10**int(decimals or 0))
    return {
        "status":"EXACT",
        "source":"PREDICT_SWAP_INSTRUCTION+TOKEN_BALANCE_DELTAS",
        "protocolSourceCommit":SOURCE_COMMIT,
        "direction":swap["directionName"],
        "amountInRaw":swap["amountInRaw"],
        "minOutputRaw":swap["minOutputRaw"],
        "grossUsdcRaw":gross,
        "grossUsdc":gross/scale,
        "totalFeeRaw":fee,
        "totalFee":fee/scale,
        "daoFeeRaw":dao,
        "daoFee":dao/scale,
        "creatorFeeRaw":creator,
        "creatorFee":creator/scale,
        "daoObservedRaw":dao_observed,
        "creatorObservedRaw":creator_observed,
        "creatorMode":creator_mode,
        "daoVerified":dao_verified,
        "creatorVerified":creator_verified,
        "fullyReceiptVerified":bool(dao_verified and creator_verified),
        "feeBps":int(fee_bps),
    }
