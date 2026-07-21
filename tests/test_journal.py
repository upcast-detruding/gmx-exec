"""the write-ahead journal and its single-writer lock. Offline."""

import pytest

from gmxexec.core.journal import Journal
from gmxexec.errors import JournalError


def test_append_then_read_back(tmp_path):
    with Journal(tmp_path) as j:
        j.append("SIGNED", nonce=5, raw_sha256="abc")
        j.append("BROADCAST", nonce=5, tx_hash="0xdead")
    entries = Journal(tmp_path).entries()
    assert [e["kind"] for e in entries] == ["SIGNED", "BROADCAST"]
    assert entries[0]["nonce"] == 5 and entries[1]["tx_hash"] == "0xdead"


def test_second_instance_refuses_the_lock(tmp_path):
    first = Journal(tmp_path)
    first.acquire()
    try:
        with pytest.raises(JournalError):
            Journal(tmp_path).acquire()
    finally:
        first.release()
    # once released, a new instance may acquire
    second = Journal(tmp_path)
    second.acquire()
    second.release()


def test_append_without_lock_refuses(tmp_path):
    with pytest.raises(JournalError):
        Journal(tmp_path).append("SIGNED", nonce=1)


def test_entries_empty_when_no_journal(tmp_path):
    assert Journal(tmp_path).entries() == []
