# gmxexec

A safety-first Python execution library for **GMX V2** on Arbitrum: typed order
construction, contract-exact fee quoting, a pre-broadcast simulation gate, and
exactly-once transaction submission. Built for developers writing their own tooling
against GMX's synthetics contracts; it executes what you tell it to and nothing else.

**This is infrastructure, not a strategy.** It contains no trading signals, makes no
recommendations, and never chooses a market, a size, or a direction. What to trade —
and whether to trade at all — is entirely yours.

## What it does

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
  outcomes a decrease will produce (partial / full close / withdrawal-zeroed / liquidatable
  / oversize). Two subtle behaviours here were refuted-then-confirmed against a forked
  mainnet: a collateral-floor breach **zeroes the withdrawal** rather than closing the
  position, and a full close is **size-driven only**.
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
export GMX_RPC_URL=<your Arbitrum RPC>          # falls back to public endpoints
python -m pytest tests -q                        # offline suite, no network
```

Build and inspect an order without any key or any broadcast:

```python
from gmxexec import addresses, compile as comp, feeds, fees, simgate
from gmxexec.intents import IncreaseIntent, OrderType, DecreaseSwapType
from gmxexec.units import TokenAmount, Usd30, Wei, acceptable_price, FLOAT_PRECISION

block = feeds.block_number()
_min, mark = feeds.oracle_price(addresses.ADDRESSES["WNT"], block)  # (min, max); a long buys against max
quote = fees.quote(OrderType.MARKET_INCREASE, 0, DecreaseSwapType.NO_SWAP,
                   10 * feeds.base_fee_per_gas(), buffer_bps=13000, ceiling_wei=3 * 10**15)
intent = IncreaseIntent(
    account="0xYourAccount",
    market=addresses.ADDRESSES["ETH_USDC_MARKET"],
    collateral_token=addresses.ADDRESSES["WNT"],
    size_delta_usd=Usd30(50 * FLOAT_PRECISION),
    collateral_delta=TokenAmount(addresses.ADDRESSES["WNT"], 3 * 10**16),
    acceptable_price=acceptable_price(mark, is_long=True, is_increase=True, slippage_bps=30),
    execution_fee=Wei(1),           # injected from the quote at compile time
    is_long=True)
compiled = comp.compile_order(intent, quote)
print(compiled.dump())              # the exact calldata, fee, and msg.value — nothing sent
```

Simulate it through the real execution path (still nothing sent):

```python
tokens = [addresses.ADDRESSES["WNT"], addresses.ADDRESSES["USDC"]]
prices = [feeds.oracle_price(t, block) for t in tokens]
result = simgate.simulate(compiled, tokens, prices, feeds.block_timestamp(block), "0xYourAccount", block=block)
print(result.verdict, result.reason)   # PASS mints the GatePass the submitter requires
```

Broadcasting requires the signing core, a funded wallet, and your own explicit wiring of
`core.signer` / `core.journal` / `core.submit` — see the module docstrings. That step is
deliberately not a one-liner.

## Fork testing

```bash
anvil --fork-url <archive-endpoint> --fork-block-number 482500000 \
      --compute-units-per-second 90 --port 8545 --silent
GMX_RPC_URL=<archive-endpoint> python -m pytest tests/fork -m fork -q
```

Eight tests drive real order lifecycles — long and short, two market shapes, and the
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
