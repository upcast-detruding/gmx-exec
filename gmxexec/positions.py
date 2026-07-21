"""Position reads. The position key and `Reader.getPosition` (the
`Position.Props` struct, decoded by field name — including `pendingImpactAmount`, the field
older decoders miss). Liquidation health is `health.py`; this is the state read it builds on.
"""

from __future__ import annotations

from dataclasses import dataclass

from eth_abi import decode as abi_decode
from eth_abi import encode as abi_encode

from . import addresses, feeds

# Position.Props: (Addresses, Numbers, Flags). Numbers[3] is the int256 pendingImpactAmount.
POSITION_PROPS = (
    "((address,address,address),"
    "(uint256,uint256,uint256,int256,uint256,uint256,uint256,uint256,uint256,uint256),"
    "(bool))"
)


def position_key(account: str, market: str, collateral_token: str, is_long: bool) -> bytes:
    """keccak256(abi.encode(account, market, collateralToken, isLong)) — Position.getPositionKey."""
    return feeds.keccak(abi_encode(["address", "address", "address", "bool"],
                                   [account, market, collateral_token, is_long]))


@dataclass(frozen=True)
class Position:
    account: str
    market: str
    collateral_token: str
    size_usd: int              # sizeInUsd (10^30)
    size_tokens: int           # sizeInTokens (index base units)
    collateral_amount: int     # collateralAmount (collateral token base units)
    pending_impact: int        # pendingImpactAmount (int256)
    borrowing_factor: int
    funding_fee_amount_per_size: int
    long_token_claimable_funding_per_size: int
    short_token_claimable_funding_per_size: int
    increased_at_time: int
    decreased_at_time: int
    is_long: bool

    @property
    def is_empty(self) -> bool:
        """A key with no position (or a closed one) reads back all zeros."""
        return self.size_usd == 0 and self.collateral_amount == 0


def decode_position(raw: bytes) -> Position:
    """Decode a Reader.getPosition return. Pure — the fixture tests exercise this offline."""
    (props,) = abi_decode([POSITION_PROPS], raw)
    addr, nums, flags = props
    return Position(
        account=addr[0], market=addr[1], collateral_token=addr[2],
        size_usd=nums[0], size_tokens=nums[1], collateral_amount=nums[2], pending_impact=nums[3],
        borrowing_factor=nums[4], funding_fee_amount_per_size=nums[5],
        long_token_claimable_funding_per_size=nums[6], short_token_claimable_funding_per_size=nums[7],
        increased_at_time=nums[8], decreased_at_time=nums[9], is_long=flags[0],
    )


def get_position(key: bytes, block: int | str = "latest") -> Position:
    """Read one position from the Reader by key."""
    data = "0x" + (feeds.selector("getPosition(address,bytes32)")
                   + feeds.abi_address(addresses.ADDRESSES["DataStore"]) + key).hex()
    raw = feeds.call(addresses.ADDRESSES["Reader"], data, block)
    if raw is None:
        raise feeds._rpc.RpcError("Reader.getPosition returned empty")
    return decode_position(bytes.fromhex(raw[2:]))
