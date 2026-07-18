#!/usr/bin/env python3
"""
The Buy Button — automated treasury pipeline.

You claim fees manually on Noxa (WETH lands in the treasury on Robinhood Chain).
This script does everything after that, in order, then presses the button:

  1. BRIDGE + SWAP : WETH on Robinhood Chain (4663) -> USDC on Arbitrum (42161),
                     delivered to the treasury, via the Relay API.
  2. DEPOSIT       : treasury sends that native USDC to the Hyperliquid Bridge2
                     contract on Arbitrum -> credited to the treasury's HL account.
  3. PRESS         : extend the permanent 1x xyz:HOOD long with all idle USDC.

There is no step that sells, closes, or reduces anything.

Secrets are read ONLY from an env file OUTSIDE this repo:
    ~/.config/buybutton/treasury.env
        TREASURY_PRIVATE_KEY=0x...   # treasury wallet (signs bridge + deposit)
        HL_SECRET_KEY=0x...          # hyperliquid agent/API key (signs press)

Run:
    python3 pipeline.py --dry-run     # plan only, no transactions
    python3 pipeline.py --run         # execute (asks once, unless --yes)
Scheduling: see README (launchd example).
"""
import argparse, json, os, sys, time
from pathlib import Path

import requests

# ---- verified constants (checked 2026-07-05) --------------------------------
ROBINHOOD_CHAIN_ID = 4663
ARBITRUM_CHAIN_ID  = 42161
USDC_ARBITRUM      = "0xaf88d065e77c8cC2239327C5EDb3A432268e5831"   # native USDC
HL_BRIDGE2         = "0x2df1c51e09aecf9cacb7bc98cb1742757f163df7"   # HL Arbitrum deposit
RELAY_QUOTE        = "https://api.relay.link/quote"
HL_MIN_DEPOSIT     = 5.0        # USDC, below this the HL bridge eats the funds
MIN_CLAIM_USDC     = 10.0       # skip a run below this so bridge fees don't dominate

# ---- config (confirmed on-chain 2026-07-05) ---------------------------------
# WETH on Robinhood Chain = the asset Noxa pays fees in (same WETH as the $BUY pair).
WETH_ROBINHOOD = os.environ.get("WETH_ROBINHOOD", "0x0Bd7D308f8E1639FAb988df18A8011f41EAcAD73")
ROBINHOOD_RPC  = os.environ.get("ROBINHOOD_RPC",  "https://rpc.mainnet.chain.robinhood.com")
ARBITRUM_RPC   = os.environ.get("ARBITRUM_RPC",   "https://arb1.arbitrum.io/rpc")


def load_env():
    p = Path.home() / ".config" / "buybutton" / "treasury.env"
    if not p.exists():
        sys.exit(f"missing secrets file: {p}\nsee README — create it, never paste keys anywhere else.")
    for line in p.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip())


def w3(rpc):
    from web3 import Web3
    return Web3(Web3.HTTPProvider(rpc, request_kwargs={"timeout": 30}))


def erc20_balance(web3, token, owner):
    abi = [{"constant": True, "inputs": [{"name": "a", "type": "address"}],
            "name": "balanceOf", "outputs": [{"name": "", "type": "uint256"}], "type": "function"}]
    c = web3.eth.contract(address=web3.to_checksum_address(token), abi=abi)
    return c.functions.balanceOf(web3.to_checksum_address(owner)).call()


def send_tx(web3, acct, tx):
    tx.setdefault("from", acct.address)
    tx.setdefault("nonce", web3.eth.get_transaction_count(acct.address))
    tx.setdefault("chainId", web3.eth.chain_id)
    if "gasPrice" not in tx and "maxFeePerGas" not in tx:
        tx["gasPrice"] = web3.eth.gas_price
    if "gas" not in tx:
        est = dict(tx); est.pop("gas", None)
        tx["gas"] = int(web3.eth.estimate_gas(est) * 1.3)
    signed = acct.sign_transaction(tx)
    h = web3.eth.send_raw_transaction(signed.raw_transaction)
    print(f"    tx {h.hex()} — waiting…")
    r = web3.eth.wait_for_transaction_receipt(h, timeout=180)
    if r.status != 1:
        sys.exit(f"    tx reverted: {h.hex()}")
    return r


# ---- 1. bridge + swap via Relay --------------------------------------------
def bridge(acct, dry):
    if not WETH_ROBINHOOD:
        sys.exit("set WETH_ROBINHOOD (the fee token address on Robinhood Chain) in the env file.")
    src = w3(ROBINHOOD_RPC)
    bal = erc20_balance(src, WETH_ROBINHOOD, acct.address)
    human = bal / 1e18
    # rough: 1 WETH ≈ ETH price; guard uses USDC-equivalent via the quote below
    if bal == 0:
        print("  bridge: no WETH in treasury — nothing to bridge. (claim on Noxa first.)")
        return False
    print(f"  bridge: {human:.6f} WETH on Robinhood Chain -> USDC on Arbitrum")

    q = requests.post(RELAY_QUOTE, timeout=30, json={
        "user": acct.address, "recipient": acct.address,
        "originChainId": ROBINHOOD_CHAIN_ID, "destinationChainId": ARBITRUM_CHAIN_ID,
        "originCurrency": WETH_ROBINHOOD, "destinationCurrency": USDC_ARBITRUM,
        "amount": str(bal), "tradeType": "EXACT_INPUT",
        "slippageTolerance": "500",  # 5% — thin RH-chain route; 2-3% trips "Return amount is not enough"
    })
    q.raise_for_status()
    quote = q.json()
    out_usdc = float(quote.get("details", {}).get("currencyOut", {}).get("amount", 0)) / 1e6
    print(f"          quote out ≈ ${out_usdc:,.2f} USDC")
    if out_usdc < MIN_CLAIM_USDC:
        print(f"          below ${MIN_CLAIM_USDC} threshold — skipping this run.")
        return False
    if dry:
        print("          [dry-run] would execute Relay steps on Robinhood Chain")
        return True

    for step in quote.get("steps", []):
        for item in step.get("items", []):
            if step.get("kind") != "transaction":
                sys.exit(f"          unexpected Relay step kind '{step.get('kind')}' — run manually once.")
            d = item["data"]
            tx = {"to": src.to_checksum_address(d["to"]),
                  "data": d.get("data", "0x"),
                  "value": int(d.get("value", 0) or 0)}
            if d.get("maxFeePerGas"):
                tx["maxFeePerGas"] = int(d["maxFeePerGas"])
                tx["maxPriorityFeePerGas"] = int(d.get("maxPriorityFeePerGas", d["maxFeePerGas"]))
            elif d.get("gasPrice"):
                tx["gasPrice"] = int(d["gasPrice"])
            if d.get("gas"):
                tx["gas"] = int(d["gas"])
            print(f"    relay step: {step.get('id')}")
            send_tx(src, acct, tx)
        # poll completion (best-effort: the on-chain tx already landed above)
        chk = step.get("items", [{}])[0].get("check")
        endpoint = chk.get("endpoint") if isinstance(chk, dict) else chk
        if endpoint:
            if endpoint.startswith("/"):
                endpoint = "https://api.relay.link" + endpoint
            for _ in range(40):
                try:
                    st = requests.get(endpoint, timeout=20).json()
                    if str(st.get("status", "")).lower() in ("success", "complete", "filled", "done"):
                        break
                except Exception:
                    pass
                time.sleep(6)
    print("  bridge: USDC delivered to treasury on Arbitrum.")
    return True


# ---- 2. deposit USDC to Hyperliquid ----------------------------------------
def deposit(acct, dry):
    arb = w3(ARBITRUM_RPC)
    bal = erc20_balance(arb, USDC_ARBITRUM, acct.address)
    usdc = bal / 1e6
    if usdc < HL_MIN_DEPOSIT:
        print(f"  deposit: only ${usdc:,.2f} USDC on Arbitrum (min ${HL_MIN_DEPOSIT}) — skipping.")
        return False
    print(f"  deposit: sending ${usdc:,.2f} USDC -> Hyperliquid Bridge2")
    if dry:
        print("          [dry-run] would transfer USDC to the HL bridge")
        return True
    abi = [{"constant": False, "inputs": [{"name": "to", "type": "address"},
            {"name": "amount", "type": "uint256"}], "name": "transfer",
            "outputs": [{"name": "", "type": "bool"}], "type": "function"}]
    c = arb.eth.contract(address=arb.to_checksum_address(USDC_ARBITRUM), abi=abi)
    tx = c.functions.transfer(arb.to_checksum_address(HL_BRIDGE2), bal).build_transaction(
        {"from": acct.address, "nonce": arb.eth.get_transaction_count(acct.address)})
    send_tx(arb, acct, tx)
    print("  deposit: sent. HL credits the treasury account in <1 min.")
    time.sleep(45)
    return True


# ---- 3. press the button (extend the 1x HOOD long) -------------------------
def press(dry):
    print("  press: extending the 1x xyz:HOOD long with idle USDC")
    import subprocess
    cmd = [sys.executable, str(Path(__file__).with_name("bot.py")),
           "--press", "--yes", "--address", os.environ["TREASURY_ADDRESS"]]
    if dry:
        print("          [dry-run] would run:", " ".join(cmd))
        return
    subprocess.run(cmd, check=False)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--run", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--yes", action="store_true")
    args = ap.parse_args()
    if not (args.run or args.dry_run):
        ap.error("pass --dry-run or --run")

    load_env()
    from eth_account import Account
    sk = os.environ.get("TREASURY_PRIVATE_KEY")
    if sk:
        acct = Account.from_key(sk)
    elif args.dry_run and os.environ.get("TREASURY_ADDRESS"):
        # dry-run can validate the bridge route with only the public address
        class _A:
            address = __import__("web3").Web3.to_checksum_address(os.environ["TREASURY_ADDRESS"])
        acct = _A()
        print("(dry-run without key — using TREASURY_ADDRESS)")
    else:
        sys.exit("TREASURY_PRIVATE_KEY not set in the env file.")
    os.environ["TREASURY_ADDRESS"] = acct.address
    os.environ["HL_ACCOUNT_ADDRESS"] = acct.address
    print(f"treasury: {acct.address}\n")

    if args.run and not args.yes:
        if input("run the full pipeline for real? [y/N] ").strip().lower() != "y":
            sys.exit("aborted.")

    dry = args.dry_run
    print("== 1. bridge + swap ==")
    got = bridge(acct, dry)
    print("\n== 2. deposit to hyperliquid ==")
    dep = deposit(acct, dry)
    print("\n== 3. press ==")
    if dep or dry:
        press(dry)
    else:
        print("  nothing new to deposit — press skipped.")
    print("\ndone. the button does not sell.")


if __name__ == "__main__":
    main()
