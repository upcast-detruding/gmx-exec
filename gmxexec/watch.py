"""The order lifecycle watcher. Read-only: an event state machine per order,
on the chain layer's decoder via feeds. Payloads are decoded by KEY NAME, never index.

    PENDING → EXECUTED | CANCELLED(reason) | FROZEN(reason)   (exactly one terminal)
              + the watchdog-derived STALLED

Order events are EventLog2 with topics[2] = the ORDER KEY and topics[3] = the account
(the key also repeats in the payload). So a specific order filters by key directly, and
the account-wide background sweep filters by topics[3]. Reasons
come from `reasonBytes` (the keeper's revert selector) when present, else the `reason`
string. Reason classification is by the verified `_handleOrderError` buckets [C4], by
selector: the cancel set (three errors cancel even non-market orders) and common market
execution errors. The RE-RAISE set never emits an event — the keeper's own tx reverts —
so those selectors are deliberately absent from the classification table; their only
observable is absence, which the deadline watchdog turns into STALLED.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from enum import Enum

from . import feeds
from .feeds import decode_event_log

# Errors that DO surface in an OrderCancelled/OrderFrozen reasonBytes (verbatim signatures).
_CLASSIFIABLE = (
    "InvalidPositionMarket(address)",
    "InvalidCollateralTokenForMarket(address,address)",
    "InvalidPositionSizeValues(uint256,uint256)",
    "OrderNotFulfillableAtAcceptablePrice(uint256,uint256)",
    "InsufficientExecutionFee(uint256,uint256)",
)
# Errors the handler RE-RAISES: the keeper tx reverts and emits nothing. Kept apart so the
# classification table never pretends these are event reasons (`test_reason_buckets`).
_RERAISE = (
    "EmptyOrder()",
    "InvalidKeeperForFrozenOrder(address)",
    "UnsupportedOrderType(uint256)",
    "InvalidOrderPrices(uint256,uint256,uint256,uint256)",
    "OrderValidFromTimeNotReached(uint256,uint256)",
    "EmptyPosition()",
)
REASON_NAMES = {feeds.selector(sig): sig.split("(")[0] for sig in _CLASSIFIABLE}
RERAISE_SELECTORS = {feeds.selector(sig) for sig in _RERAISE}

_ORDER_EVENTS = ("OrderCreated", "OrderExecuted", "OrderCancelled", "OrderFrozen",
                 "OrderUpdated", "OrderSizeDeltaAutoUpdated", "OrderCollateralDeltaAmountAutoUpdated")
_AUTO_UPDATES = ("OrderSizeDeltaAutoUpdated", "OrderCollateralDeltaAmountAutoUpdated")


class Status(Enum):
    PENDING = "pending"
    EXECUTED = "executed"
    CANCELLED = "cancelled"
    FROZEN = "frozen"
    STALLED = "stalled"


TERMINAL = frozenset({Status.EXECUTED, Status.CANCELLED, Status.FROZEN})


@dataclass(frozen=True)
class OrderState:
    key: str
    status: Status = Status.PENDING
    reason: str = ""
    auto_updates: tuple[str, ...] = field(default_factory=tuple)

    @property
    def is_terminal(self) -> bool:
        return self.status in TERMINAL


def classify_reason(items: dict) -> str:
    """The failure reason: the reasonBytes selector named where known, else raw hex; or
    the human `reason` string when there is no revert selector (e.g. a user cancel)."""
    reason_bytes = items.get("reasonBytes") or b""
    if isinstance(reason_bytes, (bytes, bytearray)) and len(reason_bytes) >= 4:
        selector = bytes(reason_bytes[:4])
        return REASON_NAMES.get(selector, "0x" + selector.hex())
    return items.get("reason") or "unknown"


def apply_event(state: OrderState, name: str, items: dict) -> OrderState:
    """Fold one decoded order event. A terminal state is immutable — exactly one terminal
    per order — so late or duplicate events after it are ignored."""
    if state.is_terminal:
        return state
    if name == "OrderExecuted":
        return replace(state, status=Status.EXECUTED)
    if name == "OrderCancelled":
        return replace(state, status=Status.CANCELLED, reason=classify_reason(items))
    if name == "OrderFrozen":
        return replace(state, status=Status.FROZEN, reason=classify_reason(items))
    if name in _AUTO_UPDATES:
        return replace(state, auto_updates=state.auto_updates + (name,))
    return state  # OrderCreated / OrderUpdated keep PENDING


# --- network ---------------------------------------------------------------------------

def default_deadline_seconds(margin: int = 60) -> int:
    """REQUEST_EXPIRATION_TIME + margin — plan for the 300 s tail, not the median."""
    return feeds.get_uint(feeds.data_store_constant("REQUEST_EXPIRATION_TIME")) + margin


def _events(from_block: int, to_block: int, *, order_key: str | None = None,
            account: str | None = None):
    """Order events in the range, oldest first, as (name, items). Filters by order key
    (topics[2]) or by account (topics[3]) — whichever is given."""
    out = []
    for name in _ORDER_EVENTS:
        topics: list = [None, "0x" + feeds.event_name_hash(name).hex()]
        if order_key is not None:
            topics.append(order_key.lower())
        elif account is not None:
            topics.extend([None, "0x" + feeds.abi_address(account).hex()])
        for log in feeds.get_logs(feeds.EVENT_EMITTER, topics, from_block, to_block):
            out.append((int(log["blockNumber"], 16), int(log["logIndex"], 16), name,
                        decode_event_log(bytes.fromhex(log["data"][2:])).items))
    out.sort(key=lambda e: (e[0], e[1]))
    return [(name, items) for _b, _i, name, items in out]


def order_state(order_key: str, from_block: int, to_block: int,
                *, deadline_ts: int | None = None, now_ts: int | None = None) -> OrderState:
    """Fold one order's events into its state. If it has not reached a terminal by
    `deadline_ts` (with `now_ts` past it), it is STALLED — escalate, never resolve here."""
    state = OrderState(key=order_key.lower())
    for name, items in _events(from_block, to_block, order_key=order_key):
        state = apply_event(state, name, items)
    if not state.is_terminal and deadline_ts is not None and now_ts is not None and now_ts > deadline_ts:
        state = replace(state, status=Status.STALLED)
    return state


def account_orders(account: str, from_block: int, to_block: int) -> dict[str, OrderState]:
    """Every order for the account in the range → its state. The background sweep that
    catches liquidation/ADL-driven closes done to us (§7)."""
    states: dict[str, OrderState] = {}
    for name, items in _events(from_block, to_block, account=account):
        key = "0x" + items["key"].hex()
        states[key] = apply_event(states.get(key, OrderState(key=key)), name, items)
    return states
