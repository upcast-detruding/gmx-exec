"""admin sends — the bounded second pass type. Offline; feeds is stubbed."""

import pytest

from gmxexec import addresses, admin, feeds
from gmxexec.admin import ALLOWLIST, AdminPass
from gmxexec.errors import AdminError

ACCOUNT = "0x" + "11" * 20
USDC = "0xaf88d065e77c8cC2239327C5EDb3A432268e5831"
MKT = "0x70d95587d40A2caf56bd97485aB3Eec10Bee6336"


@pytest.fixture
def preflight_ok(monkeypatch):
    monkeypatch.setattr(feeds, "block_number", lambda: 500)
    monkeypatch.setattr(feeds, "eth_call_raw", lambda *a, **k: {"result": "0x" + "00" * 32})


def test_allowlist_is_closed_at_three(preflight_ok):
    # Adding an entry requires editing this assertion and the ALLOWLIST in the same commit.
    assert ALLOWLIST == ("approve_router", "clear_referral", "claim_funding_fees")


def test_approve_targets_the_token_with_router_as_spender(preflight_ok):
    target, data, ap = admin.approve_router(ACCOUNT, USDC, amount=1000, max_amount=10**9)
    assert target == USDC and isinstance(ap, AdminPass)
    assert data[:4] == feeds.selector("approve(address,uint256)")
    # spender is the Router (never ExchangeRouter)
    assert data[4 + 12:4 + 32].hex() == addresses.ADDRESSES["Router"][2:].lower()


def test_approve_amount_bounds_are_enforced(preflight_ok):
    with pytest.raises(AdminError):
        admin.approve_router(ACCOUNT, USDC, amount=0, max_amount=10**9)
    with pytest.raises(AdminError):
        admin.approve_router(ACCOUNT, USDC, amount=10**9 + 1, max_amount=10**9)


def test_clear_referral_is_to_zero_only(preflight_ok):
    target, data, ap = admin.clear_referral(ACCOUNT)
    assert target == addresses.ADDRESSES["ReferralStorage_candidate"]
    assert data[:4] == feeds.selector("setTraderReferralCodeByUser(bytes32)")
    assert data[4:] == b"\x00" * 32  # bytes32(0)


def test_claim_receiver_must_be_the_account(preflight_ok):
    admin.claim_funding_fees(ACCOUNT, [MKT], [USDC], receiver=ACCOUNT)  # ok
    with pytest.raises(AdminError):
        admin.claim_funding_fees(ACCOUNT, [MKT], [USDC], receiver="0x" + "22" * 20)


def test_claim_markets_and_tokens_must_align(preflight_ok):
    with pytest.raises(AdminError):
        admin.claim_funding_fees(ACCOUNT, [MKT], [USDC, USDC], receiver=ACCOUNT)


def test_preflight_revert_is_a_refusal(monkeypatch):
    monkeypatch.setattr(feeds, "block_number", lambda: 500)
    monkeypatch.setattr(feeds, "eth_call_raw", lambda *a, **k: {"error": {"message": "reverted"}})
    with pytest.raises(AdminError):
        admin.clear_referral(ACCOUNT)
