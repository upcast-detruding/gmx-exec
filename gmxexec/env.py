"""Environment refusals — the checks that must pass before the engine may run.

Folded into the self-test battery as step 1. Everything here is offline and cheap;
the point is to fail loud and early on a setup that could sign unsafely or resolve
dependencies wrong, rather than discover it at broadcast time.
"""

from __future__ import annotations

import os
import sys

from .errors import StartupRefusal

# The one source of dev/test key material: the public Foundry/anvil mnemonic. Deriving
# from it means no 64-hex private-key literal and no 40-hex address literal ever exists
# in the tree for opsec_scan.py to catch. It is not secret.
FOUNDRY_TEST_MNEMONIC = "test test test test test test test test test test test junk"
_ACCOUNT_0_PATH = "m/44'/60'/0'/0/0"

_MIN = (3, 10)
_WALL = (3, 14)  # exclusive: coincurve ships no cp314 wheels (VERIFICATION [C12])


def assert_python() -> None:
    """Refuse an interpreter outside [3.10, 3.14). 3.14 has no coincurve wheels and
    the Windows source build fails."""
    v = sys.version_info[:2]
    if not (_MIN <= v < _WALL):
        raise StartupRefusal("python", f"need >=3.10,<3.14; running {v[0]}.{v[1]}")


def _default_backend_name() -> str:
    """The eth-keys default backend, as a dotted string. Isolated so tests can drive
    both branches without a real coincurve install."""
    from eth_keys.backends import get_default_backend_class

    cls = get_default_backend_class()
    return cls if isinstance(cls, str) else f"{cls.__module__}.{cls.__name__}"


def assert_backend() -> None:
    """Refuse unless eth-keys resolves the coincurve backend.

    The pure-Python NativeECCBackend is a SILENT fallback when coincurve is absent, and
    it is not constant-time (VERIFICATION [C12], RISKS R22). A spending key must never
    be signed with it. `ECC_BACKEND_CLASS` is honored only to *fail*: an override is a
    refusal, never a bypass.
    """
    if os.environ.get("ECC_BACKEND_CLASS"):
        raise StartupRefusal("backend", "ECC_BACKEND_CLASS override is not permitted")
    name = _default_backend_name()
    if "CoinCurve" not in name:
        raise StartupRefusal("backend", f"coincurve backend required; resolved {name}")


def sign_roundtrip_selfcheck() -> None:
    """Sign and recover a throwaway type-2 tx offline; prove the signing stack is wired.

    The key is derived from the public Foundry mnemonic (anvil account 0), so nothing
    secret and no hex literal is involved. This runs even without coincurve — it checks
    the *pipeline*; `assert_backend` checks the backend is safe for a real key.
    """
    from eth_account import Account

    Account.enable_unaudited_hdwallet_features()
    acct = Account.from_mnemonic(FOUNDRY_TEST_MNEMONIC, account_path=_ACCOUNT_0_PATH)
    tx = {
        "chainId": 42161, "nonce": 0, "to": acct.address, "value": 0,
        "gas": 21000, "maxFeePerGas": 10**8, "maxPriorityFeePerGas": 0,
        "data": b"", "type": 2,
    }
    signed = Account.sign_transaction(tx, acct.key)
    if Account.recover_transaction(signed.raw_transaction) != acct.address:
        raise StartupRefusal("sign", "sign/recover roundtrip did not return the signer")
