"""Leverage-sized opens and collateral edits — keyless, nothing sent.

    export GMX_ACCOUNT=0xYourAccount
    python examples/07_collateral_and_leverage.py

GMX has no leverage parameter on-chain — leverage IS the size/collateral ratio, so
`plan_open(..., leverage="2.5")` computes size from collateral valued at the conservative
min oracle price. Deposits and withdrawals are zero-size orders; withdrawals are guarded
by the outcome predictor, because a floor-breaching withdrawal request does not fail
loudly on-chain — it silently CANCELS (fork-confirmed) — so the facade refuses it up
front and names the outcome instead.
"""

import os

from gmxexec import Exchange, ExchangeError
from gmxexec.units import FLOAT_PRECISION

account = os.environ.get("GMX_ACCOUNT")
if not account:
    raise SystemExit("set GMX_ACCOUNT to any funded account (read-only here)")

gmx = Exchange(account=account)   # keyless: plans only, can never send

print("Size by leverage — 0.03 ETH of collateral at 2.5x:\n")
plan = gmx.plan_open("ETH_USDC", collateral_eth="0.03", leverage="2.5", long=True)
print(plan)
implied = plan._request.size_usd30 / FLOAT_PRECISION
print(f"\n  (leverage is just the ratio: ${implied:,.2f} size on 0.03 ETH of collateral)")

# Collateral edits need a live position; on an account without one the facade refuses
# with a clear message rather than building a doomed order — shown either way:
for label, fn in (
    ("deposit 0.01 ETH more collateral", lambda: gmx.plan_deposit("ETH_USDC", collateral_eth="0.01", long=True)),
    ("withdraw 0.01 ETH of collateral", lambda: gmx.plan_withdraw("ETH_USDC", collateral_eth="0.01", long=True)),
):
    print(f"\n{label}:")
    try:
        print(fn())
    except ExchangeError as exc:
        print(f"  refused up front: {exc}")
