# gmxexec

A safety-first Python execution library for **GMX V2** on Arbitrum: typed order
construction, contract-exact fee quoting, a pre-broadcast simulation gate, and
exactly-once transaction submission. Built for developers writing their own tooling
against GMX's synthetics contracts; it executes what you tell it to and nothing else.

**This is infrastructure, not a strategy.** It contains no trading signals, makes no
recommendations, and never chooses a market, a size, or a direction. What to trade —
and whether to trade at all — is entirely yours.

## What it does

- **A high-level client** (`gmxexec.Exchange`) — one constructor wires the signer,
  journal, submitter, and simulation gate; `plan_open(...)` (sized explicitly or by
  `leverage=`), `plan_deposit(...)` / `plan_withdraw(...)` for collateral edits,
  `.send()` and `close(...)` — decimal-string amounts, market aliases. Every rail below
  stays on — the facade adds convenience, never a bypass. Withdrawals are pre-checked
  against the predictor so a floor-breaching request is refused up front instead of
  silently cancelling on-chain.
- **Typed, inert order intents** (`gmxexec.intents`) — `MarketIncrease`/`MarketDecrease`
  dataclasses that validate every invariant before they can be encoded. Fields you should
  never set — `referralCode`, `uiFeeReceiver`, `callbackContract`, `cancellationReceiver` —
  are pinned to zero as module constants, not parameters. There is deliberately no referral
  parameter anywhere in the library (enforced by an AST-walking test).
- **The multicall compiler** (`gmxexec.compile`) — one intent → one `ExchangeRouter.multicall`
  in a verified shape; `msg.value == Σ sendWnt` is re-derived from the built bytes and
  asserted. A vault transfer can never be emitted without the order that spends it.
- **Contract-exact execution fees** (`gmxexec.fees`) — the `GasUtils` formula from live
  `DataStore` reads, buffered and bounded both ways.
- **The simulation gate** (`gmxexec.simgate`) — appends `simulateExecuteLatestOrder` to the
  compiled multicall and `eth_call`s it through the real execution path. Only a PASS mints a
  `GatePass`, and the submitter refuses to broadcast without a fresh one that matches the
  exact calldata.
- **Exactly-once submission** (`gmxexec.core`) — a write-ahead nonce journal (fsync before
  act), a single-writer lock, same-raw-bytes retries, and crash recovery that reconciles
  in-flight state against the chain and never auto-resends. The signing core is three
  modules inside a hard 450-line budget so it can be audited in one sitting.
- **The order lifecycle watcher** (`gmxexec.watch`) — `PENDING → EXECUTED | CANCELLED |
  FROZEN | STALLED`, decoded by event key name with keeper revert reasons classified.
- **Position reads & liquidation health** (`gmxexec.positions`, `gmxexec.health`) — including
  the keeper's own `isPositionLiquidatable` check, mirrored exactly so your margin number
  can never disagree with the keeper's.
- **The decrease outcome predictor** (`gmxexec.predict`) — models which of the contract's
  outcomes a decrease (or pure withdrawal) will produce: partial / full close /
  withdrawal-zeroed / withdrawal-cancelled / liquidatable / oversize. Three subtle
  behaviours here were confirmed against a forked mainnet: a collateral-floor breach on a
  size decrease **zeroes the withdrawal** rather than closing the position, a full close
  is **size-driven only**, and a floor-breaching **pure** withdrawal (zero size) is
  **cancelled outright** — three different fates for what looks like one mistake.
- **A fork acceptance rig** (`tests/fork/`) — drive the full create → keeper-execute
  lifecycle against an `anvil` fork of Arbitrum with zero real funds, including the two
  fork-specific obstacles you would otherwise rediscover the hard way (anvil does not
  emulate the ArbSys precompile; the deployed `GmOracleProvider` predates the current
  oracle interface — the rig ships a `MockProvider`).

## Safety design

The architecture is a small trusted core beneath a large inert surface:

- Intents are **inert** — printable, inspectable, unencodable until every invariant passes.
- Only `core/submit.py` can broadcast; every other module is read-only by construction
  (enforced by tests that scan for send-capable RPC methods).
- A broadcast requires a **GatePass** (minted only by a passing simulation) or an
  **AdminPass** (minted only by a closed three-entry allowlist of administrative calls).
  There is no bypass path.
- Keys exist only inside a V3 keyfile, decrypted at startup with an interactive passphrase;
  raw key bytes never touch a file, an environment variable, an argument, or a log.
- The offline test suite blocks socket access (a test that needs the network must be marked
  `live` or `fork`), so the default `pytest` run is deterministic and reproducible.

## Quickstart

```bash
pip install -e .            # Python 3.10–3.13
```

Plan an order against live GMX — no key, nothing sent:

```python
from gmxexec import Exchange

gmx = Exchange(rpc="https://arb1.arbitrum.io/rpc", account="0xYourAccount")
plan = gmx.plan_open("ETH_USDC", size_usd=50, collateral_eth="0.03", long=True)
print(plan)
```

```
  OPEN long  market 0x70d95587d40A2caf56bd97485aB3Eec10Bee6336
  size         $50.00
  collateral   0.030000 ETH (native)
  exec fee     0.001711 ETH (buffered 1.30x)
  msg.value    0.031711 ETH
  calldata     0xac9650d8… (1157 bytes) -> ExchangeRouter
  sim @ 486195918  PASS
```

That `PASS` is GMX's own execution path agreeing to your order via `eth_call` — the
simulation gate ran the real keeper logic against live state, and nothing was broadcast.

To actually trade, construct with a keyfile (a standard V3 keystore — `cast wallet import
mywallet --interactive` makes one; the passphrase is prompted, never stored):

```python
gmx = Exchange(rpc="https://...", keyfile="~/.foundry/keystores/mywallet")
result = gmx.plan_open("ETH_USDC", size_usd=50, collateral_eth="0.03", long=True).send()
print(result.status, result.tx_hash)     # "executed" — the keeper's verdict, watched to terminal
gmx.close("ETH_USDC", long=True)         # full-close the position, proceeds unwrapped to ETH
```

`send()` **rebuilds and re-simulates the order moments before broadcasting** (a printed
plan is a representative; prices age in blocks), then goes through the exactly-once
submitter: write-ahead nonce journal, single-writer lock, crash recovery that never
auto-resends. A keyless client cannot send at all. Any market address works — tokens are
resolved on-chain via `Reader.getMarket`; `"ETH_USDC"` and `"ETH_WETH"` are built-in
aliases. Reads come from the same client: `gmx.position(...)`, `gmx.liquidation(...)`
(the keeper's own margin check), `gmx.balance_wei()`. Collateral management is first-class:
`gmx.plan_deposit(...)` tops a position up (a zero-size increase), `gmx.plan_withdraw(...)`
takes collateral out — guarded by the outcome predictor — and `plan_open(..., leverage="2.5")`
sizes a position the way traders think about it.

### Examples

Seven runnable examples live in [`examples/`](examples/) — planning, reads, the
predictor, collateral edits and leverage sizing, lifecycle watching, low-level
composition, and one (clearly marked, confirmation-gated) live round trip. All but the live one are keyless and free.

### Composing the layers yourself

Everything `Exchange` does is public API — intents → `compile.compile_order` →
`fees.quote` → `simgate.simulate` → `core.submit.Submitter` — for callers who want
custom wiring (their own journal location, their own watcher loop, batch flows). The
module docstrings document each layer's contract; `exchange.py` itself is the reference
composition, ~250 lines and written to be read.

## Fork testing

```bash
anvil --fork-url <archive-endpoint> --fork-block-number 482500000 \
      --compute-units-per-second 90 --port 8545 --silent
GMX_RPC_URL=<archive-endpoint> python -m pytest tests/fork -m fork -q
```

Ten tests drive real order lifecycles — long and short, two market shapes, and the
decrease-outcome scenarios — against forked mainnet state. See `tests/fork/README.md` for
the two hard-won fork facts the rig handles.

## What this library will not do

- It will not recommend, signal, size, or time a trade.
- It will not carry a referral code, in any code path, ever.
- It will not broadcast anything that has not passed simulation moments before.
- It will not manage funds that are not yours to manage: it is a tool for operating your
  own account.

Trading perpetual futures involves substantial risk of loss. This software is provided
as-is, without warranty of any kind; nothing in this repository is investment advice or a
financial promotion.

## License

MIT — see [LICENSE](LICENSE).
