#!/usr/bin/env python3
"""
The Buy Button treasury bot.

Does exactly one thing: takes whatever USDC is sitting idle in the treasury
wallet on Hyperliquid and extends the xyz:HOOD long at 1x cross margin.

There is intentionally no code path that reduces, closes, or shorts.
The button does not sell.

Usage:
  python3 bot.py --status              # read-only: show balance + position (no keys needed)
  python3 bot.py --press --yes         # claim idle USDC into the HOOD long

Env vars (only needed for --press):
  HL_ACCOUNT_ADDRESS   main treasury wallet address (0x...)
  HL_SECRET_KEY        agent/API wallet private key (create at app.hyperliquid.xyz/API)
"""
import argparse, json, math, os, sys, time

import requests

API = "https://api.hyperliquid.xyz"
DEX = "xyz"            # HIP-3 builder dex that lists HOOD
COIN = "xyz:HOOD"      # Robinhood Markets equity perp
SZ_DECIMALS = 3        # from meta
MARGIN_BUFFER = 0.98   # leave 2% headroom so the order never bounces
MIN_NOTIONAL = 10.0    # Hyperliquid minimum order value in USDC


def info(payload):
    r = requests.post(f"{API}/info", json=payload, timeout=20)
    r.raise_for_status()
    return r.json()


def mark_price():
    meta, ctxs = info({"type": "metaAndAssetCtxs", "dex": DEX})
    for asset, ctx in zip(meta["universe"], ctxs):
        if asset["name"] == COIN:
            return float(ctx["markPx"])
    sys.exit(f"could not find {COIN} on dex '{DEX}' — has the market moved?")


def state(address):
    return info({"type": "clearinghouseState", "user": address, "dex": DEX})


def show_status(address):
    s = state(address)
    withdrawable = float(s.get("withdrawable", 0))
    print(f"treasury:      {address}")
    print(f"idle USDC:     ${withdrawable:,.2f}")
    pos_found = False
    for ap in s.get("assetPositions", []):
        p = ap.get("position") or {}
        if p.get("coin") == COIN and float(p.get("szi", 0)) != 0:
            pos_found = True
            szi = float(p["szi"])
            print(f"position:      LONG {szi:g} HOOD")
            print(f"entry px:      ${float(p['entryPx']):,.2f}")
            print(f"value:         ${float(p['positionValue']):,.2f}")
            print(f"uPnL:          ${float(p['unrealizedPnl']):+,.2f}")
            print(f"funding paid:  ${float(p.get('cumFunding', {}).get('sinceOpen', 0)):+,.2f}")
    if not pos_found:
        print("position:      none yet — the button has not pressed itself")
    print(f"mark px:       ${mark_price():,.2f}")


def _spot_usdc(address):
    for b in info({"type": "spotClearinghouseState", "user": address}).get("balances", []):
        if b.get("coin") == "USDC":
            return float(b["total"])
    return 0.0


def _position(address):
    for ap in state(address).get("assetPositions", []):
        p = ap.get("position") or {}
        if p.get("coin") == COIN:
            return p
    return None


def press(address, secret_key, assume_yes):
    """
    Extend the permanent HOOD long, then top up isolated margin so the WHOLE
    position sits at ~1x (liquidation pushed toward zero). Signs with the
    treasury key; HOOD is isolated-margin only, and this account is a unified
    account, so spot USDC is the collateral directly (no spot->perp transfer).
    """
    from eth_account import Account
    try:
        from hyperliquid.exchange import Exchange
        from hyperliquid.utils import constants
    except ImportError:
        sys.exit("pip install -r requirements.txt first (needs hyperliquid-python-sdk)")

    px = mark_price()
    pos = _position(address)
    used = float(pos["marginUsed"]) if pos else 0.0
    # free collateral = unified spot USDC not already locked as margin
    free = _spot_usdc(address) - used
    budget = free * MARGIN_BUFFER
    if budget < MIN_NOTIONAL:
        sys.exit(f"free collateral is ${free:,.2f} — below the ${MIN_NOTIONAL} minimum. "
                 "bridge/deposit more fees first.")

    add_size = math.floor((budget / px) * 10**SZ_DECIMALS) / 10**SZ_DECIMALS
    if add_size <= 0:
        sys.exit("nothing to add after rounding.")
    print(f"free collateral ${free:,.2f} -> buying {add_size:g} HOOD (~${add_size*px:,.2f}) and topping margin to 1x")

    if not assume_yes and input("press the button? [y/N] ").strip().lower() != "y":
        sys.exit("not pressed.")

    wallet = Account.from_key(secret_key)
    try:
        ex = Exchange(wallet, constants.MAINNET_API_URL, perp_dexs=[DEX])
    except TypeError:
        sys.exit("hyperliquid-python-sdk too old for builder-dex markets — pip install -U it")

    res = ex.market_open(COIN, True, add_size, None, 0.05)  # is_buy=True. always. that's the product.
    print("order:", json.dumps(res.get("response", res))[:300])
    time.sleep(2)

    # bring the whole position to ~1x: margin should ≈ notional
    pos = _position(address)
    if pos:
        notional = float(pos["positionValue"])
        used = float(pos["marginUsed"])
        headroom = _spot_usdc(address) - used - 1.0   # keep $1 buffer
        want = min(notional - used, headroom)
        if want > 0.5:
            m = ex.update_isolated_margin(round(want, 2), COIN)
            print(f"added ${want:.2f} margin -> ~1x:", json.dumps(m.get("response", m))[:120])
    print()
    show_status(address)


def main():
    ap = argparse.ArgumentParser(description="the button only buys")
    ap.add_argument("--status", action="store_true", help="read-only status")
    ap.add_argument("--press", action="store_true", help="extend the HOOD long with idle USDC")
    ap.add_argument("--yes", action="store_true", help="skip confirmation")
    ap.add_argument("--address", default=os.environ.get("HL_ACCOUNT_ADDRESS", ""))
    args = ap.parse_args()

    if not args.address:
        sys.exit("set HL_ACCOUNT_ADDRESS or pass --address 0x...")

    if args.press:
        sk = os.environ.get("HL_SECRET_KEY", "")
        if not sk:
            sys.exit("set HL_SECRET_KEY (agent wallet key from app.hyperliquid.xyz/API)")
        press(args.address, sk, args.yes)
    else:
        show_status(args.address)


if __name__ == "__main__":
    main()
