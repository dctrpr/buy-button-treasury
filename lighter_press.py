#!/usr/bin/env python3
"""
Open / extend the button's HOOD long on LIGHTER (Robinhood's own perp partner).
Market 108 (HOOD), account 733049. Sets low leverage so the position sits far
from liquidation, then market-buys with available collateral. Never sells.

Reads secrets from ~/.config/buybutton/treasury.env (LIGHTER_*). Nothing here
touches Hyperliquid — the HL position stays open untouched (the button never sells).
"""
import os, sys, time, math, asyncio, inspect
from pathlib import Path
import requests, certifi

# macOS python.org builds ship without CA certs on the aiohttp path — point at certifi
os.environ.setdefault("SSL_CERT_FILE", certifi.where())
os.environ.setdefault("SSL_CERT_DIR", os.path.dirname(certifi.where()))

MARKET = 108           # HOOD perp on Lighter
SZ_DEC = 3             # supported_size_decimals
PX_DEC = 3             # supported_price_decimals
MIN_NOTIONAL = 10.0    # Lighter min quote
BUFFER = 0.93          # use most of collateral; small cushion so the 1x order never bounces
LEVERAGE = 1           # 1x -> liquidation pushed far away ("can't be liquidated")


def load_env():
    p = Path.home() / ".config" / "buybutton" / "treasury.env"
    for line in p.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip())


async def maybe(x):
    return await x if inspect.isawaitable(x) else x


def api(url, path):
    return requests.get(url + path, timeout=20).json()


def hood_price(url):
    d = api(url, "/api/v1/orderBookDetails?market_id=%d" % MARKET)
    o = d.get("order_book_details", d)
    o = o[0] if isinstance(o, list) else o
    return float(o["last_trade_price"])


def account_state(url, acc):
    d = api(url, "/api/v1/account?by=index&value=%d" % acc)
    a = d["accounts"][0] if d.get("accounts") else {}
    coll = float(a.get("collateral") or 0)
    pos = None
    for p in (a.get("positions") or []):
        if int(p.get("market_id", -1)) == MARKET and float(p.get("position", 0) or 0) != 0:
            pos = p
    return coll, pos


def show(url, acc):
    coll, pos = account_state(url, acc)
    print(f"  collateral: ${coll:,.2f}")
    if pos:
        sz = float(pos.get("position", 0))
        print(f"  position:   LONG {sz:g} HOOD | entry ${float(pos.get('avg_entry_price',0)):.2f} "
              f"| liq ${float(pos.get('liquidation_price',0) or 0):.2f} | uPnL ${float(pos.get('unrealized_pnl',0) or 0):+.2f}")
    else:
        print("  position:   none yet — the button has not pressed itself on Lighter")


async def main():
    load_env()
    import lighter
    url = os.environ["LIGHTER_BASE_URL"]
    acc = int(os.environ["LIGHTER_ACCOUNT_INDEX"])
    ki = int(os.environ["LIGHTER_API_KEY_INDEX"])
    pk = os.environ["LIGHTER_API_KEY_PRIVATE"]

    print(f"Lighter account {acc}, key slot {ki}\n== before ==")
    show(url, acc)

    dry = "--run" not in sys.argv
    px = hood_price(url)
    coll, _ = account_state(url, acc)
    budget = coll * BUFFER
    if budget < MIN_NOTIONAL:
        sys.exit(f"\ncollateral ${coll:.2f} too low (need > ${MIN_NOTIONAL/BUFFER:.0f}). deposit more first.")

    size = math.floor((budget / px) * 10**SZ_DEC) / 10**SZ_DEC
    base_amount = int(round(size * 10**SZ_DEC))
    prot_px = int(round(px * 1.05 * 10**PX_DEC))          # protection price for the market buy
    print(f"\nplan: buy {size:g} HOOD (~${size*px:,.2f}) at ~${px:.2f}, {LEVERAGE}x, market {MARKET}")

    if dry:
        print("[dry-run] pass --run to execute")
        return

    c = lighter.SignerClient(url=url, account_index=acc, api_private_keys={ki: pk})
    err = await maybe(c.check_client())
    if err:
        sys.exit(f"auth failed: {err} — is API key slot {ki} registered/activated on app.lighter.xyz?")

    # low leverage so liquidation is far. isolated so it can't drag other collateral.
    try:
        lv = await maybe(c.update_leverage(MARKET, c.ISOLATED_MARGIN_MODE, LEVERAGE))
        print("leverage 1x isolated:", lv)
    except Exception as e:
        print("update_leverage note:", e)

    coi = int(time.time() * 1000) % (2**31)
    tx, resp, err = await maybe(
        c.create_market_order(MARKET, coi, base_amount, prot_px, False)  # is_ask=False => BUY
    )
    if err:
        try: await maybe(c.close())
        except Exception: pass
        sys.exit(f"order failed: {err}")
    print("order sent:", str(resp)[:200])
    try: await maybe(c.close())
    except Exception: pass

    time.sleep(3)
    print("\n== after ==")
    show(url, acc)
    print("\nthe button pressed itself on Lighter. it does not sell.")


if __name__ == "__main__":
    asyncio.run(main())
