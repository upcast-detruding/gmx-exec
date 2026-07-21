"""the intent schema pins the forbidden fields to zero and refuses bad intents
before encoding. Offline."""

import pytest

from gmxexec import encode
from gmxexec.errors import IntentError
from gmxexec.intents import DecreaseIntent, IncreaseIntent, OrderType, from_dump
from gmxexec.units import TokenAmount, Usd30

ACCOUNT = "0x" + "11" * 20
MARKET = "0x70d95587d40A2caf56bd97485aB3Eec10Bee6336"
USDC = "0xaf88d065e77c8cC2239327C5EDb3A432268e5831"


def an_increase(**over):
    kw = dict(account=ACCOUNT, market=MARKET, collateral_token=USDC,
              size_delta_usd=Usd30(5000 * 10**30), collateral_delta=TokenAmount(USDC, 1000 * 10**6),
              acceptable_price=2000 * 10**12, execution_fee=10**15, is_long=True)
    kw.update(over)
    return IncreaseIntent(**kw)


def a_decrease(**over):
    kw = dict(account=ACCOUNT, market=MARKET, collateral_token=USDC,
              size_delta_usd=Usd30(5000 * 10**30), collateral_delta=TokenAmount(USDC, 0),
              acceptable_price=2000 * 10**12, execution_fee=10**15, is_long=True,
              min_output_usd=Usd30(0))
    kw.update(over)
    return DecreaseIntent(**kw)


def test_pinned_fields_are_zero_in_the_encoding():
    """referralCode, uiFeeReceiver, callbackContract, cancellationReceiver,
    callbackGasLimit, dataList — pinned, for every intent (§3.1, §3.2)."""
    for intent in (an_increase(), a_decrease()):
        addresses, numbers, *_tail = encode.decode_create_order(intent.encode())
        order_type, dec_swap, is_long, unwrap, auto_cancel, referral, data_list = _tail
        assert int(addresses[1], 16) == 0, "cancellationReceiver"
        assert int(addresses[2], 16) == 0, "callbackContract"
        assert int(addresses[3], 16) == 0, "uiFeeReceiver"
        assert numbers[5] == 0, "callbackGasLimit"
        assert referral == b"\x00" * 32, "referralCode"
        assert list(data_list) == [], "dataList"
        assert auto_cancel is False


def test_receiver_is_the_account_and_market_order_fields():
    intent = an_increase()
    addresses, numbers, order_type, *_ = encode.decode_create_order(intent.encode())
    assert addresses[0].lower() == ACCOUNT.lower()      # receiver == account (§3.3)
    assert numbers[7] == 0                              # validFromTime == 0 (§3.4)
    assert order_type == OrderType.MARKET_INCREASE


def test_only_two_order_types_exist():
    assert [t.value for t in OrderType] == [2, 4]
    assert IncreaseIntent.ORDER_TYPE == OrderType.MARKET_INCREASE
    assert DecreaseIntent.ORDER_TYPE == OrderType.MARKET_DECREASE


def test_decrease_min_output_is_usd_basis():
    intent = a_decrease(min_output_usd=Usd30(4990 * 10**30))
    _addr, numbers, *_ = encode.decode_create_order(intent.encode())
    assert numbers[6] == 4990 * 10**30  # minOutputAmount carries the USD-scale value


@pytest.mark.parametrize("bad", [
    dict(size_delta_usd=Usd30(0), collateral_delta=TokenAmount(USDC, 0)),  # both-zero: nonsense
    dict(acceptable_price=0),
    dict(execution_fee=0),
    dict(market="0x" + "00" * 20),
    dict(account="0x" + "00" * 20),
])
def test_invariant_violations_refuse_before_encoding(bad):
    with pytest.raises(IntentError):
        an_increase(**bad).encode()


def test_zero_size_collateral_edits_are_valid():
    """size 0 + collateral > 0 is a pure deposit; a decrease with size 0 + withdrawal > 0
    is a pure withdrawal. Both encode; the both-zero shapes refuse (parametrized above)."""
    deposit = an_increase(size_delta_usd=Usd30(0))
    _addr, numbers, *_ = encode.decode_create_order(deposit.encode())
    assert numbers[0] == 0 and numbers[1] == 1000 * 10**6   # sizeDelta 0, collateral carried
    withdrawal = a_decrease(size_delta_usd=Usd30(0), collateral_delta=TokenAmount(USDC, 500 * 10**6))
    _addr, numbers, *_ = encode.decode_create_order(withdrawal.encode())
    assert numbers[0] == 0 and numbers[1] == 500 * 10**6


def test_increase_leverage_up_without_deposit_is_valid():
    an_increase(collateral_delta=TokenAmount(USDC, 0)).encode()   # size > 0, collateral 0


def test_dump_matches_encoding_roundtrip():
    """The printed dump fully determines the encoding — no hidden state (§3.7)."""
    for intent in (an_increase(should_unwrap_native=True), a_decrease(min_output_usd=Usd30(10**30))):
        dump = intent.dump()
        assert dump["calldata"] == "0x" + intent.encode().hex()
        assert from_dump(dump).encode() == intent.encode()
