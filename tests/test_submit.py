"""the exactly-once submitter. Offline — the RPC is faked, the journal is
real. Includes a real kill-injection crash-recovery test (the record survives the crash,
and recovery is exactly-once)."""

import hashlib
import subprocess
import sys
import time
from pathlib import Path

import pytest

from gmxexec import feeds
from gmxexec.core.journal import Journal
from gmxexec.core.submit import Submitter
from gmxexec.errors import NonceAuthorityViolation, PassError, SubmitError
from gmxexec.simgate import GatePass

LANE = Path(__file__).resolve().parent.parent
DATA = bytes.fromhex("ac9650d8" + "00" * 32)  # any calldata; the hash is what matters


class StubSigner:
    address = "0x" + "ab" * 20

    def sign(self, unsigned_tx):
        return bytes.fromhex("02f8") + hashlib.sha256(repr(unsigned_tx).encode()).digest()


class FakeRpc:
    def __init__(self, *, pending=0, latest=0, receipt=None):
        self.pending, self.latest, self.receipt = pending, latest, receipt
        self.sent, self.calls = [], []

    def __call__(self, method, params):
        self.calls.append(method)
        if method == "eth_getTransactionCount":
            return hex(self.pending if params[1] == "pending" else self.latest)
        if method == "eth_sendRawTransaction":
            self.sent.append(params[0])
            return "0x" + "11" * 32
        if method == "eth_getTransactionReceipt":
            return self.receipt
        raise AssertionError(f"unexpected method {method}")


def _fresh_pass(data=DATA, block=100):
    return GatePass(hashlib.sha256(data).hexdigest(), block, "prices")


def _submitter(tmp_path, fake, monkeypatch, block=100):
    monkeypatch.setattr(feeds, "block_number", lambda: block)
    journal = Journal(tmp_path)
    journal.acquire()
    sub = Submitter(StubSigner(), journal, endpoints=["http://stub"])
    monkeypatch.setattr(sub, "_rpc", fake)
    return sub, journal


def test_happy_path_journals_and_confirms(tmp_path, monkeypatch):
    fake = FakeRpc(pending=0, receipt={"status": "0x1"})
    sub, journal = _submitter(tmp_path, fake, monkeypatch)
    tx_hash = sub.send(_fresh_pass(), DATA, 10**15, 40_000_000, 6_000_000,
                       now=lambda: 0.0, sleep=lambda _s: None)
    assert tx_hash == "0x" + "11" * 32
    assert [e["kind"] for e in journal.entries()] == ["SIGNED", "BROADCAST", "CONFIRMED"]
    journal.release()


def test_no_pass_is_refused(tmp_path, monkeypatch):
    sub, journal = _submitter(tmp_path, FakeRpc(), monkeypatch)
    with pytest.raises(PassError):
        sub.send(None, DATA, 0, 40_000_000, 6_000_000)
    journal.release()


def test_hash_mismatch_is_refused(tmp_path, monkeypatch):
    sub, journal = _submitter(tmp_path, FakeRpc(), monkeypatch)
    with pytest.raises(PassError):
        sub.send(_fresh_pass(b"different"), DATA, 0, 40_000_000, 6_000_000)
    journal.release()


def test_stale_pass_is_refused(tmp_path, monkeypatch):
    sub, journal = _submitter(tmp_path, FakeRpc(), monkeypatch, block=1000)  # pass.block=100
    with pytest.raises(PassError):
        sub.send(_fresh_pass(), DATA, 0, 40_000_000, 6_000_000)
    journal.release()


def test_chain_ahead_of_journal_halts(tmp_path, monkeypatch):
    fake = FakeRpc(pending=7)
    sub, journal = _submitter(tmp_path, fake, monkeypatch)
    journal.append("SIGNED", nonce=5)
    journal.append("CONFIRMED", nonce=5, status=1)
    with pytest.raises(NonceAuthorityViolation):
        sub.send(_fresh_pass(), DATA, 0, 40_000_000, 6_000_000)  # 7 > 5+1 => foreign signer
    journal.release()


def test_in_flight_blocks_a_new_send(tmp_path, monkeypatch):
    sub, journal = _submitter(tmp_path, FakeRpc(pending=5), monkeypatch)
    journal.append("SIGNED", nonce=5)  # no terminal => in-flight
    with pytest.raises(NonceAuthorityViolation):
        sub.send(_fresh_pass(), DATA, 0, 40_000_000, 6_000_000)
    journal.release()


def test_reconcile_landed_confirms(tmp_path, monkeypatch):
    sub, journal = _submitter(tmp_path, FakeRpc(latest=6), monkeypatch)
    journal.append("SIGNED", nonce=5)
    sub.reconcile()  # chain latest 6 > 5 => landed
    assert journal.entries()[-1]["kind"] == "CONFIRMED"
    journal.release()


def test_reconcile_not_landed_halts(tmp_path, monkeypatch):
    sub, journal = _submitter(tmp_path, FakeRpc(latest=5), monkeypatch)
    journal.append("SIGNED", nonce=5)
    with pytest.raises(NonceAuthorityViolation):
        sub.reconcile()  # chain still at 5 => did not land => operator must resolve
    journal.release()


def test_receipt_revert_raises(tmp_path, monkeypatch):
    fake = FakeRpc(pending=0, receipt={"status": "0x0"})
    sub, journal = _submitter(tmp_path, fake, monkeypatch)
    with pytest.raises(SubmitError):
        sub.send(_fresh_pass(), DATA, 0, 40_000_000, 6_000_000, now=lambda: 0.0, sleep=lambda _s: None)
    assert journal.entries()[-1] == {**journal.entries()[-1], "kind": "CONFIRMED", "status": 0}
    journal.release()


def test_send_method_allowlist(tmp_path, monkeypatch):
    """The real _rpc refuses any method outside the four-method send allowlist."""
    journal = Journal(tmp_path)
    journal.acquire()
    sub = Submitter(StubSigner(), journal, endpoints=["http://stub"])
    with pytest.raises(SubmitError):
        sub._rpc("eth_call", [{}])
    journal.release()


_CHILD = """
import sys, time
sys.path.insert(0, r"{lane}")
from gmxexec.core.journal import Journal
j = Journal(r"{state}"); j.acquire()
j.append("SIGNED", nonce=5, raw_sha256="deadbeef", to="0x", value=0)
print("SIGNED", flush=True)
time.sleep(30)
"""


def test_kill_injection_crash_recovery(tmp_path, monkeypatch):
    """A process killed after SIGNED but before broadcast: the record survived the crash,
    and recovery is exactly-once — halt if it did not land, confirm if it did."""
    state = tmp_path / "state"
    proc = subprocess.Popen([sys.executable, "-c", _CHILD.format(lane=str(LANE), state=str(state))],
                            stdout=subprocess.PIPE, text=True)
    assert proc.stdout.readline().strip() == "SIGNED"  # journal-then-act completed before the "crash"
    proc.kill()
    proc.wait(timeout=10)

    entries = Journal(state).entries()
    assert entries and entries[-1]["kind"] == "SIGNED" and entries[-1]["nonce"] == 5  # fsynced, survived

    (state / "journal.lock").unlink()  # lease takeover (the killed process left a stale lock)
    monkeypatch.setattr(feeds, "block_number", lambda: 0)
    journal = Journal(state)
    journal.acquire()
    sub = Submitter(StubSigner(), journal, endpoints=["http://stub"])
    monkeypatch.setattr(sub, "_rpc", FakeRpc(latest=5))  # nonce NOT consumed => did not land
    with pytest.raises(NonceAuthorityViolation):
        sub.reconcile()
    journal.release()
