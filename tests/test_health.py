"""liquidation health. The decoder is pure and tested against a real
Reader.isPositionLiquidatable return; the distance is the keeper's own margin."""

import json
from pathlib import Path

import pytest

from gmxexec.health import Liquidation, Market, decode_liquidation, liquidation_price_estimate
from gmxexec.positions import decode_position

FIX = json.loads((Path(__file__).parent / "fixtures" / "position_health.json").read_text(encoding="utf-8"))


def test_decode_real_liquidation_is_safe():
    liq = decode_liquidation(bytes.fromhex(FIX["liquidation_raw"][2:]))
    assert liq.is_liquidatable is False and liq.reason == ""
    assert liq.remaining_collateral_usd > 0
    assert liq.distance_usd > 0                    # a fresh 2x position has margin
    assert liq.distance_usd == liq.remaining_collateral_usd - max(liq.min_collateral_usd,
                                                                  liq.min_collateral_for_leverage)


def test_distance_is_collateral_above_the_binding_floor():
    # binding floor is the larger of the two minimums
    safe = Liquidation(False, "", 100 * 10**30, 10 * 10**30, 30 * 10**30)
    assert safe.distance_usd == 70 * 10**30
    under = Liquidation(True, "min collateral", 5 * 10**30, 10 * 10**30, 3 * 10**30)
    assert under.distance_usd == -5 * 10**30       # negative => liquidatable


def _prices():
    from gmxexec.health import MarketPrices
    p = (1792 * 10**12, 1792 * 10**12)
    return MarketPrices(p, p, (10**24, 10**24))


def test_liq_price_estimate_is_none_for_empty_position():
    from eth_abi import encode as abi_encode
    from gmxexec.positions import POSITION_PROPS
    zero = "0x" + "00" * 20
    empty = decode_position(abi_encode([POSITION_PROPS], [((zero, zero, zero), (0,) * 10, (False,))]))
    assert liquidation_price_estimate(empty, _prices()) is None


def test_liq_price_estimate_moves_the_right_way():
    """A long liquidates BELOW entry, a short ABOVE — alerting only, never gates (§8)."""
    from gmxexec.positions import Position
    long = Position("0xa", "0xb", "0xc", 200 * 10**30, 10**17, 10**17, 0, 0, 0, 0, 0, 0, 0, True)
    short = Position("0xa", "0xb", "0xc", 200 * 10**30, 10**17, 10**17, 0, 0, 0, 0, 0, 0, 0, False)
    entry = long.size_usd // long.size_tokens
    assert liquidation_price_estimate(long, _prices()) < entry
    assert liquidation_price_estimate(short, _prices()) > entry


def test_market_holds_the_four_addresses():
    m = Market(address="0xm", index_token="0xi", long_token="0xl", short_token="0xs")
    assert (m.address, m.index_token, m.long_token, m.short_token) == ("0xm", "0xi", "0xl", "0xs")
