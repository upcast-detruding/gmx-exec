"""DataStore key derivations, and EventEmitter event-name hashes.

Keys are derived at runtime and never hardcoded, because a wrong key does not raise:
`getUint` returns 0 and `getAddress` returns the zero address. Both look like answers.

TWO HASHING SCHEMES LIVE IN THIS CODEBASE.

    Keys.sol constants and keys   keccak256(abi.encode(...))
    EventEmitter eventNameHash    keccak256(bytes(name))     <- raw UTF-8

The second is because `eventNameHash` is an indexed `string` event parameter, and
Solidity hashes indexed dynamic types over their raw bytes. Confusing them matches zero
events, silently. Hence `data_store_constant` and `event_name_hash` are named apart.
"""

from __future__ import annotations

from .keccak import keccak256

# gmx-synthetics, Arbitrum, from the published deployment manifests.
DATA_STORE = "0xFD70de6b91282D8017aA4E741e9Ae325CAb992d8"
EVENT_EMITTER = "0xC8ee91A54287DB53897056e12D9819156D3822Fb"


# --- ABI encoding of the argument types we need -------------------------------------

def abi_string(value: bytes) -> bytes:
    """abi.encode(string): offset, length, right-padded bytes."""
    return (32).to_bytes(32, "big") + len(value).to_bytes(32, "big") + value + b"\x00" * (-len(value) % 32)


def abi_address(addr: str) -> bytes:
    body = addr[2:] if addr.startswith(("0x", "0X")) else addr
    if len(body) != 40:
        raise ValueError(f"not a 20-byte address: {addr!r}")
    return bytes.fromhex(body.lower().rjust(64, "0"))


def abi_bool(value: bool) -> bytes:
    return (1 if value else 0).to_bytes(32, "big")


def abi_uint(value: int) -> bytes:
    if value < 0:
        raise ValueError("uint must be non-negative")
    return value.to_bytes(32, "big")


# --- Keys.sol ------------------------------------------------------------------------

def data_store_constant(name: str) -> bytes:
    """A `Keys.sol` top-level constant: keccak256(abi.encode("NAME"))."""
    return keccak256(abi_string(name.encode()))


FUNDING_FEE_AMOUNT_PER_SIZE = data_store_constant("FUNDING_FEE_AMOUNT_PER_SIZE")
CLAIMABLE_FUNDING_AMOUNT_PER_SIZE = data_store_constant("CLAIMABLE_FUNDING_AMOUNT_PER_SIZE")
CUMULATIVE_BORROWING_FACTOR = data_store_constant("CUMULATIVE_BORROWING_FACTOR")
OPEN_INTEREST = data_store_constant("OPEN_INTEREST")
OPEN_INTEREST_IN_TOKENS = data_store_constant("OPEN_INTEREST_IN_TOKENS")
USE_OPEN_INTEREST_IN_TOKENS_FOR_BALANCE = data_store_constant("USE_OPEN_INTEREST_IN_TOKENS_FOR_BALANCE")
SKIP_BORROWING_FEE_FOR_SMALLER_SIDE = data_store_constant("SKIP_BORROWING_FEE_FOR_SMALLER_SIDE")
PRICE_FEED = data_store_constant("PRICE_FEED")
PRICE_FEED_MULTIPLIER = data_store_constant("PRICE_FEED_MULTIPLIER")
MARKET_LIST = data_store_constant("MARKET_LIST")
POSITION_FEE_FACTOR = data_store_constant("POSITION_FEE_FACTOR")
THRESHOLD_FOR_STABLE_FUNDING = data_store_constant("THRESHOLD_FOR_STABLE_FUNDING")


def funding_fee_amount_per_size_key(market: str, collateral_token: str, is_long: bool) -> bytes:
    """Cumulative funding *paid*, in collateral token base units per unit of size."""
    return keccak256(FUNDING_FEE_AMOUNT_PER_SIZE + abi_address(market) + abi_address(collateral_token) + abi_bool(is_long))


def claimable_funding_amount_per_size_key(market: str, collateral_token: str, is_long: bool) -> bytes:
    """Cumulative funding *received*, same units."""
    return keccak256(CLAIMABLE_FUNDING_AMOUNT_PER_SIZE + abi_address(market) + abi_address(collateral_token) + abi_bool(is_long))


def cumulative_borrowing_factor_key(market: str, is_long: bool) -> bytes:
    """Cumulative borrowing, a 1e30-scaled fraction of position size. Always a cost."""
    return keccak256(CUMULATIVE_BORROWING_FACTOR + abi_address(market) + abi_bool(is_long))


def open_interest_key(market: str, collateral_token: str, is_long: bool) -> bytes:
    """Open interest in USD (1e30). Stored per collateral token: sum both to get a side."""
    return keccak256(OPEN_INTEREST + abi_address(market) + abi_address(collateral_token) + abi_bool(is_long))


def open_interest_in_tokens_key(market: str, collateral_token: str, is_long: bool) -> bytes:
    """Open interest in index-token base units. Also stored per collateral token."""
    return keccak256(OPEN_INTEREST_IN_TOKENS + abi_address(market) + abi_address(collateral_token) + abi_bool(is_long))


def price_feed_key(token: str) -> bytes:
    """The Chainlink aggregator behind a token. For data-stream-priced tokens this is a
    VALIDATION BOUND (a 50% one), not the execution price — see prices.py."""
    return keccak256(PRICE_FEED + abi_address(token))


def price_feed_multiplier_key(token: str) -> bytes:
    """10^(60 - feed decimals - token decimals): feed answer x this / 1e30 = GMX price."""
    return keccak256(PRICE_FEED_MULTIPLIER + abi_address(token))


def position_fee_factor_key(market: str, balance_was_improved: bool) -> bytes:
    """Position fee as a 1e30 fraction of size; the bool is whether the trade reduced
    the skew. A balancing entry pays the True fee to open and the False fee to close."""
    return keccak256(POSITION_FEE_FACTOR + abi_address(market) + abi_bool(balance_was_improved))


def threshold_for_stable_funding_key(market: str) -> bytes:
    """The skew fraction above which the funding factor still ratchets upward."""
    return keccak256(THRESHOLD_FOR_STABLE_FUNDING + abi_address(market))


def market_prop_key(market: str, prop: str) -> bytes:
    """MarketStoreUtils property keys hash abi.encode(market, CONSTANT) — the market
    FIRST, the reverse of every Keys.sol derivation above. A third scheme to confuse.

    `prop` is one of MARKET_TOKEN / INDEX_TOKEN / LONG_TOKEN / SHORT_TOKEN. The
    MARKET_TOKEN prop returns the market's own address, which callers can use as a
    self-check that this derivation is still right.
    """
    if prop not in ("MARKET_TOKEN", "INDEX_TOKEN", "LONG_TOKEN", "SHORT_TOKEN"):
        raise ValueError(f"not a MarketStoreUtils property: {prop!r}")
    return keccak256(abi_address(market) + data_store_constant(prop))


# --- EventEmitter --------------------------------------------------------------------

def event_name_hash(name: str) -> bytes:
    """topics[1] of EventLog1/EventLog2: an indexed string, hashed over raw bytes.

    NOT keccak256(abi.encode(name)). See the module docstring.
    """
    return keccak256(name.encode())


# emitEventLog1(name, Cast.toBytes32(market), data) -> topics[2] is the market.
FUNDING_FEE_AMOUNT_PER_SIZE_UPDATED = event_name_hash("FundingFeeAmountPerSizeUpdated")
CLAIMABLE_FUNDING_AMOUNT_PER_SIZE_UPDATED = event_name_hash("ClaimableFundingAmountPerSizeUpdated")
CUMULATIVE_BORROWING_FACTOR_UPDATED = event_name_hash("CumulativeBorrowingFactorUpdated")

# Oracle._emitOraclePriceUpdated -> topics[2] is the TOKEN, not the market. Prices are
# per token; one execution emits an update for every token the transaction priced.
ORACLE_PRICE_UPDATE = event_name_hash("OraclePriceUpdate")
