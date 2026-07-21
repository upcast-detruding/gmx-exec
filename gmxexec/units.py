"""The units contract for order construction: every scale in one place, and
the chain layer's conventions extended to the order fields.

Conversions happen here and only here; the type system is the first line
of defense and tests the second, and a value crossing a module boundary in the wrong
unit is a bug. The scale literals (10**30, 10**15) appear in this file and nowhere else
(`test_scale_literals_only_in_units_py`).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import NewType

FLOAT_PRECISION = 10**30          # GMX USD scale: base_units * price == USD * 1e30
FLOAT_PRECISION_SQRT = 10**15
BASIS_POINTS = 10_000

# USD, scaled by 1e30. sizeDeltaUsd, decrease minOutputAmount, collateral USD values.
Usd30 = NewType("Usd30", int)
# USD * 1e30 per token BASE UNIT, i.e. 10^(30 - decimals) per whole token.
# triggerPrice, acceptablePrice, SimulatePricesParams min/max.
Price30 = NewType("Price30", int)
# Native ETH: executionFee, sendWnt amounts, msg.value. Distinct from TokenAmount(WNT)
# even where numerically aligned — conflating them is the [C8] fee-overwrite trap.
Wei = NewType("Wei", int)


@dataclass(frozen=True)
class TokenAmount:
    """A token amount in native base units, carrying its token so a WETH amount cannot
    be passed where a USDC amount is wanted. initialCollateralDeltaAmount, claim outputs."""

    token: str
    raw: int

    def __post_init__(self) -> None:
        if not isinstance(self.raw, int) or isinstance(self.raw, bool):
            raise TypeError("TokenAmount.raw must be int (money never comes from float)")
        if self.raw < 0:
            raise ValueError("TokenAmount.raw cannot be negative")


def _reject_float(*values: object) -> None:
    for v in values:
        if isinstance(v, float):
            raise TypeError("money paths reject float; use integer base units")


def acceptable_price(mark: int, *, is_long: bool, is_increase: bool, slippage_bps: int) -> int:
    """The acceptablePrice for one order, slipped in the direction that is WORSE for the
    trader — the only safe direction. The four sign cases:

        increase long  -> +slip (won't buy above)     decrease long  -> -slip (won't sell below)
        increase short -> -slip (won't sell below)     decrease short -> +slip (won't buy above)

    i.e. sign is +1 when is_long == is_increase, else -1. One function; no call site does
    price arithmetic.
    """
    _reject_float(mark, slippage_bps)
    if mark <= 0:
        raise ValueError("mark price must be positive")
    if not 0 <= slippage_bps <= BASIS_POINTS:
        raise ValueError(f"slippage_bps out of range: {slippage_bps}")
    sign = 1 if is_long == is_increase else -1
    return mark * (BASIS_POINTS + sign * slippage_bps) // BASIS_POINTS


def eth_to_wei(amount: str) -> int:
    """Parse a decimal-string ETH amount ("0.03") to integer wei via Decimal — the money
    path never touches float. The high-level Exchange accepts amounts in this form."""
    from decimal import Decimal
    if isinstance(amount, float):
        raise TypeError("money paths reject float; pass a string like \"0.03\"")
    wei = (Decimal(str(amount)) * (Decimal(10) ** 18)).to_integral_value()
    if wei <= 0:
        raise ValueError("amount must be positive")
    return int(wei)


def price_scale_is_sane(price: int, *, decimals: int, mark: int) -> bool:
    """True if `price` is within ~10^3 of the oracle mark for that token's decimals —
    the decimals-mixup catcher. A price 12 orders of magnitude off (the
    classic 1e18-vs-1e6 slip) lands nowhere near and is refused before encoding."""
    _reject_float(price, mark)
    if mark <= 0 or price <= 0:
        return False
    ratio = price / mark
    return 1e-3 < ratio < 1e3
