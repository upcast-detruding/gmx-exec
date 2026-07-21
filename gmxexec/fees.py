"""Contract-exact execution-fee replica.

GasUtils computes the keeper's minimum execution fee from five DataStore values. This
replicates the arithmetic EXACTLY — underpaying freezes the order, overpaying wastes
ETH — and reads all five live on every quote, never cached: the incumbent SDK's
forever-cache is the named anti-pattern.

    estimated = orderGasLimit + singleSwapGasLimit * swaps            (+ callbackGasLimit, pinned 0)
    adjusted  = base + perOraclePrice * (3 + swapPathLen)
                     + applyFactor(estimated, multiplierFactor)       (applyFactor = *factor/FLOAT_PRECISION, floor)
    min_fee   = adjusted * gas_price
    fee       = min_fee * buffer                                      (buffer >= 1.3x)

`gas_price` is the maxFeePerGas the tx will sign (2 x basefee, §4.6) — the fee is computed
at the price the keeper is assumed to pay.
"""

from __future__ import annotations

from dataclasses import dataclass

from . import feeds
from .errors import FeePolicyError
from .intents import DecreaseSwapType, OrderType
from .units import BASIS_POINTS, FLOAT_PRECISION

MIN_BUFFER_BPS = 13_000  # 1.3x floor
_ORACLE_PRICE_BASE = 3   # estimateOrderOraclePriceCount = 3 + swaps


@dataclass(frozen=True)
class FeeQuote:
    adjusted_gas_limit: int
    gas_price_wei: int
    min_fee_wei: int
    fee_wei: int             # min * buffer — the amount to send
    oracle_price_count: int
    buffer_bps: int

    def dump(self) -> dict:
        return {
            "adjusted_gas_limit": self.adjusted_gas_limit,
            "gas_price_wei": self.gas_price_wei,
            "min_fee_wei": self.min_fee_wei,
            "fee_wei": self.fee_wei,
            "oracle_price_count": self.oracle_price_count,
            "buffer_bps": self.buffer_bps,
        }


def _estimate_order_gas_limit(order_type: OrderType, swap_len: int,
                              decrease_swap_type: DecreaseSwapType, tp) -> int:
    single_swap = tp.get_uint(feeds.data_store_constant("SINGLE_SWAP_GAS_LIMIT"))
    if order_type == OrderType.MARKET_INCREASE:
        base = tp.get_uint(feeds.data_store_constant("INCREASE_ORDER_GAS_LIMIT"))
        swaps = swap_len
    else:
        base = tp.get_uint(feeds.data_store_constant("DECREASE_ORDER_GAS_LIMIT"))
        swaps = swap_len + (1 if decrease_swap_type != DecreaseSwapType.NO_SWAP else 0)
    return base + single_swap * swaps  # callbackGasLimit is pinned 0 (§3.2)


def _adjust(estimated_gas_limit: int, oracle_price_count: int, tp) -> int:
    base = tp.get_uint(feeds.data_store_constant("ESTIMATED_GAS_FEE_BASE_AMOUNT_V2_1"))
    base += tp.get_uint(feeds.data_store_constant("ESTIMATED_GAS_FEE_PER_ORACLE_PRICE")) * oracle_price_count
    multiplier = tp.get_uint(feeds.data_store_constant("ESTIMATED_GAS_FEE_MULTIPLIER_FACTOR"))
    return base + estimated_gas_limit * multiplier // FLOAT_PRECISION  # Precision.applyFactor, floor


def quote(
    order_type: OrderType,
    swap_len: int,
    decrease_swap_type: DecreaseSwapType,
    gas_price_wei: int,
    *,
    buffer_bps: int,
    ceiling_wei: int,
    tp=feeds,
) -> FeeQuote:
    """The buffered execution fee to send, contract-exact and bounded both ways."""
    if buffer_bps < MIN_BUFFER_BPS:
        raise FeePolicyError(f"buffer {buffer_bps}bps below the 1.3x floor")
    if gas_price_wei <= 0:
        raise FeePolicyError("gas price must be positive")
    if swap_len < 0:
        raise FeePolicyError("swap_len cannot be negative")

    estimated = _estimate_order_gas_limit(order_type, swap_len, decrease_swap_type, tp)
    oracle_price_count = _ORACLE_PRICE_BASE + swap_len
    adjusted = _adjust(estimated, oracle_price_count, tp)
    if adjusted <= 0:
        raise FeePolicyError("adjusted gas limit is zero — a gas key read wrong")
    min_fee = adjusted * gas_price_wei
    fee = min_fee * buffer_bps // BASIS_POINTS
    if fee > ceiling_wei:
        raise FeePolicyError(f"fee {fee} wei exceeds ceiling {ceiling_wei} wei")
    return FeeQuote(adjusted, gas_price_wei, min_fee, fee, oracle_price_count, buffer_bps)


def max_fee_per_gas(base_fee_per_gas_wei: int) -> int:
    """Arbitrum type-2 gas price: maxFeePerGas = 2 x basefee. The fee is
    computed at this price; `maxPriorityFeePerGas = 0` is set at signing."""
    if base_fee_per_gas_wei <= 0:
        raise FeePolicyError("basefee must be positive")
    return 2 * base_fee_per_gas_wei
