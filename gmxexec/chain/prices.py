"""Per-sample index prices, reconstructed from `OraclePriceUpdate` logs.

Why logs and not state — settled 2026-07-09, against source and live chain:

- Execution prices reach the chain as signed reports in calldata. `Oracle.setPrices`
  writes them to `primaryPrices` and `clearAllPrices` wipes them in the SAME
  transaction (`OracleModule.withOraclePrices`). Between transactions the state is
  empty — verified: `primaryPrices(WETH)` is zeroes at `latest`. There is nothing to
  read at an arbitrary historical block.
- The Chainlink aggregator that `DataStore.priceFeedKey(token)` points at is real,
  but for tokens priced by the data-stream provider it is only a validation bound —
  and a loose one: `MAX_ORACLE_REF_PRICE_DEVIATION_FACTOR` is 50%. It is not what the
  market priced against. (Atomic actions are the exception: they cannot carry a
  signed report, so they use the on-chain feed — and their prices land in the same
  event stream, so consuming events covers both.)
- Every price the protocol actually used was emitted: `Oracle._emitOraclePriceUpdated`
  -> `EventLog1("OraclePriceUpdate")`, `topics[2] = token`. In a sampled window,
  every block that moved an accumulator also carried a same-block price update — the
  series aligns exactly with the points where money moved.

Logs come from receipts, not state, so none of this needs an archive node — public
endpoints serve them at depth, range-capped per request (`rpc.get_logs`).

Prices are on the GMX scale throughout: `token base units x price == USD x 1e30`
(so 10^(30 - decimals) per whole token). `min`/`max` come from the report's bid/ask;
`mid` is this library's valuation price, and using it is a named approximation.
"""

from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass
from typing import Iterable, Sequence

from . import keys, rpc
from .events import decode_event_log

# One getLogs request: comfortably under public range caps, ~8 minutes of Arbitrum.
SPAN = 2_000
# price_at gives up after walking this far back (~2 days at ~4 blocks/s). A market whose
# tokens went unpriced for two days is not one worth measuring.
MAX_LOOKBACK = 700_000


@dataclass(frozen=True)
class PricePoint:
    """One `OraclePriceUpdate` for one token: what the protocol priced it at, when."""

    block: int
    oracle_timestamp: int  # the report's observation time, not the block's
    min_price: int
    max_price: int
    provider: str  # data-stream vs on-chain-feed transactions mix in one stream

    def __post_init__(self) -> None:
        if self.min_price <= 0 or self.max_price < self.min_price:
            raise ValueError(f"bad price pair ({self.min_price}, {self.max_price}) at block {self.block}")

    @property
    def mid(self) -> int:
        """The valuation price. Named approximation: half the bid/ask spread."""
        return (self.min_price + self.max_price) // 2


# --- pure ------------------------------------------------------------------------------

def price_point_from_log(log: dict) -> PricePoint:
    """Decode one raw `eth_getLogs` entry. Refuses anything but OraclePriceUpdate."""
    expected = "0x" + keys.ORACLE_PRICE_UPDATE.hex()
    if log["topics"][1].lower() != expected:
        raise ValueError("not an OraclePriceUpdate log; check topics[1] before decoding")
    decoded = decode_event_log(bytes.fromhex(log["data"][2:]))
    return PricePoint(
        block=int(log["blockNumber"], 16),
        oracle_timestamp=int(decoded.items["timestamp"]),
        min_price=int(decoded.items["minPrice"]),
        max_price=int(decoded.items["maxPrice"]),
        provider=str(decoded.items["provider"]),
    )


def latest_at_or_before(points: Sequence[PricePoint], block: int) -> PricePoint:
    """The price in force at `block`: the newest update at or before it.

    `points` must be sorted by block, as `price_updates` returns them.
    """
    i = bisect_right([p.block for p in points], block)
    if i == 0:
        raise ValueError(f"no price at or before block {block}; earliest known is {points[0].block if points else 'none'}")
    return points[i - 1]


# --- network ---------------------------------------------------------------------------

def _topics(token: str) -> list[str | None]:
    return [None, "0x" + keys.ORACLE_PRICE_UPDATE.hex(), "0x" + keys.abi_address(token).hex()]


def price_updates(token: str, from_block: int, to_block: int) -> list[PricePoint]:
    """Every OraclePriceUpdate for `token` in the range, oldest first. Walks in
    SPAN-sized requests to stay under public getLogs caps."""
    out: list[PricePoint] = []
    start = from_block
    while start <= to_block:
        end = min(start + SPAN - 1, to_block)
        out += [price_point_from_log(lg) for lg in rpc.get_logs(keys.EVENT_EMITTER, _topics(token), start, end)]
        start = end + 1
    return out


def price_at(token: str, block: int, *, max_lookback: int = MAX_LOOKBACK) -> PricePoint:
    """The price in force at `block`, walking backwards until an update is found."""
    end = block
    while end > block - max_lookback:
        start = max(end - SPAN + 1, block - max_lookback, 0)
        logs = rpc.get_logs(keys.EVENT_EMITTER, _topics(token), start, end)
        if logs:
            return price_point_from_log(logs[-1])
        if start == 0:
            break
        end = start - 1
    raise rpc.RpcError(f"no OraclePriceUpdate for {token} within {max_lookback} blocks before {block}")


def prices_at(token: str, blocks: Iterable[int]) -> dict[int, PricePoint]:
    return {b: price_at(token, b) for b in blocks}
