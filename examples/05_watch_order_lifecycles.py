"""Watch order lifecycles from chain events — keyless, read-only.

    export GMX_ACCOUNT=0xAccountToInspect
    export GMX_FROM_BLOCK=486185600        # optional; defaults to the last ~2000 blocks
    python examples/05_watch_order_lifecycles.py

Every order for the account in the range is folded into its terminal state:
PENDING -> EXECUTED | CANCELLED(reason) | FROZEN(reason). Reasons are the keeper's own
revert selectors, classified by name where known. This is the same fold `Exchange.send()`
uses to wait for a verdict — here it runs over history instead.
"""

import os

from gmxexec import feeds, watch

account = os.environ.get("GMX_ACCOUNT")
if not account:
    raise SystemExit("set GMX_ACCOUNT to the account to inspect")

head = feeds.block_number()
frm = int(os.environ.get("GMX_FROM_BLOCK", head - 2000))

states = watch.account_orders(account, frm, head)
if not states:
    print(f"no orders for {account} in blocks {frm}..{head} — try a wider GMX_FROM_BLOCK")
for key, state in states.items():
    line = f"{key}  {state.status.value}"
    if state.reason:
        line += f"  ({state.reason})"
    if state.auto_updates:
        line += f"  auto-updates: {', '.join(state.auto_updates)}"
    print(line)
