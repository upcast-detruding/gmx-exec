"""the decrease four-outcome predictor. Pure."""

import pytest

from gmxexec.predict import DecreaseOutcome as O
from gmxexec.predict import predict_decrease

USD = 10**30
MIN_POS = 1 * USD          # MIN_POSITION_SIZE_USD (live DataStore read, $1)
MIN_COLL = 1 * USD         # MIN_COLLATERAL_USD ($1)
FACTOR = 5 * 10**28        # min_collateral_factor 0.05 (a 20x leverage ceiling)

CLEAN_PARTIAL = {O.PARTIAL, O.WITHDRAWAL_ZEROED}


def predict(**over):
    kw = dict(size_usd=1000 * USD, collateral_usd=200 * USD, size_delta_usd=500 * USD,
              withdrawal_usd=0, is_market=True, min_position_size_usd=MIN_POS,
              min_collateral_usd=MIN_COLL, min_collateral_factor=FACTOR)
    kw.update(over)
    return predict_decrease(**kw)


def test_clean_partial():
    assert predict() is O.PARTIAL


def test_full_close_on_exact_size():
    assert predict(size_delta_usd=1000 * USD) is O.FULL_CLOSE


def test_oversize_market_reverts_limit_caps():
    assert predict(size_delta_usd=1500 * USD) is O.OVERSIZE_REVERT
    assert predict(size_delta_usd=1500 * USD, is_market=False) is O.OVERSIZE_CAPPED


def test_full_close_from_min_position_remainder():
    # remaining size 0.5 < MIN_POSITION_SIZE_USD 1
    assert predict(size_delta_usd=1000 * USD - USD // 2) is O.FULL_CLOSE


def test_predictor_min_collateral_breach_is_zeroed():
    """The SECOND refutation, fork-confirmed and pinned: withdrawing ALL collateral does NOT
    convert to a full close. The MIN_COLLATERAL breach zeroes the withdrawal and the partial
    proceeds — a full close is size-driven only (tests/fork/test_scenarios.py)."""
    out = predict(withdrawal_usd=200 * USD)          # withdraw all collateral, size stays 500
    assert out is O.WITHDRAWAL_ZEROED
    assert out is not O.FULL_CLOSE


def test_withdrawal_zeroed_on_leverage_floor():
    # remaining size 500 -> floor 25; withdraw 190 leaves collateral 10 < 25, but the
    # un-withdrawn collateral 200 >= 25, so the withdrawal is zeroed and the partial proceeds
    assert predict(size_delta_usd=500 * USD, withdrawal_usd=190 * USD) is O.WITHDRAWAL_ZEROED


def test_liquidatable_when_below_floor_even_without_withdrawal():
    # $1000 size on $10 collateral: remaining 900 -> floor 45 > 10, and 10 < 45 with no withdrawal
    assert predict(collateral_usd=10 * USD, size_delta_usd=100 * USD, withdrawal_usd=0) is O.LIQUIDATABLE


def test_predictor_refutes_full_close_on_floor():
    """The verification pass's one refutation, pinned permanently: a leverage-floor
    violation ZEROES the withdrawal — it does NOT convert to a full close."""
    out = predict(size_delta_usd=500 * USD, withdrawal_usd=190 * USD)
    assert out is O.WITHDRAWAL_ZEROED
    assert out is not O.FULL_CLOSE


def test_predictor_blocks_mismatch():
    """A decrease the operator intends as a partial is blocked when the model predicts
    anything but a clean partial (§9.7: block when predicted != intended)."""
    assert predict() in CLEAN_PARTIAL                              # clean partial -> allowed
    assert predict(size_delta_usd=1500 * USD) not in CLEAN_PARTIAL  # oversize -> blocked
    assert predict(size_delta_usd=1000 * USD) not in CLEAN_PARTIAL  # full close -> blocked
    assert predict(collateral_usd=10 * USD, size_delta_usd=100 * USD) not in CLEAN_PARTIAL  # liquidatable


def test_zero_or_negative_size_rejected():
    for bad in (0, -1):
        with pytest.raises(ValueError):
            predict(size_delta_usd=bad)


def test_pure_withdrawal_zero_size_is_modeled():
    """A zero-size decrease (collateral withdrawal only) is a first-class shape: clean
    when above the floor, ZEROED when the withdrawal would breach it."""
    assert predict(size_delta_usd=0, withdrawal_usd=10 * USD) is O.PARTIAL
    # fork-verified: a floor-breaching PURE withdrawal has nothing to proceed with,
    # so the order CANCELS -- it is not the size>0 zeroed-and-proceed behaviour
    assert predict(size_delta_usd=0, withdrawal_usd=190 * USD) is O.WITHDRAWAL_CANCELLED


def test_nothing_to_predict_rejected():
    with pytest.raises(ValueError):
        predict(size_delta_usd=0, withdrawal_usd=0)
