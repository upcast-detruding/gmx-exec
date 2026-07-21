"""the execution fee is a contract-exact GasUtils replica. Offline,
against recorded gas-key values. The live match was checked when the slice was built."""

import json
from pathlib import Path

import pytest

from gmxexec import feeds, fees
from gmxexec.errors import FeePolicyError
from gmxexec.fees import MIN_BUFFER_BPS, max_fee_per_gas, quote
from gmxexec.intents import DecreaseSwapType, OrderType
from gmxexec.units import BASIS_POINTS, FLOAT_PRECISION

GAS = {k: int(v) for k, v in
       json.loads((Path(__file__).parent / "fixtures" / "gas_keys.json").read_text(encoding="utf-8"))["values"].items()}


class StubTP:
    """Serves the recorded gas-key values, counting reads to prove nothing is cached."""

    def __init__(self, overrides=None):
        self.vals = {**GAS, **(overrides or {})}
        self.reads = 0
        self._by_key = {feeds.data_store_constant(name): v for name, v in self.vals.items()}

    def get_uint(self, key):
        self.reads += 1
        return self._by_key[key]


def _hand_adjusted(order_gas_key: str, swap_len: int) -> int:
    est = GAS[order_gas_key] + GAS["SINGLE_SWAP_GAS_LIMIT"] * swap_len
    base = GAS["ESTIMATED_GAS_FEE_BASE_AMOUNT_V2_1"] + GAS["ESTIMATED_GAS_FEE_PER_ORACLE_PRICE"] * (3 + swap_len)
    return base + est * GAS["ESTIMATED_GAS_FEE_MULTIPLIER_FACTOR"] // FLOAT_PRECISION


def test_adjusted_gas_matches_hand_calc():
    q = quote(OrderType.MARKET_INCREASE, 0, DecreaseSwapType.NO_SWAP, 10**8,
              buffer_bps=13000, ceiling_wei=10**18, tp=StubTP())
    assert q.adjusted_gas_limit == _hand_adjusted("INCREASE_ORDER_GAS_LIMIT", 0)
    # the FEATURES worked example: ~6.64M gas for a no-swap market increase
    assert 6_000_000 < q.adjusted_gas_limit < 7_500_000


def test_fee_is_min_times_buffer():
    q = quote(OrderType.MARKET_INCREASE, 0, DecreaseSwapType.NO_SWAP, 10**8,
              buffer_bps=15000, ceiling_wei=10**18, tp=StubTP())
    assert q.min_fee_wei == q.adjusted_gas_limit * 10**8
    assert q.fee_wei == q.min_fee_wei * 15000 // BASIS_POINTS


def test_keys_read_per_quote_never_cached():
    tp = StubTP()
    quote(OrderType.MARKET_INCREASE, 0, DecreaseSwapType.NO_SWAP, 10**8, buffer_bps=13000, ceiling_wei=10**18, tp=tp)
    after_one = tp.reads
    quote(OrderType.MARKET_INCREASE, 0, DecreaseSwapType.NO_SWAP, 10**8, buffer_bps=13000, ceiling_wei=10**18, tp=tp)
    assert tp.reads == 2 * after_one and after_one == 5  # 5 DataStore reads, every time


def test_buffer_floor_and_ceiling_are_refusals():
    with pytest.raises(FeePolicyError):
        quote(OrderType.MARKET_INCREASE, 0, DecreaseSwapType.NO_SWAP, 10**8,
              buffer_bps=MIN_BUFFER_BPS - 1, ceiling_wei=10**18, tp=StubTP())
    with pytest.raises(FeePolicyError):
        quote(OrderType.MARKET_INCREASE, 0, DecreaseSwapType.NO_SWAP, 10**12,
              buffer_bps=13000, ceiling_wei=1, tp=StubTP())  # tiny ceiling


def test_gas_price_must_be_positive():
    with pytest.raises(FeePolicyError):
        quote(OrderType.MARKET_INCREASE, 0, DecreaseSwapType.NO_SWAP, 0,
              buffer_bps=13000, ceiling_wei=10**18, tp=StubTP())


def test_swaps_raise_oracle_count_and_gas():
    no_swap = quote(OrderType.MARKET_INCREASE, 0, DecreaseSwapType.NO_SWAP, 10**8,
                    buffer_bps=13000, ceiling_wei=10**18, tp=StubTP())
    two_swap = quote(OrderType.MARKET_INCREASE, 2, DecreaseSwapType.NO_SWAP, 10**8,
                     buffer_bps=13000, ceiling_wei=10**18, tp=StubTP())
    assert no_swap.oracle_price_count == 3 and two_swap.oracle_price_count == 5
    assert two_swap.adjusted_gas_limit > no_swap.adjusted_gas_limit


def test_decrease_swap_type_adds_one_swap():
    plain = quote(OrderType.MARKET_DECREASE, 0, DecreaseSwapType.NO_SWAP, 10**8,
                  buffer_bps=13000, ceiling_wei=10**18, tp=StubTP())
    swapped = quote(OrderType.MARKET_DECREASE, 0, DecreaseSwapType.SWAP_PNL_TO_COLLATERAL, 10**8,
                    buffer_bps=13000, ceiling_wei=10**18, tp=StubTP())
    # oracle count depends on swapPath only (both 3); the extra swap is in the gas estimate
    assert plain.oracle_price_count == swapped.oracle_price_count == 3
    assert swapped.adjusted_gas_limit == plain.adjusted_gas_limit + \
        GAS["SINGLE_SWAP_GAS_LIMIT"] * GAS["ESTIMATED_GAS_FEE_MULTIPLIER_FACTOR"] // FLOAT_PRECISION


def test_max_fee_per_gas_is_twice_basefee():
    assert max_fee_per_gas(20_000_000) == 40_000_000
    with pytest.raises(FeePolicyError):
        max_fee_per_gas(0)
