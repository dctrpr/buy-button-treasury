#!/usr/bin/env python3
"""
One-shot: sweep spot USDC -> perp -> xyz builder-dex, then open the 1x HOOD long.
Signs with the TREASURY (master) key, so no agent approval is needed.
Stops and reports between each step; only opens if the dex has margin.
"""
import os, sys, time, math
from pathlib import Path
import requests

DEX="xyz"; COIN="xyz:HOOD"; SZ=3

p=Path.home()/".config"/"buybutton"/"treasury.env"
for line in p.read_text().splitlines():
    line=line.strip()
    if line and not line.startswith("#") and "=" in line:
        k,v=line.split("=",1); os.environ.setdefault(k.strip(),v.strip())

from eth_account import Account
from hyperliquid.exchange import Exchange
from hyperliquid.utils import constants

sk=os.environ["TREASURY_PRIVATE_KEY"]
w=Account.from_key(sk)
T=w.address
print("master:", T)

def info(pl): return requests.post("https://api.hyperliquid.xyz/info",json=pl,timeout=20).json()
def spot_usdc():
    for b in info({"type":"spotClearinghouseState","user":T}).get("balances",[]):
        if b["coin"]=="USDC": return float(b["total"])
    return 0.0
def perp_wd(dex=None):
    pl={"type":"clearinghouseState","user":T}
    if dex: pl["dex"]=dex
    return float(info(pl).get("withdrawable",0))
def mark():
    m,c=info({"type":"metaAndAssetCtxs","dex":DEX})
    for a,x in zip(m["universe"],c):
        if a["name"]==COIN: return float(x["markPx"])
    sys.exit("no HOOD market")

ex=Exchange(w, constants.MAINNET_API_URL, perp_dexs=[DEX])

print(f"\n[0] spot USDC ${spot_usdc():.2f} | main perp ${perp_wd():.2f} | xyz perp ${perp_wd(DEX):.2f}")

# 1. spot -> main perp
s=spot_usdc()
if s>1:
    amt=math.floor(s*100)/100
    print(f"[1] spot->perp: ${amt}")
    print("   ", ex.usd_class_transfer(amt, True))
    time.sleep(3)
print(f"    main perp now ${perp_wd():.2f}")

# 2. main perp -> xyz dex
mp=perp_wd()
if mp>1:
    amt=math.floor(mp*100)/100
    print(f"[2] perp->xyz dex: ${amt}")
    print("   ", ex.send_asset(T, "", DEX, "USDC", amt))
    time.sleep(3)
xw=perp_wd(DEX)
print(f"    xyz dex margin now ${xw:.2f}")

# 3. open 1x long
if xw<5:
    sys.exit(f"[3] xyz dex margin ${xw:.2f} < $5 — stopping before open. funds are safe in the account.")
px=mark()
size=math.floor((xw*0.98/px)*10**SZ)/10**SZ
print(f"[3] leverage 1x + market BUY {size} HOOD (~${size*px:.2f}) at ${px:.2f}")
print("   ", ex.update_leverage(1, COIN, True))
print("   ", ex.market_open(COIN, True, size, None, 0.05))
print("\ndone.")
