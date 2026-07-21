"""gmxexec — a safety-first Python execution library for GMX V2 on Arbitrum.

Two ways in:

  * `gmxexec.Exchange` — the high-level client: one constructor wires the signer,
    journal, submitter, and simulation gate; `plan_open(...)` / `plan_close(...)`
    build and simulate an order (nothing sent), and `.send()` broadcasts it through
    the exactly-once core. Every rail stays on underneath — there is no bypass.
  * the modules — intents, compile, fees, simgate, core, watch, positions, health —
    for callers who want to compose the layers themselves.

Inert by construction: no key material and no send-capable RPC method live above
`gmxexec.core`.
"""

from .exchange import Exchange, ExchangeError, OrderResult, Plan  # noqa: F401
