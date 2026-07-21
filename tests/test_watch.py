"""the lifecycle watcher. The state machine and reason classifier are pure;
the live-executed sequence is replayed from a recorded fixture; the network folding is
tested against stubbed events."""

import json
from pathlib import Path

import pytest

from gmxexec import feeds, watch
from gmxexec.feeds import decode_event_log
from gmxexec.watch import (REASON_NAMES, RERAISE_SELECTORS, OrderState, Status, apply_event,
                          classify_reason)

FIX = json.loads((Path(__file__).parent / "vectors" / "order_lifecycle.json").read_text(
    encoding="utf-8"))["sequences"]
KEY = "0x" + "ab" * 32


def _b32(hexstr):
    return bytes.fromhex(hexstr[2:])


def test_replay_live_executed_sequence():
    """The design's gate: replay a real create→execute order and reach EXECUTED."""
    seq = next(s for s in FIX if s["label"] == "OrderExecuted")
    state = OrderState(key="0x00")
    for event in seq["events"]:
        items = decode_event_log(_b32(event["data"])).items
        state = apply_event(state, event["name"], items)
    assert state.status is Status.EXECUTED
    assert [e["name"] for e in seq["events"]][0] == "OrderCreated"  # created precedes executed


def test_created_stays_pending_then_executes():
    s = apply_event(OrderState(key=KEY), "OrderCreated", {"key": _b32(KEY)})
    assert s.status is Status.PENDING
    s = apply_event(s, "OrderExecuted", {"key": _b32(KEY)})
    assert s.status is Status.EXECUTED


def test_terminal_is_immutable():
    s = apply_event(OrderState(key=KEY, status=Status.EXECUTED), "OrderCancelled",
                    {"key": _b32(KEY), "reason": "late", "reasonBytes": b""})
    assert s.status is Status.EXECUTED  # a terminal is never overwritten


def test_auto_updates_are_recorded():
    s = apply_event(OrderState(key=KEY), "OrderSizeDeltaAutoUpdated", {"key": _b32(KEY)})
    s = apply_event(s, "OrderCollateralDeltaAmountAutoUpdated", {"key": _b32(KEY)})
    assert s.status is Status.PENDING
    assert s.auto_updates == ("OrderSizeDeltaAutoUpdated", "OrderCollateralDeltaAmountAutoUpdated")


def test_classify_reason_by_selector_string_and_unknown():
    sel = feeds.selector("OrderNotFulfillableAtAcceptablePrice(uint256,uint256)")
    assert classify_reason({"reasonBytes": sel + b"\x00" * 64}) == "OrderNotFulfillableAtAcceptablePrice"
    # empty reasonBytes falls back to the human reason string (e.g. a user cancel)
    assert classify_reason({"reasonBytes": b"", "reason": "USER_INITIATED_CANCEL"}) == "USER_INITIATED_CANCEL"
    # an unknown selector is surfaced as raw hex, never guessed
    assert classify_reason({"reasonBytes": bytes.fromhex("deadbeef") + b"\x00" * 4}) == "0xdeadbeef"


def test_cancelled_carries_the_classified_reason():
    sel = feeds.selector("InvalidPositionSizeValues(uint256,uint256)")
    s = apply_event(OrderState(key=KEY), "OrderCancelled", {"key": _b32(KEY), "reasonBytes": sel + b"\x00" * 64})
    assert s.status is Status.CANCELLED and s.reason == "InvalidPositionSizeValues"


def test_reraise_selectors_absent_from_event_classification():
    """The re-raise errors emit no event (the keeper tx reverts); they must never be
    treated as event reasons."""
    assert RERAISE_SELECTORS.isdisjoint(REASON_NAMES.keys())
    assert len(RERAISE_SELECTORS) == 6


def test_deadline_watchdog_stalls_a_pending_order(monkeypatch):
    monkeypatch.setattr(watch, "_events", lambda *a, **k: [("OrderCreated", {"key": _b32(KEY)})])
    s = watch.order_state(KEY, 0, 100, deadline_ts=1000, now_ts=2000)
    assert s.status is Status.STALLED


def test_watchdog_never_overrides_a_terminal(monkeypatch):
    monkeypatch.setattr(watch, "_events", lambda *a, **k: [
        ("OrderCreated", {"key": _b32(KEY)}), ("OrderExecuted", {"key": _b32(KEY)})])
    s = watch.order_state(KEY, 0, 100, deadline_ts=1, now_ts=99999)
    assert s.status is Status.EXECUTED  # executed before the deadline; watchdog stays out


def test_account_sweep_groups_by_key(monkeypatch):
    k1, k2 = _b32("0x" + "11" * 32), _b32("0x" + "22" * 32)
    monkeypatch.setattr(watch, "_events", lambda *a, **k: [
        ("OrderCreated", {"key": k1}), ("OrderExecuted", {"key": k1}),
        ("OrderCreated", {"key": k2})])
    states = watch.account_orders("0x" + "cd" * 20, 0, 100)
    assert states["0x" + "11" * 32].status is Status.EXECUTED
    assert states["0x" + "22" * 32].status is Status.PENDING
