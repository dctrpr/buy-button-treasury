#!/usr/bin/env python3
"""
Claim $BUY creator fees from Noxa WITHOUT the Noxa website.

The Noxa "claim creator fees" button is just a frontend for one on-chain call:

    to     = 0x9efdc1a8e6e94f16a228e44f3025e1f346ee0417   (Noxa fee collector)
    data   = 0x06ec16f8 <BUY token address, 32-byte padded>
    value  = 0

The accrued WETH lands directly in the treasury on Robinhood Chain. Recovered
from the treasury's own prior self-signed claim (tx 0xec7bf7de...b7d8, 2026-07-09).

Usage:
  python3 noxa_claim.py              # dry run: simulate, show gas + WETH balance (no key needed)
  python3 noxa_claim.py --send       # sign with TREASURY_PRIVATE_KEY and broadcast

Reads TREASURY_PRIVATE_KEY from ~/.config/buybutton/treasury.env (only for --send).
"""
import os, sys, json
from pathlib import Path

try:
    import certifi
    os.environ.setdefault("SSL_CERT_FILE", certifi.where())
    os.environ.setdefault("SSL_CERT_DIR", os.path.dirname(certifi.where()))
except Exception:
    pass

from web3 import Web3

RPC        = "https://rpc.mainnet.chain.robinhood.com"
CHAIN_ID   = 4663
COLLECTOR  = Web3.to_checksum_address("0x9efdc1a8e6e94f16a228e44f3025e1f346ee0417")
BUY_TOKEN  = Web3.to_checksum_address("0x0e8720b8cd84f95b4b6696adbfa8063c4b8b94f2")
WETH       = Web3.to_checksum_address("0x0bd7d308f8e1639fab988df18a8011f41eacad73")
TREASURY   = Web3.to_checksum_address("0xCC37061a1e5B15485B425aeeb7A2bb36F93DA77e")
SELECTOR   = "0x06ec16f8"
CALLDATA   = SELECTOR + BUY_TOKEN.lower()[2:].rjust(64, "0")


def load_env():
    p = Path.home() / ".config" / "buybutton" / "treasury.env"
    if p.exists():
        for line in p.read_text().splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip())


def weth_balance(w3, who):
    # ERC20 balanceOf
    data = "0x70a08231" + who.lower()[2:].rjust(64, "0")
    raw = w3.eth.call({"to": WETH, "data": data})
    return int(raw.hex(), 16) / 1e18


def preview_claimable(w3):
    """Read-only: simulate the claim and return the WETH that would land in the treasury.
    Uses eth_simulateV1 (traceTransfers) — no state is committed, no key needed."""
    TRANSFER = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"
    try:
        res = w3.provider.make_request("eth_simulateV1", [{
            "blockStateCalls": [{"calls": [{"from": TREASURY, "to": COLLECTOR, "data": CALLDATA}]}],
            "traceTransfers": True,
        }, "latest"])
        got = 0
        for blk in res.get("result", []):
            for c in blk.get("calls", []):
                for lg in c.get("logs", []):
                    if (lg.get("address", "").lower() == WETH.lower()
                            and lg["topics"][0] == TRANSFER
                            and ("0x" + lg["topics"][2][26:]).lower() == TREASURY.lower()):
                        got += int(lg["data"], 16)
        return got / 1e18
    except Exception:
        return None


def main():
    send = "--send" in sys.argv
    w3 = Web3(Web3.HTTPProvider(RPC, request_kwargs={
        "headers": {"User-Agent": "curl/8.7.1", "Accept": "*/*",
                    "Content-Type": "application/json"}, "timeout": 30}))

    print(f"collector : {COLLECTOR}")
    print(f"token     : {BUY_TOKEN} ($BUY)")
    print(f"calldata  : {CALLDATA}")
    print(f"treasury  : {TREASURY}")

    before = weth_balance(w3, TREASURY)
    print(f"treasury WETH before : {before:.6f}")

    tx = {"from": TREASURY, "to": COLLECTOR, "value": 0, "data": CALLDATA}

    # simulate — this reverts if there's nothing claimable / call is invalid
    try:
        w3.eth.call(tx)
        gas = w3.eth.estimate_gas(tx)
        print(f"simulate  : OK (estimated gas {gas})")
    except Exception as e:
        print(f"simulate  : FAILED -> {e}")
        print("  (a revert usually means zero unclaimed fees right now, or the contract changed)")
        return

    # preview the exact claimable WETH via eth_simulateV1 (read-only, captures the transfer to us)
    claimable = preview_claimable(w3)
    if claimable is not None:
        print(f"claimable : {claimable:.6f} WETH  (to treasury, after Noxa's cut)")

    if not send:
        print("\nDRY RUN. Re-run with --send to sign with the treasury key and broadcast.")
        return

    load_env()
    pk = os.environ.get("TREASURY_PRIVATE_KEY")
    if not pk:
        print("ERROR: TREASURY_PRIVATE_KEY not found in env or ~/.config/buybutton/treasury.env")
        sys.exit(1)

    from eth_account import Account
    acct = Account.from_key(pk)
    if acct.address.lower() != TREASURY.lower():
        print(f"ERROR: key is for {acct.address}, not the treasury {TREASURY}")
        sys.exit(1)

    full = dict(tx)
    full.update({
        "from": acct.address,
        "nonce": w3.eth.get_transaction_count(acct.address),
        "chainId": CHAIN_ID,
        "gas": int(gas * 1.3),
        "maxFeePerGas": w3.eth.gas_price * 2,
        "maxPriorityFeePerGas": w3.eth.gas_price,
    })
    signed = acct.sign_transaction(full)
    h = w3.eth.send_raw_transaction(signed.raw_transaction)
    print(f"broadcast : {h.hex()}")
    rcpt = w3.eth.wait_for_transaction_receipt(h, timeout=180)
    print(f"status    : {'OK' if rcpt.status == 1 else 'REVERTED'}  (block {rcpt.blockNumber})")
    after = weth_balance(w3, TREASURY)
    print(f"treasury WETH after  : {after:.6f}")
    print(f"claimed              : {after - before:+.6f} WETH")


if __name__ == "__main__":
    main()
