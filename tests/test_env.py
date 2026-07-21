"""the environment refusals. Offline."""

import sys

import pytest

from gmxexec.env import assert_backend, assert_python, sign_roundtrip_selfcheck
from gmxexec.errors import StartupRefusal


def test_sign_recover_roundtrip():
    """The environment gate's round-trip: derive from the public mnemonic, sign, recover.
    Works without coincurve (native backend); this checks the pipeline, not the backend."""
    sign_roundtrip_selfcheck()  # raises StartupRefusal on failure


def test_python_version_wall(monkeypatch):
    for bad in ((3, 14, 0, "final", 0), (3, 9, 0, "final", 0)):
        monkeypatch.setattr(sys, "version_info", bad)
        with pytest.raises(StartupRefusal):
            assert_python()


def test_python_version_accepts_supported(monkeypatch):
    for good in ((3, 10, 0, "final", 0), (3, 13, 2, "final", 0)):
        monkeypatch.setattr(sys, "version_info", good)
        assert_python()  # no raise


def test_backend_assertion_refuses_native(monkeypatch):
    """The silent non-constant-time fallback must be refused for a spending key."""
    monkeypatch.delenv("ECC_BACKEND_CLASS", raising=False)
    monkeypatch.setattr("gmxexec.env._default_backend_name", lambda: "eth_keys.backends.NativeECCBackend")
    with pytest.raises(StartupRefusal):
        assert_backend()


def test_backend_assertion_accepts_coincurve(monkeypatch):
    monkeypatch.delenv("ECC_BACKEND_CLASS", raising=False)
    monkeypatch.setattr("gmxexec.env._default_backend_name", lambda: "eth_keys.backends.CoinCurveECCBackend")
    assert_backend()  # no raise


def test_backend_override_is_a_refusal(monkeypatch):
    """An override cannot bypass the check — it can only fail it."""
    monkeypatch.setattr("gmxexec.env._default_backend_name", lambda: "eth_keys.backends.CoinCurveECCBackend")
    monkeypatch.setenv("ECC_BACKEND_CLASS", "eth_keys.backends.NativeECCBackend")
    with pytest.raises(StartupRefusal):
        assert_backend()
