"""ABI codec for ExchangeRouter.createOrder. eth-abi does the encoding; this
module owns the type string, the selector, and the multicall splitter.

The codec is POSITIONAL — it mirrors the ABI tuple exactly and holds no policy — so it
can decode ANY on-chain createOrder, including UI orders that set uiFeeReceiver and a
referral code. That is what makes the differential vector test possible: decode real
calldata, re-encode, assert byte-identical. Policy (which fields an order here pins to
zero) lives one layer up, in `intents.py`; there is no identifier in this lane named for
the referral field.
"""

from __future__ import annotations

from eth_abi import decode as _abi_decode
from eth_abi import encode as _abi_encode

from . import feeds

# CreateOrderParams, the v2.2 dataList variant. Positions:
#   addresses: receiver, cancellationReceiver, callbackContract, uiFeeReceiver,
#              market, initialCollateralToken, swapPath[]
#   numbers:   sizeDeltaUsd, initialCollateralDeltaAmount, triggerPrice, acceptablePrice,
#              executionFee, callbackGasLimit, minOutputAmount, validFromTime
#   then: orderType(uint8), decreasePositionSwapType(uint8), isLong, shouldUnwrapNativeToken,
#         autoCancel, referralCode(bytes32), dataList(bytes32[])
CREATE_ORDER_TUPLE = (
    "("
    "(address,address,address,address,address,address,address[]),"
    "(uint256,uint256,uint256,uint256,uint256,uint256,uint256,uint256),"
    "uint8,uint8,bool,bool,bool,bytes32,bytes32[]"
    ")"
)

CREATE_ORDER_SELECTOR = feeds.selector("createOrder(" + CREATE_ORDER_TUPLE + ")")  # 0xf59c48eb
MULTICALL_SELECTOR = feeds.selector("multicall(bytes[])")


def encode_create_order(params: tuple) -> bytes:
    """selector + ABI-encoded CreateOrderParams. `params` is the positional nested tuple
    matching CREATE_ORDER_TUPLE — built by `intents`, never hand-assembled at a call site."""
    return CREATE_ORDER_SELECTOR + _abi_encode([CREATE_ORDER_TUPLE], [params])


def decode_create_order(calldata: bytes) -> tuple:
    """Inverse of encode_create_order. Refuses calldata that is not a createOrder call."""
    if calldata[:4] != CREATE_ORDER_SELECTOR:
        raise ValueError("not a createOrder call; wrong selector")
    (params,) = _abi_decode([CREATE_ORDER_TUPLE], calldata[4:])
    return params


def split_multicall(calldata: bytes) -> list[bytes]:
    """The element calldatas of an ExchangeRouter.multicall(bytes[])."""
    if calldata[:4] != MULTICALL_SELECTOR:
        raise ValueError("not a multicall")
    (elements,) = _abi_decode(["bytes[]"], calldata[4:])
    return list(elements)


def create_order_element(multicall_calldata: bytes) -> bytes:
    """Pull the single createOrder element out of a multicall's bytes[]."""
    for element in split_multicall(multicall_calldata):
        if element[:4] == CREATE_ORDER_SELECTOR:
            return element
    raise ValueError("no createOrder element in this multicall")
