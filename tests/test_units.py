"""the units contract. Offline, pure."""

import pytest

from gmxexec.units import TokenAmount, acceptable_price, price_scale_is_sane


def test_acceptable_price_sign_table():
    """Slip in the direction that is worse for the trader — the four cases (§1.7)."""
    mark = 2000 * 10**12
    up = mark * 10050 // 10000
    down = mark * 9950 // 10000
    # increase long -> up; increase short -> down; decrease long -> down; decrease short -> up
    assert acceptable_price(mark, is_long=True, is_increase=True, slippage_bps=50) == up
    assert acceptable_price(mark, is_long=False, is_increase=True, slippage_bps=50) == down
    assert acceptable_price(mark, is_long=True, is_increase=False, slippage_bps=50) == down
    assert acceptable_price(mark, is_long=False, is_increase=False, slippage_bps=50) == up


def test_acceptable_price_zero_slippage_is_the_mark():
    mark = 1234 * 10**12
    for is_long in (True, False):
        for is_increase in (True, False):
            assert acceptable_price(mark, is_long=is_long, is_increase=is_increase, slippage_bps=0) == mark


def test_acceptable_price_rejects_bad_input():
    with pytest.raises(ValueError):
        acceptable_price(0, is_long=True, is_increase=True, slippage_bps=10)
    with pytest.raises(ValueError):
        acceptable_price(2000, is_long=True, is_increase=True, slippage_bps=10001)
    with pytest.raises(TypeError):
        acceptable_price(2000.0, is_long=True, is_increase=True, slippage_bps=10)


def test_price_scale_sanity_catches_the_decimals_mixup():
    mark = 2000 * 10**12  # WETH price scale
    assert price_scale_is_sane(mark, decimals=18, mark=mark)
    assert price_scale_is_sane(mark * 105 // 100, decimals=18, mark=mark)
    # A 1e18-vs-1e6 style slip lands 12 orders of magnitude off — refused.
    assert not price_scale_is_sane(mark * 10**9, decimals=18, mark=mark)
    assert not price_scale_is_sane(mark // 10**9, decimals=18, mark=mark)


def test_token_amount_rejects_float_and_negative():
    TokenAmount("0x" + "11" * 20, 1000)  # ok
    with pytest.raises(TypeError):
        TokenAmount("0x" + "11" * 20, 1.5)
    with pytest.raises(ValueError):
        TokenAmount("0x" + "11" * 20, -1)
    with pytest.raises(TypeError):
        TokenAmount("0x" + "11" * 20, True)  # bool is not an amount
