"""Decrease outcome predictor. Pure. Before any decrease
is emitted, this models which of the contract's outcomes it will produce, so the pair
machine can BLOCK an intent whose predicted outcome differs from what the operator intended.

The corrected model. TWO refutations were needed, both now confirmed against a forked GMX
(`tests/fork/test_scenarios.py`) and pinned as permanent regressions:
  * a leverage-floor violation does NOT convert to a full close — it zeroes the withdrawal
    (`test_predictor_refutes_full_close_on_floor`); and
  * a MIN_COLLATERAL breach does NOT convert to a full close either — withdrawing ALL
    collateral zeroes the withdrawal and the partial proceeds, size untouched
    (`test_predictor_min_collateral_breach_is_zeroed`). A full close is SIZE-driven only.

  (i)   oversize            sizeDelta > size: a MarketDecrease reverts+cancels; a Limit/Stop
                            auto-caps to the position size.
  (ii)  full close          SIZE-driven only: an exact close (remaining size 0), or remaining
                            size < MIN_POSITION_SIZE_USD. A collateral breach never full-closes.
  (iii) withdrawal zeroed   the withdrawal drops remaining collateral below the sufficiency
                            floor max(MIN_COLLATERAL_USD, leverage floor) — the WITHDRAWAL is
                            zeroed and the partial decrease PROCEEDS (never a full close).
  (iv)  liquidatable        below the floor even with the withdrawal zeroed -> a
                            LiquidatablePosition execution failure.

All USD amounts are 10^30-scaled; `min_collateral_factor` is a 10^30 fraction of size.
"""

from __future__ import annotations

from enum import Enum

from .units import FLOAT_PRECISION


class DecreaseOutcome(Enum):
    PARTIAL = "partial"
    FULL_CLOSE = "full_close"
    OVERSIZE_REVERT = "oversize_revert"      # MarketDecrease, sizeDelta > size
    OVERSIZE_CAPPED = "oversize_capped"      # Limit/Stop, sizeDelta > size
    WITHDRAWAL_ZEROED = "withdrawal_zeroed"  # leverage floor -> withdrawal zeroed, partial proceeds
    WITHDRAWAL_CANCELLED = "withdrawal_cancelled"  # zero-size + floor breach -> order CANCELS
    LIQUIDATABLE = "liquidatable"            # below floor even with withdrawal zeroed


def predict_decrease(
    *,
    size_usd: int,
    collateral_usd: int,
    size_delta_usd: int,
    withdrawal_usd: int,
    is_market: bool,
    min_position_size_usd: int,
    min_collateral_usd: int,
    min_collateral_factor: int,
) -> DecreaseOutcome:
    """Predict the contract outcome of a decrease. Minimums come from live DataStore
    reads, never the config repo (OQ#2)."""
    if size_delta_usd < 0 or withdrawal_usd < 0:
        raise ValueError("size_delta_usd and withdrawal_usd cannot be negative")
    if size_delta_usd == 0 and withdrawal_usd == 0:
        raise ValueError("nothing to predict: no size cut and no withdrawal")

    # (i) oversize
    if size_delta_usd > size_usd:
        return DecreaseOutcome.OVERSIZE_REVERT if is_market else DecreaseOutcome.OVERSIZE_CAPPED

    remaining_size = size_usd - size_delta_usd    # a pure withdrawal leaves size unchanged
    # (ii) FULL CLOSE is SIZE-driven only — an exact close, or a remainder below the minimum
    # position size. A collateral breach does NOT convert to a full close (fork-confirmed):
    # it is handled below by zeroing the withdrawal.
    if remaining_size == 0 or remaining_size < min_position_size_usd:
        return DecreaseOutcome.FULL_CLOSE

    # (iii)/(iv) the withdrawal-sufficiency floor is max(MIN_COLLATERAL_USD, leverage floor).
    # If the withdrawal drops remaining collateral below it, the WITHDRAWAL is zeroed and the
    # partial proceeds; if the position is under the floor even with the withdrawal zeroed,
    # execution fails as a LiquidatablePosition.
    remaining_collateral = collateral_usd - withdrawal_usd
    leverage_floor = remaining_size * min_collateral_factor // FLOAT_PRECISION
    floor = max(min_collateral_usd, leverage_floor)
    if remaining_collateral < floor:
        if size_delta_usd == 0:
            # Fork-verified: with NOTHING else to execute, a pure withdrawal that breaches
            # the floor is not zeroed-and-proceed -- the whole order CANCELS (OrderCancelled,
            # position untouched).
            return DecreaseOutcome.WITHDRAWAL_CANCELLED
        if collateral_usd < floor:               # (iv) below floor even without the withdrawal
            return DecreaseOutcome.LIQUIDATABLE
        return DecreaseOutcome.WITHDRAWAL_ZEROED  # (iii) withdrawal zeroed, partial proceeds

    return DecreaseOutcome.PARTIAL
