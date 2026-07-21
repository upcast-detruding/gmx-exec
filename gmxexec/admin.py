"""Admin sends — the bounded second pass type. Some legitimate sends cannot
carry a GatePass: an ERC20 approve is not an ExchangeRouter call (there is no order to
simulate), and the referral clear is a direct ReferralStorage call ([C5]). These travel a
CLOSED, hardcoded allowlist of exactly three (target, selector, invariant) entries.

admin.py is the SOLE constructor of AdminPass, and mints one only after the per-entry
invariants hold and a plain eth_call preflight succeeds (not the order sentinel, which
does not apply). Inert: it builds calldata and reads; the core does the signing.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass

from . import addresses, feeds
from .errors import AdminError

_ZERO_BYTES32 = b"\x00" * 32

# The closed allowlist. Adding an entry requires editing this tuple AND the test in the
# same commit (`test_admin_allowlist_closed`). Three, no more.
ALLOWLIST = ("approve_router", "clear_referral", "claim_funding_fees")


@dataclass(frozen=True)
class AdminPass:
    intent_hash: str    # sha256 of the calldata to send
    block: int          # the preflight block (freshness, like a GatePass)
    target: str         # the contract the tx goes to
    selector: str       # the 4-byte selector, for the journal/audit


def _preflight(from_address: str, target: str, data: bytes, block: int | str) -> None:
    """A plain eth_call must succeed (no revert) before an admin send is authorized."""
    response = feeds.eth_call_raw({"from": from_address, "to": target, "data": "0x" + data.hex()}, block)
    if "result" not in response:
        message = (response.get("error") or {}).get("message", "reverted")
        raise AdminError(f"preflight failed: {message[:80]}")


def _mint(from_address: str, target: str, data: bytes) -> AdminPass:
    block = feeds.block_number()
    _preflight(from_address, target, data, block)
    return AdminPass(hashlib.sha256(data).hexdigest(), block, target, "0x" + data[:4].hex())


def approve_router(account: str, token: str, amount: int, max_amount: int) -> tuple[str, bytes, AdminPass]:
    """ERC20.approve(Router, amount). Spender is the Router (never ExchangeRouter, §16
    [C6]); the amount must be exact and within the configured allowance bound (§8)."""
    if amount <= 0 or amount > max_amount:
        raise AdminError(f"approve amount {amount} outside (0, {max_amount}]")
    spender = addresses.ADDRESSES["Router"]
    data = feeds.selector("approve(address,uint256)") + feeds.abi_address(spender) + feeds.abi_uint(amount)
    return token, data, _mint(account, token, data)


def clear_referral(account: str) -> tuple[str, bytes, AdminPass]:
    """ReferralStorage.setTraderReferralCodeByUser(bytes32(0)) — the only referral write
    this library ever makes, and only to zero."""
    target = addresses.ADDRESSES["ReferralStorage_candidate"]
    data = feeds.selector("setTraderReferralCodeByUser(bytes32)") + _ZERO_BYTES32
    return target, data, _mint(account, target, data)


def claim_funding_fees(account: str, markets: list[str], tokens: list[str], receiver: str) -> tuple[str, bytes, AdminPass]:
    """ExchangeRouter.claimFundingFees(markets, tokens, receiver). Receiver must be the
    configured reserve EOA — never an arbitrary address."""
    from eth_abi import encode as _abi_encode

    if receiver.lower() != account.lower():
        raise AdminError("claim receiver must be the owner account")
    if not markets or len(markets) != len(tokens):
        raise AdminError("markets and tokens must be non-empty and aligned")
    target = addresses.ADDRESSES["ExchangeRouter"]
    data = feeds.selector("claimFundingFees(address[],address[],address)") + _abi_encode(
        ["address[]", "address[]", "address"], [markets, tokens, receiver])
    return target, data, _mint(account, target, data)
