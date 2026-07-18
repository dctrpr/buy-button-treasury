#!/usr/bin/env python3
"""Read-only $BUY buy/sell simulation loop for Robinhood Chain.

This script never loads a private key, signs a transaction, or broadcasts one.
It obtains a live $1 BUY quote from the public route API, then calls the
Robinhood Chain QuoterV2 in reverse to estimate selling the quoted BUY amount.
"""

import argparse
import json
import time
from datetime import datetime, timezone
from decimal import Decimal, getcontext
from pathlib import Path

import requests
from web3 import Web3


getcontext().prec = 50

BUY = Web3.to_checksum_address("0x0e8720B8cD84F95b4b6696adbFA8063c4B8B94F2")
QUOTER = Web3.to_checksum_address("0x33e885ed0ec9bf04ecfb19341582aadcb4c8a9e7")
RPC_URL = "https://rpc.mainnet.chain.robinhood.com"
ROUTE_API = "https://www.hoodbuybutton.com/api/v1/routes"
BUY_DECIMALS = 18

QUOTER_ABI = [{
    "type": "function",
    "name": "quoteExactInputSingle",
    "stateMutability": "nonpayable",
    "inputs": [{
        "name": "params",
        "type": "tuple",
        "components": [
            {"name": "tokenIn", "type": "address"},
            {"name": "tokenOut", "type": "address"},
            {"name": "amountIn", "type": "uint256"},
            {"name": "fee", "type": "uint24"},
            {"name": "sqrtPriceLimitX96", "type": "uint160"},
        ],
    }],
    "outputs": [
        {"name": "amountOut", "type": "uint256"},
        {"name": "sqrtPriceX96After", "type": "uint160"},
        {"name": "initializedTicksCrossed", "type": "uint32"},
        {"name": "gasEstimate", "type": "uint256"},
    ],
}]


def decimal(value):
    return Decimal(str(value))


def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def get_buy_quote(amount_usd):
    response = requests.get(
        ROUTE_API,
        params={
            "token": BUY,
            "amount": str(amount_usd),
            "limit": "10",
            "view": "full",
        },
        headers={"Accept": "application/json"},
        timeout=25,
    )
    response.raise_for_status()
    payload = response.json()
    routes = payload.get("market", {}).get("routes", [])
    route = next((item for item in routes if item.get("simulation", {}).get("state") == "on"), None)
    if not route:
        raise RuntimeError("No executable read-only BUY quote is currently available.")
    return payload, route


def simulate_round_trip(w3, quoter, amount_usd):
    payload, route = get_buy_quote(amount_usd)
    simulation = route["simulation"]
    input_token = route["inputToken"]
    input_address = Web3.to_checksum_address(input_token["address"])
    fee = int(route["fee"])

    input_amount = decimal(simulation["inputAmount"])
    buy_output = decimal(simulation["outputAmount"])
    buy_output_raw = int(buy_output * (Decimal(10) ** BUY_DECIMALS))

    sell_output_raw, _, sell_ticks, sell_gas = quoter.functions.quoteExactInputSingle((
        BUY,
        input_address,
        buy_output_raw,
        fee,
        0,
    )).call()
    sell_output = Decimal(sell_output_raw) / (Decimal(10) ** 18)

    input_usd_price = amount_usd / input_amount
    sell_output_usd = sell_output * input_usd_price
    round_trip_loss_usd = amount_usd - sell_output_usd
    round_trip_loss_pct = round_trip_loss_usd / amount_usd * Decimal(100)

    gas_price_wei = Decimal(w3.eth.gas_price)
    buy_gas = Decimal(simulation.get("gasEstimate") or 0)
    sell_gas_decimal = Decimal(sell_gas)
    gas_native = (buy_gas + sell_gas_decimal) * gas_price_wei / (Decimal(10) ** 18)
    gas_usd = gas_native * input_usd_price

    return {
        "quotedAt": payload.get("generatedAt") or utc_now(),
        "contract": BUY,
        "pool": route.get("pair"),
        "feeBps": route.get("feeBps"),
        "inputSymbol": simulation.get("inputSymbol"),
        "inputAmount": str(input_amount),
        "amountUsd": str(amount_usd),
        "buyOutput": str(buy_output),
        "buyOutputSymbol": simulation.get("outputSymbol"),
        "buyRouteCostPct": simulation.get("routeCostPct"),
        "sellOutput": str(sell_output),
        "sellOutputSymbol": input_token.get("symbol"),
        "sellOutputUsd": str(sell_output_usd),
        "roundTripLossUsd": str(round_trip_loss_usd),
        "roundTripLossPct": str(round_trip_loss_pct),
        "buyGasEstimate": int(buy_gas),
        "sellGasEstimate": int(sell_gas_decimal),
        "gasPriceWei": int(gas_price_wei),
        "estimatedRoundTripGasUsd": str(gas_usd),
        "sellInitializedTicksCrossed": int(sell_ticks),
        "broadcast": False,
    }


def print_result(index, count, result):
    print(
        f"[{index}/{count}] ${result['amountUsd']} -> "
        f"{Decimal(result['buyOutput']):,.6f} BUY -> "
        f"${Decimal(result['sellOutputUsd']):,.6f} "
        f"| route loss {Decimal(result['roundTripLossPct']):.3f}% "
        f"| gas ~${Decimal(result['estimatedRoundTripGasUsd']):.6f}"
    )


def append_jsonl(path, result):
    if not path:
        return
    target = Path(path).expanduser()
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(result, separators=(",", ":")) + "\n")


def run_cycle(w3, quoter, quotes, amount_usd, jsonl):
    print(f"\n{utc_now()} | simulating {quotes} x ${amount_usd} BUY round trips")
    print(f"contract: {BUY}")
    print("mode: READ ONLY (no key, signature, approval, or broadcast path exists)")
    for index in range(1, quotes + 1):
        result = simulate_round_trip(w3, quoter, amount_usd)
        print_result(index, quotes, result)
        append_jsonl(jsonl, result)


def main():
    parser = argparse.ArgumentParser(description="Simulate small $BUY buys and reverse sells without signing.")
    parser.add_argument("--quotes", type=int, default=5, help="Simulations per cycle (default: 5).")
    parser.add_argument("--amount", type=Decimal, default=Decimal("1"), help="USD per simulated buy (minimum: 1).")
    parser.add_argument("--cycles", type=int, default=1, help="Number of cycles; 0 repeats forever (default: 1).")
    parser.add_argument("--interval", type=int, default=900, help="Seconds between cycles (default: 900).")
    parser.add_argument("--jsonl", help="Optional path for append-only JSONL quote logs.")
    args = parser.parse_args()

    if not 1 <= args.quotes <= 25:
        parser.error("--quotes must be between 1 and 25")
    if args.amount < Decimal("1"):
        parser.error("--amount must be at least $1 because the public route API rejects smaller inputs")
    if args.cycles < 0:
        parser.error("--cycles must be zero or greater")
    if args.interval < 15:
        parser.error("--interval must be at least 15 seconds")

    w3 = Web3(Web3.HTTPProvider(RPC_URL, request_kwargs={"timeout": 20}))
    if not w3.is_connected():
        raise SystemExit("Robinhood Chain RPC is unavailable.")
    quoter = w3.eth.contract(address=QUOTER, abi=QUOTER_ABI)

    cycle = 0
    while args.cycles == 0 or cycle < args.cycles:
        cycle += 1
        run_cycle(w3, quoter, args.quotes, args.amount, args.jsonl)
        if args.cycles != 0 and cycle >= args.cycles:
            break
        print(f"next read-only cycle in {args.interval} seconds (Ctrl-C to stop)")
        time.sleep(args.interval)


if __name__ == "__main__":
    main()
