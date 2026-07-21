# Fork acceptance rig

Runs the **full order lifecycle** and the **decrease scenarios** against an anvil
Arbitrum fork with zero real funds: grant the keeper role, deploy a mock oracle provider,
create real orders via the engine's own compiler, and keeper-execute them. Opt-in — it
needs Foundry's `anvil` and a fork endpoint, so it is **not** in the offline suite (marked
`@pytest.mark.fork`, excluded by the default `-m "not fork and not live"`).

Three files: `test_lifecycle.py` (create→execute→`PositionIncrease`),
`test_scenarios.py` (the decrease outcomes — see the last section), and
`test_pair_legs.py` (a short lifecycle and the single-token ETH market).

## Run it

```
# 1. install Foundry (once):  curl -L https://foundry.paradigm.xyz | bash  &&  foundryup
# 2. start a pinned, throttled fork (throttling avoids free-tier lazy-fetch flakiness):
anvil --fork-url <archive-endpoint> --fork-block-number 482500000 \
      --compute-units-per-second 90 --port 8545 --silent
# 3. run the opt-in test:
GMX_RPC_URL=<archive-endpoint> python -m pytest tests/fork -m fork -q
```

Keys are the public Foundry mnemonic accounts (0 = keeper, 1 = deployer, 2 = order
creator) — derived, never written as literals. Nothing signs a real transaction.

## What the passing test proves

`test_full_lifecycle_create_execute`, against forked state:

- **Role grant** — impersonate a `ROLE_ADMIN` holder, `RoleStore.grantRole(keeper, ORDER_KEEPER)`; `hasRole` confirms.
- **Provider surgery** — deploy `MockProvider.sol`, repoint `oracleProviderForTokenKey(oracle, token) → mock` for WETH and USDC, enable it (`IS_ORACLE_PROVIDER_ENABLED`).
- **Order creation** — the engine's own `compile.py` multicall, sent at `gasPrice = basefee` so the contract's execution-fee minimum (`gasLimit × tx.gasprice`) matches the quote; a genuine `OrderCreated`.
- **Keeper execution** — `OrderHandler.executeOrder(key, SetPricesParams)` as the keeper, price supplied as `abi.encode(min, max)` per token; asserts `OrderExecuted` and `PositionIncrease` each emit exactly once.

## The two hard-won fork facts

Both were pinned by decoding reverts frame by frame:

1. **ArbSys is not emulated.** GMX's `Chain.currentBlockNumber()` is `ArbSys.arbBlockNumber()`
   at precompile `0x64` — anvil forking Arbitrum does not implement it, so the call hit
   `INVALID` and burned all forwarded gas (which read as a spurious "28M gas" revert). A
   minimal mock is installed at `0x64` returning a constant just above the fork block, so
   the `maxOracleBlockNumber < currentBlockNumber` check passes. (Order *creation* was
   unaffected — it uses timestamps, not block numbers.)

2. **The deployed GmOracleProvider is legacy.** The research's oracle-surgery path signed a
   GM report for `GmOracleProvider` — but the *deployed* contract predates the current
   Oracle's `IOracleProvider` interface: it has `getOraclePrice` (which validated our signed
   report correctly, `ecrecover` and all) but **lacks `shouldAdjustTimestamp()` /
   `isChainlinkOnChainProvider()`**, which the current Oracle calls — so those calls hit a
   236-gas fallback revert. Production never triggers this because the token providers point
   at `ChainlinkDataStreamProvider`, not the legacy contract. Rather than sign against a
   contract the Oracle can't drive, the rig **deploys a `MockProvider`** implementing the
   current interface: it returns the supplied price and reports `isChainlinkOnChainProvider()
   = true`, which makes the Oracle skip the Chainlink ref-price deviation check. No oracle
   signing is needed. `MockProvider.sol` is committed; its creation bytecode (forge, solc
   0.8.35) is embedded in `forkrig.py`.

## The decrease scenarios (`test_scenarios.py`)

Each opens its own position (its own mnemonic account, so scenarios are independent), builds
a decrease with the engine's own compiler, keeper-executes it, reads the mutated position
back **off the fork** through the engine's pure decoders (`decode_position`,
`decode_liquidation` — the seam earning its keep), and asserts both the on-chain outcome and
that `engine.predict.predict_decrease` named that same outcome from the same inputs. The
model is not merely internally consistent — it **matches the chain**.

- **clean partial** (control) — a 25% size reduction, no withdrawal: shrinks and stays open.
- **withdrawal-zeroing** (the centrepiece) — a tiny size decrease plus a withdrawal sized,
  from the keeper's *own* live `isPositionLiquidatable` numbers, into the
  `[MIN_COLLATERAL, leverage floor)` window. The contract **zeroes the withdrawal** and the
  partial proceeds; the position stays open with its collateral intact. This is the reading
  the verification pass refuted, now confirmed against the chain itself.
- **exact-size full close** — a full-size decrease closes the position; it reads back empty.
- **withdraw-all-collateral** — asks to withdraw *everything* on a small size decrease. The
  contract zeroes the withdrawal (it does **not** full-close). This scenario **surfaced a
  second refutation**: a `MIN_COLLATERAL` breach behaves exactly like the leverage floor, so
  a full close is **size-driven only**. `engine/predict.py` was corrected to match, and the
  refutation is pinned offline (`test_predictor_min_collateral_breach_is_zeroed`).
- **oversize market decrease** — `sizeDelta > size` reverts and cancels, position untouched.
  Doubles as the pair-machine tie: a real leg that reaches a terminal state *without*
  executing is the machine's `LEG_FAILED`, and from `ENTERING_2` that drives `HEDGE_BROKEN`.

A throttled archive fork can be slow to surface a receipt, so `forkrig.send` polls patiently
(~90s) rather than reading a slow block as a failure.
