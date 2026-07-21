"""the simulation gate. The classification logic is pure and tested here
against crafted eth_call responses; the live path was proven when the slice was built — a
well-formed WETH-collateral increase returned EndOfOracleSimulation (PASS) and an inverted
acceptablePrice returned OrderNotFulfillableAtAcceptablePrice (FAIL), both via a real
eth_call with a state override (see the commit). The two selectors observed live are
pinned below."""

import pytest

from gmxexec import addresses, compile as comp, encode, simgate
from gmxexec.fees import FeeQuote
from gmxexec.intents import IncreaseIntent
from gmxexec.simgate import GateIntegrityError, Verdict, classify
from gmxexec.units import TokenAmount, Usd30, Wei

# Selectors observed on live Arbitrum reverts when this slice was built.
SENTINEL_HEX = "0x4e48dcda"           # EndOfOracleSimulation()
NOT_FULFILLABLE_HEX = "0xe09ad0e9"    # OrderNotFulfillableAtAcceptablePrice(uint256,uint256)

WETH = addresses.ADDRESSES["WNT"]
USDC = "0xaf88d065e77c8cC2239327C5EDb3A432268e5831"
MKT = "0x70d95587d40A2caf56bd97485aB3Eec10Bee6336"
FEE = FeeQuote(6_649_270, 40_000_000, 265_970_800_000_000, 345_762_040_000_000, 3, 13000)


def _err(data):
    return {"error": {"code": 3, "message": "execution reverted", "data": data}}


def test_selectors_pinned_to_live_observed_values():
    assert "0x" + simgate.SENTINEL_SELECTOR.hex() == SENTINEL_HEX
    assert "0x" + simgate.SIMULATE_SELECTOR.hex() == "0x983fa392"
    assert "0x" + encode.feeds.selector("OrderNotFulfillableAtAcceptablePrice(uint256,uint256)").hex() == NOT_FULFILLABLE_HEX
    assert simgate.ERROR_TABLE[bytes.fromhex(NOT_FULFILLABLE_HEX[2:])] == "OrderNotFulfillableAtAcceptablePrice"


def test_sentinel_is_the_only_pass():
    assert classify(_err(SENTINEL_HEX + "00" * 4)).ok
    assert classify(_err(SENTINEL_HEX)).verdict is Verdict.PASS


def test_known_error_is_a_named_failure():
    r = classify(_err(NOT_FULFILLABLE_HEX + "00" * 64))
    assert r.verdict is Verdict.FAIL and r.reason == "OrderNotFulfillableAtAcceptablePrice"


def test_unknown_selector_is_raw_failure_never_pass():
    r = classify(_err("0xdeadbeef" + "00" * 32))
    assert r.verdict is Verdict.FAIL and not r.ok
    assert r.selector == "0xdeadbeef" and r.reason == "unknown error"


def test_no_revert_is_an_integrity_error():
    with pytest.raises(GateIntegrityError):
        classify({"result": "0x"})


def test_revert_without_data_is_a_failure_not_a_pass():
    r = classify({"error": {"message": "execution reverted"}})
    assert r.verdict is Verdict.FAIL and not r.ok


def test_nested_data_shape_is_handled():
    """Some providers nest the revert payload under error.data.data."""
    r = classify({"error": {"message": "reverted", "data": {"data": SENTINEL_HEX}}})
    assert r.ok


def test_build_simulate_element_encodes_tokens_prices_and_timestamps():
    element = simgate.build_simulate_element([WETH, USDC], [(1, 2), (3, 4)], 1000)
    assert element[:4] == simgate.SIMULATE_SELECTOR
    from eth_abi import decode as abi_decode
    tokens, prices, min_ts, max_ts = abi_decode([simgate.SIMULATE_PARAMS_TYPE], element[4:])[0]
    assert [t.lower() for t in tokens] == [WETH.lower(), USDC.lower()]
    assert list(prices) == [(1, 2), (3, 4)]
    assert min_ts == max_ts == 1010  # blockTimestamp + 10


def test_build_simulate_element_rejects_mismatched_lengths():
    with pytest.raises(ValueError):
        simgate.build_simulate_element([WETH, USDC], [(1, 2)], 1000)


def test_augmented_calldata_appends_simulate_after_create_order():
    intent = IncreaseIntent(account="0x" + "11" * 20, market=MKT, collateral_token=WETH,
                            size_delta_usd=Usd30(500 * 10**30), collateral_delta=TokenAmount(WETH, 10**17),
                            acceptable_price=2000 * 10**12, execution_fee=Wei(1), is_long=True)
    cm = comp.compile_order(intent, FEE)
    element = simgate.build_simulate_element([WETH, USDC], [(1, 2), (3, 4)], 1000)
    augmented = simgate.augmented_calldata(cm, element)
    parts = encode.split_multicall(augmented)
    assert parts[-1] == element                                  # simulate is last
    assert parts[:-1] == list(cm.elements)                       # the compiled order precedes it
    assert any(p[:4] == encode.CREATE_ORDER_SELECTOR for p in parts[:-1])
