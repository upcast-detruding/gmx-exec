"""Order intents — inert, printable, unencodable until every invariant passes.

An intent mirrors `CreateOrderParams` but exposes only the fields an operator sets. The
positions an order from this library must never carry — referralCode, uiFeeReceiver, callbackContract,
cancellationReceiver, callbackGasLimit, dataList — are pinned to zero/empty HERE, as
module constants written into the encoded tuple, not as parameters. There is no
constructor argument, field, or kwarg named for any of them
(`test_schema_has_no_referral_parameter`, `test_pinned_fields_are_not_parameters`).

Only the two M1 market order types exist (§3.5). The network-dependent invariants —
price-cap freshness (§3.6), skew-flip bound (§3.8), balance ceilings (§3.9) — belong to
the compile/build layer that reads live marks; this schema owns the ones that need no
network, and the encoder byte-for-byte matches the chain (`test_encode_*`).
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import IntEnum
from typing import ClassVar

from . import encode
from .errors import IntentError
from .units import TokenAmount, Usd30

_ZERO_ADDRESS = "0x" + "00" * 20
_ZERO_BYTES32 = b"\x00" * 32


class OrderType(IntEnum):
    """M1 uses market orders only. The other seven Order.sol types live in the selector
    and error tables, never here (§3.5)."""

    MARKET_INCREASE = 2
    MARKET_DECREASE = 4


class DecreaseSwapType(IntEnum):
    NO_SWAP = 0
    SWAP_PNL_TO_COLLATERAL = 1
    SWAP_COLLATERAL_TO_PNL = 2


def _is_address(value: str) -> bool:
    return isinstance(value, str) and value.startswith("0x") and len(value) == 42


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise IntentError(message)


@dataclass(frozen=True)
class _OrderIntent:
    """Common fields and invariants. Subclasses fix the order type and the two
    order-type-specific fields (min output basis, trigger)."""

    account: str
    market: str
    collateral_token: str
    size_delta_usd: Usd30
    collateral_delta: TokenAmount
    acceptable_price: int
    execution_fee: int
    is_long: bool
    should_unwrap_native: bool = False
    swap_path: tuple[str, ...] = ()

    ORDER_TYPE: ClassVar[OrderType]  # set by each subclass; ClassVar => not a dataclass field

    def _validate_common(self) -> None:
        _require(_is_address(self.account) and int(self.account, 16) != 0, "receiver must be a non-zero address")
        _require(_is_address(self.market) and int(self.market, 16) != 0, "market must be a non-zero address")
        _require(_is_address(self.collateral_token), "collateral_token must be an address")
        _require(int(self.size_delta_usd) >= 0, "sizeDeltaUsd cannot be negative")
        _require(int(self.acceptable_price) > 0, "acceptablePrice must be positive")
        _require(int(self.execution_fee) > 0, "executionFee must be positive")
        _require(all(_is_address(p) for p in self.swap_path), "swap_path must be addresses")

    # -- subclass hooks --
    def _trigger_price(self) -> int:
        return 0

    def _min_output_amount(self) -> int:
        return 0

    def _decrease_swap_type(self) -> int:
        return DecreaseSwapType.NO_SWAP

    def _validate_specific(self) -> None:  # pragma: no cover - overridden
        ...

    # -- the abi tuple, with the pinned zeros --
    def to_params(self) -> tuple:
        """The positional CreateOrderParams tuple. Validates first — an intent is
        unencodable until every invariant passes (§3)."""
        self._validate_common()
        self._validate_specific()
        addresses = (
            self.account,       # receiver
            _ZERO_ADDRESS,      # cancellationReceiver (pinned, §3.2)
            _ZERO_ADDRESS,      # callbackContract     (pinned)
            _ZERO_ADDRESS,      # uiFeeReceiver        (pinned)
            self.market,
            self.collateral_token,
            tuple(self.swap_path),
        )
        numbers = (
            int(self.size_delta_usd),
            int(self.collateral_delta.raw),  # initialCollateralDeltaAmount
            self._trigger_price(),
            int(self.acceptable_price),
            int(self.execution_fee),
            0,                               # callbackGasLimit (pinned)
            self._min_output_amount(),
            0,                               # validFromTime — market orders (§3.4)
        )
        return (
            addresses,
            numbers,
            int(self.ORDER_TYPE),
            self._decrease_swap_type(),
            self.is_long,
            self.should_unwrap_native,
            False,               # autoCancel (pinned off for M1)
            _ZERO_BYTES32,       # referralCode — pinned zero (§3.1, R20)
            (),                  # dataList (pinned empty)
        )

    def encode(self) -> bytes:
        """The createOrder element calldata for this intent."""
        return encode.encode_create_order(self.to_params())

    def dump(self) -> dict:
        """Every field, the order type, and the exact calldata that will be sent. The
        dump is honest by construction: `from_dump` reconstructs and re-encodes to the
        identical bytes (`test_dump_matches_encoding`)."""
        return {
            "kind": self._kind(),
            "order_type": self.ORDER_TYPE.name,
            "account": self.account,
            "market": self.market,
            "collateral_token": self.collateral_token,
            "size_delta_usd": int(self.size_delta_usd),
            "collateral_delta": {"token": self.collateral_delta.token, "raw": self.collateral_delta.raw},
            "acceptable_price": int(self.acceptable_price),
            "execution_fee": int(self.execution_fee),
            "is_long": self.is_long,
            "should_unwrap_native": self.should_unwrap_native,
            "swap_path": list(self.swap_path),
            **self._dump_specific(),
            "calldata": "0x" + self.encode().hex(),
        }

    def _kind(self) -> str:  # pragma: no cover - overridden
        raise NotImplementedError

    def _dump_specific(self) -> dict:
        return {}


@dataclass(frozen=True)
class IncreaseIntent(_OrderIntent):
    ORDER_TYPE: ClassVar[OrderType] = OrderType.MARKET_INCREASE

    def _validate_specific(self) -> None:
        # size 0 + collateral > 0 is a pure DEPOSIT (collateral top-up); size > 0 with
        # collateral 0 raises leverage on existing collateral. Both-zero is nonsense.
        _require(int(self.size_delta_usd) > 0 or int(self.collateral_delta.raw) > 0,
                 "an increase must add size or deposit collateral")

    def _kind(self) -> str:
        return "increase"


@dataclass(frozen=True)
class DecreaseIntent(_OrderIntent):
    min_output_usd: Usd30 = Usd30(0)
    decrease_swap_type: DecreaseSwapType = DecreaseSwapType.NO_SWAP
    ORDER_TYPE: ClassVar[OrderType] = OrderType.MARKET_DECREASE

    def _min_output_amount(self) -> int:
        return int(self.min_output_usd)

    def _decrease_swap_type(self) -> int:
        return int(self.decrease_swap_type)

    def _validate_specific(self) -> None:
        _require(int(self.min_output_usd) >= 0, "min_output_usd cannot be negative")
        # size 0 + withdrawal > 0 is a pure WITHDRAWAL. NB floor breaches (fork-verified):
        # with size > 0 the contract ZEROES the withdrawal and the size cut proceeds; with
        # size 0 the whole order CANCELS. Model it with gmxexec.predict before sending.
        # Both-zero is nonsense.
        _require(int(self.size_delta_usd) > 0 or int(self.collateral_delta.raw) > 0,
                 "a decrease must cut size or withdraw collateral")

    def _kind(self) -> str:
        return "decrease"

    def _dump_specific(self) -> dict:
        return {"min_output_usd": int(self.min_output_usd),
                "decrease_swap_type": int(self.decrease_swap_type)}


def from_dump(dump: dict) -> _OrderIntent:
    """Reconstruct an intent from its dump. The round-trip proves the dump fully
    determines the encoding — no hidden state (§3.7)."""
    common = dict(
        account=dump["account"],
        market=dump["market"],
        collateral_token=dump["collateral_token"],
        size_delta_usd=Usd30(dump["size_delta_usd"]),
        collateral_delta=TokenAmount(dump["collateral_delta"]["token"], dump["collateral_delta"]["raw"]),
        acceptable_price=dump["acceptable_price"],
        execution_fee=dump["execution_fee"],
        is_long=dump["is_long"],
        should_unwrap_native=dump["should_unwrap_native"],
        swap_path=tuple(dump["swap_path"]),
    )
    if dump["kind"] == "increase":
        return IncreaseIntent(**common)
    if dump["kind"] == "decrease":
        return DecreaseIntent(min_output_usd=Usd30(dump["min_output_usd"]),
                              decrease_swap_type=DecreaseSwapType(dump["decrease_swap_type"]), **common)
    raise IntentError(f"unknown intent kind: {dump['kind']!r}")
