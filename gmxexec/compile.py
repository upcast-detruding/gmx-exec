"""The multicall compiler. One intent → one `ExchangeRouter.multicall`, in
one of the verified shapes:

    ERC20 increase   [sendWnt(fee), sendTokens(collateral), createOrder]
    native increase  [sendWnt(fee + collateral), createOrder]   (fee split on-chain, [C8])
    decrease         [sendWnt(fee), createOrder]

This is the ONLY producer of `sendWnt`/`sendTokens` calldata, and it never emits a
transfer outside a list that also creates the order (R9: a lone vault transfer is a total
loss). The transfer builders are private; the one public entry always returns a list
containing a createOrder element. `msg.value == Σ sendWnt` is re-derived from the built
elements and asserted, not merely constructed (`test_msg_value_identity`).
"""

from __future__ import annotations

import dataclasses
from dataclasses import dataclass

from eth_abi import decode as _abi_decode
from eth_abi import encode as _abi_encode

from . import addresses, encode, feeds
from .errors import CompileError
from .fees import FeeQuote
from .intents import DecreaseIntent, IncreaseIntent, _OrderIntent
from .units import Wei

_SEND_WNT = feeds.selector("sendWnt(address,uint256)")
_SEND_TOKENS = feeds.selector("sendTokens(address,address,uint256)")


def _order_vault() -> str:
    return addresses.ADDRESSES["OrderVault"]


def _send_wnt(amount: int) -> bytes:
    # bytes, not feeds.calldata's 0x-string — every multicall element is bytes, matching
    # encode.encode_create_order, so selector comparisons and bytes[] encoding line up.
    return _SEND_WNT + feeds.abi_address(_order_vault()) + feeds.abi_uint(amount)


def _send_tokens(token: str, amount: int) -> bytes:
    return _SEND_TOKENS + feeds.abi_address(token) + feeds.abi_address(_order_vault()) + feeds.abi_uint(amount)


def _sum_send_wnt(elements: tuple[bytes, ...]) -> int:
    """Independently re-derive Σ sendWnt from the built calldata — the msg.value check
    trusts the bytes, not the construction."""
    total = 0
    for element in elements:
        if element[:4] == _SEND_WNT:
            _receiver, amount = _abi_decode(["address", "uint256"], element[4:])
            total += amount
    return total


@dataclass(frozen=True)
class CompiledMulticall:
    elements: tuple[bytes, ...]
    msg_value_wei: int
    fee: FeeQuote

    def to_calldata(self) -> bytes:
        """The full calldata for the tx to ExchangeRouter."""
        return encode.MULTICALL_SELECTOR + _abi_encode(["bytes[]"], [list(self.elements)])

    def dump(self) -> dict:
        return {
            "target": addresses.ADDRESSES["ExchangeRouter"],
            "msg_value_wei": self.msg_value_wei,
            "elements": ["0x" + e.hex() for e in self.elements],
            "fee": self.fee.dump(),
            "calldata": "0x" + self.to_calldata().hex(),
        }


def compile_order(intent: _OrderIntent, fee: FeeQuote) -> CompiledMulticall:
    """Compile one intent with a computed fee. The fee is injected into the order
    (single source of truth), the shape is chosen by order type and native-vs-ERC20
    collateral, and the msg.value identity is asserted from the built bytes."""
    priced = dataclasses.replace(intent, execution_fee=Wei(fee.fee_wei))
    order_element = priced.encode()  # validates every invariant before we wrap it
    wnt = addresses.ADDRESSES["WNT"].lower()

    if isinstance(intent, IncreaseIntent):
        collateral = int(intent.collateral_delta.raw)
        if intent.collateral_token.lower() == wnt:
            elements = (_send_wnt(fee.fee_wei + collateral), order_element)
            msg_value = fee.fee_wei + collateral
        else:
            elements = (_send_wnt(fee.fee_wei), _send_tokens(intent.collateral_token, collateral), order_element)
            msg_value = fee.fee_wei
    elif isinstance(intent, DecreaseIntent):
        elements = (_send_wnt(fee.fee_wei), order_element)
        msg_value = fee.fee_wei
    else:
        raise CompileError(f"cannot compile {type(intent).__name__}")

    if not any(e[:4] == encode.CREATE_ORDER_SELECTOR for e in elements):
        raise CompileError("compiled multicall has no createOrder element")  # unreachable by construction
    derived = _sum_send_wnt(elements)
    if msg_value != derived:
        raise CompileError(f"msg.value {msg_value} != Σ sendWnt {derived}")
    return CompiledMulticall(elements, msg_value, fee)
