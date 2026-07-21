"""Plan an order against live GMX — no key, nothing sent, nothing at risk.

    export GMX_RPC_URL=...            # optional; falls back to the public Arbitrum RPC
    export GMX_ACCOUNT=0xYourAccount  # any funded account (needed for the balance-bearing sim)
    python examples/01_plan_an_order.py

The printed PASS is GMX's own execution path agreeing to the order via eth_call.
"""

import os

from gmxexec import Exchange

account = os.environ.get("GMX_ACCOUNT")
if not account:
    raise SystemExit("set GMX_ACCOUNT to any funded Arbitrum account (it is only read, never signed for)")

gmx = Exchange(account=account)   # keyless: this client can plan and read, never send

print("A $50 long on ETH/USDC with 0.03 ETH collateral:\n")
print(gmx.plan_open("ETH_USDC", size_usd=50, collateral_eth="0.03", long=True))

print("\nThe same size short — note the acceptable price slips the other way:\n")
print(gmx.plan_open("ETH_USDC", size_usd=50, collateral_eth="0.03", long=False))

print("\nAny market address works; tokens are resolved on-chain via Reader.getMarket:")
print(" ", gmx.market_tokens("ETH_WETH"))
