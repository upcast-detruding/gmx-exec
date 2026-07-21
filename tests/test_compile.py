"""the multicall compiler — verified shapes, the msg.value identity, and the
structural impossibility of a bare vault transfer. Offline."""

import inspect

import pytest

from gmxexec import addresses, compile as comp, encode
from gmxexec.errors import CompileError
from gmxexec.fees import FeeQuote
from gmxexec.intents import DecreaseIntent, IncreaseIntent
from gmxexec.units import TokenAmount, Usd30, Wei

WETH = addresses.ADDRESSES["WNT"]
USDC = "0xaf88d065e77c8cC2239327C5EDb3A432268e5831"
MKT = "0x70d95587d40A2caf56bd97485aB3Eec10Bee6336"
ACCOUNT = "0x" + "11" * 20

FEE = FeeQuote(adjusted_gas_limit=6_649_270, gas_price_wei=40_000_000,
               min_fee_wei=265_970_800_000_000, fee_wei=345_762_040_000_000,
               oracle_price_count=3, buffer_bps=13000)


def erc20_increase():
    return IncreaseIntent(account=ACCOUNT, market=MKT, collateral_token=USDC,
                          size_delta_usd=Usd30(5000 * 10**30), collateral_delta=TokenAmount(USDC, 1000 * 10**6),
                          acceptable_price=2000 * 10**12, execution_fee=Wei(1), is_long=True)


def native_increase():
    return IncreaseIntent(account=ACCOUNT, market=MKT, collateral_token=WETH,
                          size_delta_usd=Usd30(5000 * 10**30), collateral_delta=TokenAmount(WETH, 5 * 10**17),
                          acceptable_price=2000 * 10**12, execution_fee=Wei(1), is_long=True)


def a_decrease():
    return DecreaseIntent(account=ACCOUNT, market=MKT, collateral_token=USDC,
                          size_delta_usd=Usd30(5000 * 10**30), collateral_delta=TokenAmount(USDC, 0),
                          acceptable_price=2000 * 10**12, execution_fee=Wei(1), is_long=True)


def _selectors(cm):
    return ["0x" + e[:4].hex() for e in cm.elements]


def test_erc20_increase_is_send_wnt_send_tokens_create():
    cm = comp.compile_order(erc20_increase(), FEE)
    assert _selectors(cm) == ["0x" + encode.feeds.selector("sendWnt(address,uint256)").hex(),
                              "0x" + encode.feeds.selector("sendTokens(address,address,uint256)").hex(),
                              "0xf59c48eb"]
    assert cm.msg_value_wei == FEE.fee_wei  # only the fee is native; collateral is ERC20


def test_native_increase_folds_collateral_into_send_wnt():
    cm = comp.compile_order(native_increase(), FEE)
    assert len(cm.elements) == 2  # [sendWnt(fee+collateral), createOrder]
    assert cm.msg_value_wei == FEE.fee_wei + 5 * 10**17


def test_decrease_is_send_wnt_create():
    cm = comp.compile_order(a_decrease(), FEE)
    assert len(cm.elements) == 2
    assert cm.msg_value_wei == FEE.fee_wei


@pytest.mark.parametrize("intent", [erc20_increase(), native_increase(), a_decrease()])
def test_msg_value_equals_sum_of_send_wnt(intent):
    cm = comp.compile_order(intent, FEE)
    assert cm.msg_value_wei == comp._sum_send_wnt(cm.elements)


@pytest.mark.parametrize("intent", [erc20_increase(), native_increase(), a_decrease()])
def test_every_compile_contains_a_create_order(intent):
    cm = comp.compile_order(intent, FEE)
    assert any(e[:4] == encode.CREATE_ORDER_SELECTOR for e in cm.elements)


def test_calldata_round_trips_through_split_multicall():
    cm = comp.compile_order(erc20_increase(), FEE)
    assert tuple(encode.split_multicall(cm.to_calldata())) == cm.elements


def test_fee_is_injected_into_the_order():
    cm = comp.compile_order(erc20_increase(), FEE)
    order = next(e for e in cm.elements if e[:4] == encode.CREATE_ORDER_SELECTOR)
    _addr, numbers, *_ = encode.decode_create_order(order)
    assert numbers[4] == FEE.fee_wei  # executionFee position


def test_only_public_producer_is_compile_order():
    """No public API yields a bare transfer — the sendWnt/sendTokens builders are
    private, and compile_order always wraps them with createOrder."""
    public = [name for name, obj in inspect.getmembers(comp, inspect.isfunction)
              if not name.startswith("_") and obj.__module__ == comp.__name__]
    assert public == ["compile_order"]
