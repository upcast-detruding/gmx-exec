"""The unsigned transaction artifact. Inert: dry-run builds exactly this and
prints it, live signs exactly this — nothing recomputed between the two paths. Building it
never loads the core, so dry-run stays keyless.

Arbitrum type-2 fields: maxPriorityFeePerGas = 0, maxFeePerGas = 2 x basefee (§4.6). The
gas limit is generous — the keeper, not this tx, pays the order's execution gas; this tx
only pays for the create multicall itself.
"""

from __future__ import annotations

from . import addresses

ARBITRUM_CHAIN_ID = 42161


def build_unsigned(
    to: str,
    data: bytes,
    value_wei: int,
    nonce: int,
    max_fee_per_gas: int,
    gas_limit: int,
    *,
    chain_id: int = ARBITRUM_CHAIN_ID,
) -> dict:
    """The exact dict eth_account signs. Deterministic in its inputs — the dry-run
    artifact and the live-signed artifact are byte-identical when the inputs match."""
    if nonce < 0 or value_wei < 0 or gas_limit <= 0 or max_fee_per_gas <= 0:
        raise ValueError("nonce/value non-negative, gas/fee positive")
    return {
        "type": 2,
        "chainId": chain_id,
        "to": to,
        "value": value_wei,
        "data": "0x" + data.hex(),
        "nonce": nonce,
        "maxPriorityFeePerGas": 0,          # Arbitrum: no priority tip (§4.6)
        "maxFeePerGas": max_fee_per_gas,
        "gas": gas_limit,
    }


def to_exchange_router(data: bytes, value_wei: int, nonce: int, max_fee_per_gas: int, gas_limit: int) -> dict:
    """The common case: a create multicall to ExchangeRouter."""
    return build_unsigned(addresses.ADDRESSES["ExchangeRouter"], data, value_wei, nonce, max_fee_per_gas, gas_limit)
