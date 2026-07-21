"""Compose the layers yourself — what `Exchange` does, spelled out. Keyless, nothing sent.

    export GMX_ACCOUNT=0xYourAccount
    python examples/06_compose_the_layers.py

For callers who want custom wiring (their own journal location, their own watcher loop,
batch flows): intent -> fee quote -> compiled multicall -> simulation verdict. Each layer
is public API and each artifact is inspectable before the next step consumes it.
"""

import os

from gmxexec import addresses, compile as comp, feeds, fees, simgate
from gmxexec.intents import DecreaseSwapType, IncreaseIntent, OrderType
from gmxexec.units import FLOAT_PRECISION, TokenAmount, Usd30, Wei, acceptable_price, eth_to_wei

account = os.environ.get("GMX_ACCOUNT")
if not account:
    raise SystemExit("set GMX_ACCOUNT to any funded account (read-only here)")

wnt = addresses.ADDRESSES["WNT"]
market = addresses.ADDRESSES["ETH_USDC_MARKET"]
tokens = [wnt, addresses.ADDRESSES["USDC"]]

# 1. the fee, contract-exact from live DataStore reads, buffered 1.3x, bounded above
quote = fees.quote(OrderType.MARKET_INCREASE, 0, DecreaseSwapType.NO_SWAP,
                   10 * feeds.base_fee_per_gas(), buffer_bps=13000,
                   ceiling_wei=eth_to_wei("0.003"))
print(f"execution fee: {quote.fee_wei / 10**18:.6f} ETH (adjusted gas {quote.adjusted_gas_limit:,})")

# 2. the intent — inert until every invariant passes; forbidden fields are pinned, not parameters
block = feeds.block_number()
_min_p, max_p = feeds.oracle_price(wnt, block)          # a long increase buys against max
intent = IncreaseIntent(
    account=account, market=market, collateral_token=wnt,
    size_delta_usd=Usd30(50 * FLOAT_PRECISION),
    collateral_delta=TokenAmount(wnt, eth_to_wei("0.03")),
    acceptable_price=acceptable_price(max_p, is_long=True, is_increase=True, slippage_bps=30),
    execution_fee=Wei(1),                                # the real fee is injected at compile
    is_long=True)

# 3. the compiled multicall — msg.value is re-derived from the built bytes and asserted
compiled = comp.compile_order(intent, quote)
print(f"msg.value:     {compiled.msg_value_wei / 10**18:.6f} ETH  "
      f"({len(compiled.to_calldata())} bytes of calldata)")

# 4. the simulation gate — GMX's own execution path, via eth_call; a PASS mints the
#    GatePass that core.submit.Submitter requires before it will broadcast anything
prices = [feeds.oracle_price(t, block) for t in tokens]
verdict = simgate.simulate(compiled, tokens, prices, feeds.block_timestamp(block), account, block=block)
print(f"simulation:    {verdict.verdict.value.upper()} ({verdict.reason})")
