"""Read positions and liquidation health — keyless, read-only.

    export GMX_ACCOUNT=0xAccountToInspect
    python examples/02_read_positions_and_health.py

`liquidation()` mirrors the keeper's own isPositionLiquidatable check, so the
`distance_usd` printed here is the margin number that actually binds — not an estimate.
"""

import os

from gmxexec import Exchange
from gmxexec.units import FLOAT_PRECISION

account = os.environ.get("GMX_ACCOUNT")
if not account:
    raise SystemExit("set GMX_ACCOUNT to the account to inspect")

gmx = Exchange(account=account)

print(f"native balance: {gmx.balance_wei() / 10**18:.6f} ETH\n")

for market, long in (("ETH_USDC", True), ("ETH_USDC", False), ("ETH_WETH", True)):
    side = "long " if long else "short"
    pos = gmx.position(market, long=long)
    if pos.is_empty:
        print(f"{side} {market}: no position")
        continue
    print(f"{side} {market}: size ${pos.size_usd / FLOAT_PRECISION:,.2f}  "
          f"collateral {pos.collateral_amount / 10**18:.6f} WETH")
    liq = gmx.liquidation(market, long=long)
    print(f"  liquidatable={liq.is_liquidatable}  margin above the binding floor: "
          f"${liq.distance_usd / FLOAT_PRECISION:,.2f}")
