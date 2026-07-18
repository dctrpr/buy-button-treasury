#!/usr/bin/env python3
"""
Fully automated: WETH fees -> HOOD long on Lighter. You claim on NOXA (manual);
this does everything after, then presses. Never sells.

  1. BRIDGE   WETH (Robinhood Chain 4663) -> USDC (Arbitrum)      [Relay]
  2. DEPOSIT  USDC (Arbitrum) -> Lighter account 733049           [intent address]
  3. PRESS    extend the 1x HOOD long (market 108)                [lighter_press.py]

Each step is a no-op if there's nothing to do, so it's safe to run on a schedule.
Secrets from ~/.config/buybutton/treasury.env. Nothing here can sell or close.

Usage:  python3 lighter_pipeline.py --dry-run   (plan only)
        python3 lighter_pipeline.py --run       (execute)
"""
import os, sys, time, asyncio, subprocess, importlib.util
from pathlib import Path
import certifi
os.environ.setdefault("SSL_CERT_FILE", certifi.where())
os.environ.setdefault("SSL_CERT_DIR", os.path.dirname(certifi.where()))

HERE = Path(__file__).parent
USDC_ARBITRUM = "0xaf88d065e77c8cC2239327C5EDb3A432268e5831"
ARBITRUM_RPC  = os.environ.get("ARBITRUM_RPC", "https://arb1.arbitrum.io/rpc")
LIGHTER_URL   = os.environ.get("LIGHTER_BASE_URL", "https://mainnet.zklighter.elliot.ai")
ARB_CHAIN_ID  = "42161"
MIN_DEPOSIT   = 5_000_000   # 5 USDC (6 decimals) — Lighter minimum


def load_env():
    p = Path.home() / ".config" / "buybutton" / "treasury.env"
    for line in p.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip())


def _pipe():
    spec = importlib.util.spec_from_file_location("pipeline", HERE / "pipeline.py")
    m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
    return m


async def _intent_address(from_addr, amount_raw):
    import lighter
    c = lighter.ApiClient(configuration=lighter.Configuration(host=LIGHTER_URL))
    b = lighter.BridgeApi(c)
    r = await b.create_intent_address(chain_id=ARB_CHAIN_ID, from_addr=from_addr,
                                      amount=str(amount_raw), is_external_deposit=True)
    d = r.to_dict() if hasattr(r, "to_dict") else r
    await c.close()
    return d.get("intent_address")


def _lighter_collateral():
    import requests
    a = requests.get(LIGHTER_URL + "/api/v1/account?by=index&value=733049", timeout=15).json()
    return float((a.get("accounts") or [{}])[0].get("collateral") or 0)


def deposit_to_lighter(pipe, acct, dry):
    arb = pipe.w3(ARBITRUM_RPC)
    # allow USDC a moment to land if a bridge just ran
    bal = 0
    for _ in range(6):
        bal = pipe.erc20_balance(arb, USDC_ARBITRUM, acct.address)
        if bal >= MIN_DEPOSIT:
            break
        time.sleep(10)
    if bal < MIN_DEPOSIT:
        print(f"  deposit: only ${bal/1e6:,.2f} USDC on Arbitrum (min $5) — skip")
        return False
    print(f"  deposit: ${bal/1e6:,.2f} USDC -> Lighter account 733049")
    if dry:
        print("  [dry-run] would create intent address + transfer USDC to it")
        return True

    intent = asyncio.run(_intent_address(acct.address, bal))
    if not intent:
        sys.exit("  could not get Lighter intent address")
    print(f"  intent address: {intent}")
    abi = [{"constant": False, "inputs": [{"name": "to", "type": "address"},
            {"name": "amount", "type": "uint256"}], "name": "transfer",
            "outputs": [{"name": "", "type": "bool"}], "type": "function"}]
    c = arb.eth.contract(address=arb.to_checksum_address(USDC_ARBITRUM), abi=abi)
    tx = c.functions.transfer(arb.to_checksum_address(intent), bal).build_transaction(
        {"from": acct.address, "nonce": arb.eth.get_transaction_count(acct.address)})
    before = _lighter_collateral()
    pipe.send_tx(arb, acct, tx)
    target = before + (bal / 1e6) * 0.9
    print(f"  deposit sent — waiting for Lighter to credit (up to 6 min)...")
    for _ in range(24):
        time.sleep(15)
        if _lighter_collateral() >= target:
            print(f"  credited ✓ collateral now ${_lighter_collateral():,.2f}")
            return True
    print("  not credited within 6 min — funds will arrive; press will run next cycle.")
    return True


def main():
    if "--run" not in sys.argv and "--dry-run" not in sys.argv:
        sys.exit("pass --dry-run or --run")
    dry = "--run" not in sys.argv
    load_env()
    pipe = _pipe()
    from eth_account import Account
    acct = Account.from_key(os.environ["TREASURY_PRIVATE_KEY"])
    os.environ["TREASURY_ADDRESS"] = acct.address
    os.environ["HL_ACCOUNT_ADDRESS"] = acct.address
    print(f"treasury {acct.address}\n")

    print("== 1. bridge WETH (Robinhood Chain) -> USDC (Arbitrum) ==")
    try:
        pipe.bridge(acct, dry)
    except SystemExit as e:
        print(" ", e)  # e.g. below threshold — keep going to try a deposit/press

    print("\n== 2. deposit USDC (Arbitrum) -> Lighter ==")
    dep = deposit_to_lighter(pipe, acct, dry)

    print("\n== 3. press — extend the HOOD long ==")
    if dep or dry:
        cmd = [sys.executable, str(HERE / "lighter_press.py")] + (["--run"] if not dry else [])
        subprocess.run(cmd, check=False)
    else:
        print("  nothing new to press with — skipped")

    print("\ndone. the button does not sell.")


if __name__ == "__main__":
    main()
