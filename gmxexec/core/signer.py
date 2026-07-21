"""The signer — the ONLY module that holds key material.

Raw key bytes never exist in plaintext anywhere: no file, no env var, no argv, no log, no
exception. At rest only inside a V3 scrypt keyfile whose PATH comes from `GMX_EXEC_KEYFILE`;
the passphrase is prompted interactively at startup and never stored. Exposes exactly
`address` and `sign(unsigned_tx) -> raw_bytes` — one signing operation, type-2 only, no
message signing, no arbitrary payloads. Exceptions are wrapped so no message can carry the
key, and `__repr__` is redacted.
"""

from __future__ import annotations

import getpass
import os

from eth_account import Account

from ..env import assert_backend
from ..errors import SignerError

KEYFILE_ENV = "GMX_EXEC_KEYFILE"


class Signer:
    __slots__ = ("_account", "address")

    def __init__(self, account) -> None:
        object.__setattr__(self, "_account", account)
        object.__setattr__(self, "address", account.address)

    def sign(self, unsigned_tx: dict) -> bytes:
        """Sign a type-2 transaction built by tx.py; return the raw broadcastable bytes."""
        if unsigned_tx.get("type") != 2:
            raise SignerError("only type-2 transactions may be signed")
        try:
            return bytes(Account.sign_transaction(unsigned_tx, self._account.key).raw_transaction)
        except Exception as exc:  # noqa: BLE001 - wrapped so no message can carry the key
            raise SignerError(f"signing failed: {type(exc).__name__}") from None

    def __repr__(self) -> str:
        return f"<Signer {self.address} key=REDACTED>"


def load(prompt=getpass.getpass) -> Signer:
    """Load the dedicated hot-wallet signer. Refuses without the coincurve backend (the
    silent native fallback is not constant-time) or without a keyfile path."""
    assert_backend()
    path = os.environ.get(KEYFILE_ENV)
    if not path or not os.path.exists(path):
        raise SignerError(f"set {KEYFILE_ENV} to a V3 keyfile path")
    try:
        keyfile = open(path, encoding="utf-8").read()
        private_key = Account.decrypt(keyfile, prompt("keyfile passphrase: "))
        account = Account.from_key(private_key)
    except SignerError:
        raise
    except Exception as exc:  # noqa: BLE001 - never surface key bytes in a message
        raise SignerError(f"keyfile load failed: {type(exc).__name__}") from None
    return Signer(account)
