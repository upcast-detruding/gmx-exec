"""Liquidation health. Ground truth is `Reader.isPositionLiquidatable(…, true,
true)` — the keeper's own check, mirrored exactly. The `distance_usd` (collateral above the
binding floor) is derived from the same call, so it can never disagree with the keeper. A
closed-form liquidation-price estimate is provided for alerting ONLY and gates nothing.
"""

from __future__ import annotations

from dataclasses import dataclass

from eth_abi import decode as abi_decode
from eth_abi import encode as abi_encode

from . import addresses, feeds


@dataclass(frozen=True)
class Market:
    """A market's four addresses, as `Market.Props` (marketToken, index, long, short). The
    operator supplies these — this library does not discover markets."""

    address: str        # marketToken
    index_token: str
    long_token: str
    short_token: str


_MARKET_PROPS = "(address,address,address,address)"
_MARKET_PRICES = "((uint256,uint256),(uint256,uint256),(uint256,uint256))"
_LIQ_SIG = ("isPositionLiquidatable(address,address,bytes32,"
            + _MARKET_PROPS + "," + _MARKET_PRICES + ",bool,bool)")


@dataclass(frozen=True)
class MarketPrices:
    index: tuple[int, int]
    long: tuple[int, int]
    short: tuple[int, int]

    def as_tuple(self):
        return (self.index, self.long, self.short)


def market_prices(market: Market, block: int) -> MarketPrices:
    """The (min, max) index/long/short prices the keeper would price against, from feeds."""
    return MarketPrices(feeds.oracle_price(market.index_token, block),
                        feeds.oracle_price(market.long_token, block),
                        feeds.oracle_price(market.short_token, block))


@dataclass(frozen=True)
class Liquidation:
    is_liquidatable: bool
    reason: str
    remaining_collateral_usd: int      # int256, 10^30
    min_collateral_usd: int            # int256, 10^30
    min_collateral_for_leverage: int   # int256, 10^30

    @property
    def distance_usd(self) -> int:
        """Collateral above the binding floor (10^30). ≤ 0 means liquidatable. This is the
        keeper's own margin, not an estimate — the alerting number that actually binds."""
        return self.remaining_collateral_usd - max(self.min_collateral_usd, self.min_collateral_for_leverage)


def decode_liquidation(raw: bytes) -> Liquidation:
    """Decode an isPositionLiquidatable return. Pure — fixture-tested offline."""
    is_liq, reason, info = abi_decode(["bool", "string", "(int256,int256,int256)"], raw)
    return Liquidation(is_liq, reason, info[0], info[1], info[2])


def is_liquidatable(key: bytes, market: Market, prices: MarketPrices, block: int | str = "latest") -> Liquidation:
    """The keeper's liquidation check, with both validation flags on (§13)."""
    args = abi_encode(
        ["address", "address", "bytes32", _MARKET_PROPS, _MARKET_PRICES, "bool", "bool"],
        [addresses.ADDRESSES["DataStore"], addresses.ADDRESSES["ReferralStorage_candidate"], key,
         (market.address, market.index_token, market.long_token, market.short_token),
         prices.as_tuple(), True, True])
    data = "0x" + feeds.selector(_LIQ_SIG).hex() + args.hex()
    raw = feeds.call(addresses.ADDRESSES["Reader"], data, block)
    if raw is None:
        raise feeds._rpc.RpcError("Reader.isPositionLiquidatable returned empty")
    return decode_liquidation(bytes.fromhex(raw[2:]))


def liquidation_price_estimate(position, prices: MarketPrices) -> int | None:
    """A closed-form liquidation index price (10^30 per base unit), for ALERTING ONLY —
    never gates a decision (`is_liquidatable` does). Approximate: the index price at which
    collateral value equals the position's loss, ignoring fees and impact. Returns None for
    an empty position (nothing to liquidate)."""
    if position.is_empty or position.size_tokens == 0:
        return None
    entry = position.size_usd // position.size_tokens  # avg entry, 10^30 per index base unit
    # collateral value in USD (10^30). For a WETH-collateral long the collateral tracks the
    # index; a first-order estimate uses the current index mid for collateral valuation.
    mid = (prices.index[0] + prices.index[1]) // 2
    collateral_usd = position.collateral_amount * mid  # base_units * price = USD*10^30
    move = collateral_usd // position.size_tokens
    return entry - move if position.is_long else entry + move
