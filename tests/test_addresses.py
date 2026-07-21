"""The address book, selector table, dispatcher matcher, and self-test battery.

Offline. Selectors are pinned against the researched dispatcher values; the battery's
network steps run against a stub transport, so the ordering/refusal logic is tested
without a wire. The live reads run through `run_battery` against a real endpoint, and
were validated against Arbitrum when this slice was built (see the commit).
"""

import json
from pathlib import Path

import pytest

from gmxexec import addresses as A
from gmxexec import env, feeds

FIX = Path(__file__).parent / "fixtures"

GOOD_CODE = json.loads((FIX / "exchange_router_dispatch.json").read_text(encoding="utf-8"))["code"]


def test_selectors_match_the_researched_dispatcher():
    """A wrong signature string yields a wrong selector — caught here against the design"""
    for name, expected in A.KNOWN_SELECTORS.items():
        assert "0x" + A.SELECTORS[name].hex() == expected, name


def test_every_selector_recomputes_from_its_signature():
    for name, sig in A.SIGNATURES.items():
        assert A.SELECTORS[name] == feeds.selector(sig), name


def test_addresses_match_deployment_manifest():
    manifest = {k: v for k, v in json.loads((FIX / "deployments.json").read_text(encoding="utf-8")).items()
                if not k.startswith("_")}
    assert set(manifest) == set(A.ADDRESSES), "address book and manifest disagree on which contracts exist"
    for name, addr in manifest.items():
        assert A.ADDRESSES[name].lower() == addr.lower(), name


def test_dispatcher_scan_finds_present_and_rejects_absent():
    assert A.dispatcher_has_selector(GOOD_CODE, A.SELECTORS["createOrder"])
    legacy_no_datalist = bytes.fromhex("6996807b")  # the pre-v2.2 createOrder selector
    assert not A.dispatcher_has_selector(GOOD_CODE, legacy_no_datalist)


# --- the battery, against a stub transport --------------------------------------------

class StubTransport:
    """Configurable stand-in for feeds. Defaults make every step pass."""

    def __init__(self, *, has_role=True, code=GOOD_CODE, uint=210_000, call_answer="0x" + "00" * 32,
                 boolean=False):
        self._has_role, self._code, self._uint = has_role, code, uint
        self._call_answer, self._bool = call_answer, boolean

    def has_role(self, account, role_key, role_store):
        return self._has_role

    def get_code(self, addr):
        return self._code

    def get_uint(self, key):
        return self._uint

    def get_bool(self, key):
        return self._bool

    def call(self, to, data, block="latest"):
        return self._call_answer


@pytest.fixture
def _env_ok(monkeypatch):
    """Neutralize the interpreter/backend checks so battery tests exercise ordering, not
    the env (test_env covers that). Lets the suite run on any interpreter."""
    monkeypatch.setattr(env, "assert_python", lambda: None)
    monkeypatch.setattr(env, "sign_roundtrip_selfcheck", lambda: None)
    monkeypatch.setattr(env, "assert_backend", lambda: None)


def test_dry_run_runs_every_step_in_order(_env_ok):
    results = A.run_battery(A.BatteryConfig(account=A.ADDRESSES["WNT"], live=False), StubTransport())
    assert [r.number for r in results] == [1, 2, 3, 4, 5, 6, 7, 8, 9]
    assert all(r.passed for r in results), [(r.number, r.note) for r in results if not r.passed]


def test_live_stops_at_the_first_failure(_env_ok):
    tp = StubTransport(has_role=False)  # step 3 fails
    results = A.run_battery(A.BatteryConfig(account=A.ADDRESSES["WNT"], live=True), tp)
    assert results[-1].number == 3 and not results[-1].passed
    assert [r.number for r in results] == [1, 2, 3]  # 4+ never reached


def test_zero_datastore_read_is_refused(_env_ok):
    """A zero gas base means a wrong key — the founding-bug catcher."""
    results = A.run_battery(A.BatteryConfig(account=A.ADDRESSES["WNT"], live=False),
                            StubTransport(uint=0))
    step5 = next(r for r in results if r.number == 5)
    assert not step5.passed


def test_disabled_feature_flag_is_refused(_env_ok):
    results = A.run_battery(A.BatteryConfig(account=A.ADDRESSES["WNT"], live=False),
                            StubTransport(boolean=True))  # execute feature disabled
    step7 = next(r for r in results if r.number == 7)
    assert not step7.passed


def test_battery_values_carry_no_wallet_absolutes(_env_ok):
    """Balances identify a wallet (docs/opsec.md). No step may log one."""
    results = A.run_battery(A.BatteryConfig(account=A.ADDRESSES["WNT"], live=False), StubTransport())
    for r in results:
        for key in r.values:
            assert "balance" not in key.lower(), f"step {r.number} logs {key}"
