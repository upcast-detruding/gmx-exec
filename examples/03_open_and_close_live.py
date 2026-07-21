"""A full live round trip: open a small long, hold, close it. THIS SPENDS REAL FUNDS.

    export GMX_RPC_URL=...
    export GMX_EXAMPLE_KEYFILE=~/.foundry/keystores/mywallet   # a V3 keystore YOU created
    python examples/03_open_and_close_live.py

Costs at typical Arbitrum fees: roughly $0.50–0.60 all-in for the round trip (two keeper
executions dominate; most of the escrowed execution fee is refunded). Between the two
sends you hold real market exposure. The script shows each plan and asks for a typed
confirmation before anything is broadcast — inspect-then-act is the intended workflow,
not a formality to script away.
"""

import os
import time

from gmxexec import Exchange

keyfile = os.environ.get("GMX_EXAMPLE_KEYFILE")
if not keyfile:
    raise SystemExit("set GMX_EXAMPLE_KEYFILE to a V3 keystore path (never share or commit it)")

with Exchange(keyfile=keyfile) as gmx:          # prompts for the passphrase; releases the lock on exit
    plan = gmx.plan_open("ETH_USDC", size_usd=50, collateral_eth="0.03", long=True)
    print(plan)
    if not plan.ok:
        raise SystemExit("simulation did not PASS; nothing sent")
    if input("\nType OPEN to broadcast this order (anything else aborts): ").strip() != "OPEN":
        raise SystemExit("aborted; nothing sent")

    result = plan.send()                        # rebuilds fresh, then exactly-once broadcast
    print(f"open: {result.status}  tx {result.tx_hash}")
    if not result.executed:
        raise SystemExit(f"open did not execute ({result.reason}); resolve before retrying")

    balance_after_open = gmx.balance_wei()
    print("holding 20s ...")
    time.sleep(20)

    close_plan = gmx.plan_close("ETH_USDC", long=True)
    print(close_plan)
    if input("\nType CLOSE to broadcast the full close: ").strip() != "CLOSE":
        raise SystemExit("aborted — POSITION STILL OPEN; run this script again to close it")

    result = close_plan.send()
    print(f"close: {result.status}  tx {result.tx_hash}")
    print(f"balance now: {gmx.balance_wei() / 10**18:.6f} ETH")
