"""position reads. The decoder is pure and tested against a real
Reader.getPosition return recorded from a fork position (the fork lifecycle test)."""

import json
from pathlib import Path

from eth_abi import encode as abi_encode
from eth_account import Account

from gmxexec import feeds
from gmxexec.env import FOUNDRY_TEST_MNEMONIC
from gmxexec.positions import POSITION_PROPS, decode_position, position_key

FIX = json.loads((Path(__file__).parent / "fixtures" / "position_health.json").read_text(encoding="utf-8"))
MARKET = FIX["market"]


def _creator():
    Account.enable_unaudited_hdwallet_features()
    return Account.from_mnemonic(FOUNDRY_TEST_MNEMONIC, account_path="m/44'/60'/0'/0/2")


def test_position_key_matches_the_recorded_key():
    """keccak256(abi.encode(account, market, collateral, isLong)) — recomputed and pinned."""
    key = position_key(_creator().address, MARKET["address"], MARKET["long_token"], True)
    assert "0x" + key.hex() == FIX["key"]


def test_decode_real_position():
    pos = decode_position(bytes.fromhex(FIX["position_raw"][2:]))
    assert pos.account.lower() == _creator().address.lower()
    assert pos.market.lower() == MARKET["address"].lower()
    assert pos.collateral_token.lower() == MARKET["long_token"].lower()  # WETH collateral
    assert pos.is_long is True
    assert pos.size_usd == 200 * 10**30            # sizeInUsd = the requested $200
    # collateral is the 0.1 WETH deposit minus the position fee taken on open
    assert 99 * 10**15 < pos.collateral_amount <= 10**17
    assert pos.size_tokens > 0 and not pos.is_empty


def test_pending_impact_field_is_decoded():
    """The int256 pendingImpactAmount is present — the field older decoders drop (§8)."""
    pos = decode_position(bytes.fromhex(FIX["position_raw"][2:]))
    assert hasattr(pos, "pending_impact") and isinstance(pos.pending_impact, int)


def test_empty_position_reads_as_empty():
    zero = "0x" + "00" * 20
    raw = abi_encode([POSITION_PROPS], [((zero, zero, zero), (0,) * 10, (False,))])
    pos = decode_position(raw)
    assert pos.is_empty and pos.size_usd == 0 and pos.collateral_amount == 0
