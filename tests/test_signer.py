"""the signer holds the only key material and exposes one signing operation.
Runs on the 3.13 gate venv (coincurve present); the backend-refusal path is monkeypatched."""

import json

import pytest
from eth_account import Account

from gmxexec.core import signer as signer_mod
from gmxexec.core.signer import Signer, load
from gmxexec.env import FOUNDRY_TEST_MNEMONIC
from gmxexec.errors import SignerError, StartupRefusal

PASSPHRASE = "correct horse battery staple"


@pytest.fixture
def keyfile(tmp_path, monkeypatch):
    Account.enable_unaudited_hdwallet_features()
    acct = Account.from_mnemonic(FOUNDRY_TEST_MNEMONIC, account_path="m/44'/60'/0'/0/0")
    path = tmp_path / "key.json"
    path.write_text(json.dumps(Account.encrypt(acct.key, PASSPHRASE)), encoding="utf-8")
    monkeypatch.setenv(signer_mod.KEYFILE_ENV, str(path))
    return acct.address


def test_load_and_sign_a_type2_tx(keyfile):
    s = load(prompt=lambda _msg: PASSPHRASE)
    assert s.address == keyfile
    raw = s.sign({"type": 2, "chainId": 42161, "to": keyfile, "value": 0,
                  "nonce": 0, "maxFeePerGas": 10**8, "maxPriorityFeePerGas": 0, "gas": 21000, "data": "0x"})
    assert isinstance(raw, bytes) and Account.recover_transaction(raw) == keyfile


def test_only_type2_may_be_signed(keyfile):
    s = load(prompt=lambda _msg: PASSPHRASE)
    with pytest.raises(SignerError):
        s.sign({"type": 0, "to": keyfile, "nonce": 0, "gasPrice": 10**8, "gas": 21000, "value": 0})


def test_surface_is_address_and_sign_only():
    public = [n for n in dir(Signer) if not n.startswith("_")]
    assert set(public) == {"address", "sign"}


def test_repr_is_redacted(keyfile):
    s = load(prompt=lambda _msg: PASSPHRASE)
    assert "REDACTED" in repr(s) and s.address in repr(s)


def test_wrong_passphrase_error_carries_no_key(keyfile):
    with pytest.raises(SignerError) as exc:
        load(prompt=lambda _msg: "wrong")
    # the message names the failure type only, never key bytes or the passphrase
    assert "wrong" not in str(exc.value) and "key" not in str(exc.value).lower().replace("keyfile", "")


def test_missing_keyfile_env_refuses(monkeypatch):
    monkeypatch.delenv(signer_mod.KEYFILE_ENV, raising=False)
    with pytest.raises(SignerError):
        load(prompt=lambda _msg: PASSPHRASE)


def test_backend_assertion_refuses(keyfile, monkeypatch):
    monkeypatch.setattr("gmxexec.env._default_backend_name", lambda: "eth_keys.backends.NativeECCBackend")
    monkeypatch.delenv("ECC_BACKEND_CLASS", raising=False)
    with pytest.raises(StartupRefusal):  # the silent native fallback is refused before load
        load(prompt=lambda _msg: PASSPHRASE)
