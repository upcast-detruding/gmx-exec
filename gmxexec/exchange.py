"""The high-level client. One constructor wires the whole stack — signer, write-ahead
journal, exactly-once submitter, simulation gate — and exposes the two-step flow the
lower layers enforce anyway:

    gmx = Exchange(rpc=..., account="0xYou")            # keyless: read & plan only
    plan = gmx.plan_open("ETH_USDC", size_usd=50, collateral_eth="0.03", long=True)
    print(plan)                                          # fee, msg.value, sim verdict — nothing sent

    gmx = Exchange(rpc=..., keyfile="~/keystores/hot")   # armed: prompts for the passphrase
    result = gmx.plan_open(...).send()                   # fresh simulate -> GatePass -> exactly-once
    gmx.close("ETH_USDC", long=True)                     # full-close the live position

Ergonomics change; the rails do not. `send()` REBUILDS and re-simulates the plan moments
before broadcasting (a pass ages in blocks, and an inspected plan is a representative,
not the artifact sent); the submitter still refuses anything without a fresh matching
GatePass; the journal still makes submission exactly-once; a keyless client cannot send
at all. Collateral is native ETH (wrapped by the router on the way in) — the wallet needs
no ERC-20 approval. This module composes the layers; it adds no strategy, no sizing, no
signals, and no bypass.
"""

from __future__ import annotations

import os
import time
from dataclasses import dataclass

from . import addresses, compile as comp, feeds, fees, health, positions, predict, simgate, units, watch
from .errors import EngineError
from .intents import DecreaseIntent, DecreaseSwapType, IncreaseIntent, OrderType
from .units import TokenAmount, Usd30, Wei

# Friendly aliases for the pinned markets; any 0x market address is accepted as-is and
# its tokens are resolved on-chain via Reader.getMarket.
MARKET_ALIASES = {
    "ETH_USDC": "ETH_USDC_MARKET",
    "ETH_WETH": "ETH_WETH_MARKET",
}

DEFAULT_SLIPPAGE_BPS = 30          # 0.3% acceptable-price slip, always the worse direction
DEFAULT_FEE_BUFFER_BPS = 13000     # 1.3x execution-fee buffer (the contract floor)
DEFAULT_FEE_CEILING_WEI = 3 * 10**18 // 1000  # refuse to escrow more than 0.003 ETH per order
CREATE_GAS_LIMIT = 6_000_000       # generous L2 gas for the create multicall itself


class ExchangeError(EngineError):
    pass


@dataclass(frozen=True)
class _Request:
    """The caller's ask, kept so `send()` can rebuild the order FRESH at broadcast time."""

    kind: str                  # "open" | "close"
    market: str
    is_long: bool
    size_usd30: int
    collateral_wei: int        # deposit (open) — a close withdraws nothing (floors zero it)
    slippage_bps: int


@dataclass(frozen=True)
class OrderResult:
    executed: bool
    status: str                # executed | cancelled | frozen | stalled
    reason: str
    tx_hash: str
    order_key: str


class Plan:
    """A built, simulated, still-inert order: inspect it, then `.send()` it (armed
    clients only). The printed form is the exact artifact — fee, msg.value, calldata."""

    def __init__(self, exchange: "Exchange", request: _Request, compiled, fee, gate, block: int):
        self._exchange = exchange
        self._request = request
        self.compiled = compiled
        self.fee = fee
        self.gate = gate
        self.block = block

    @property
    def ok(self) -> bool:
        return self.gate.ok

    def dump(self) -> dict:
        return {
            "request": self._request.__dict__,
            "fee": self.fee.dump(),
            "compiled": self.compiled.dump(),
            "gate": {"verdict": self.gate.verdict.value, "reason": self.gate.reason, "block": self.block},
        }

    def __str__(self) -> str:
        r = self._request
        cd = "0x" + self.compiled.to_calldata().hex()
        verdict = "PASS" if self.ok else f"FAIL({self.gate.reason} {self.gate.selector})"
        return "\n".join([
            f"  {r.kind.upper()} {'long' if r.is_long else 'short'}  market {r.market}",
            f"  size         ${r.size_usd30 / units.FLOAT_PRECISION:,.2f}",
            f"  {'withdrawal' if r.kind == 'withdraw' else 'collateral'}   "
            f"{r.collateral_wei / 10**18:.6f} ETH (native)",
            f"  exec fee     {self.fee.fee_wei / 10**18:.6f} ETH (buffered {self.fee.buffer_bps / 10000:.2f}x)",
            f"  msg.value    {self.compiled.msg_value_wei / 10**18:.6f} ETH",
            f"  calldata     {cd[:42]}… ({len(cd) // 2} bytes) -> ExchangeRouter",
            f"  sim @ {self.block}  {verdict}",
        ])

    def send(self, *, deadline_margin_s: int = 60) -> OrderResult:
        """Rebuild fresh, verify the gate, broadcast exactly-once, watch to the keeper's
        verdict. Refuses on a keyless client and on anything but a fresh PASS."""
        return self._exchange._send(self._request, deadline_margin_s=deadline_margin_s)


class Exchange:
    """The wired stack. Keyless (`account=`) reads and plans; armed (`keyfile=`) also
    sends. The keyfile is a standard V3 keystore; the passphrase is prompted on first
    use and never stored. State (journal + lock) lives in `state_dir`
    (default `~/.gmxexec`)."""

    def __init__(self, *, rpc: str | None = None, account: str | None = None,
                 keyfile: str | None = None, state_dir: str | None = None,
                 slippage_bps: int = DEFAULT_SLIPPAGE_BPS,
                 fee_buffer_bps: int = DEFAULT_FEE_BUFFER_BPS,
                 fee_ceiling_wei: int = DEFAULT_FEE_CEILING_WEI,
                 _tp=feeds) -> None:
        if rpc:
            os.environ["GMX_RPC_URL"] = rpc
        self._tp = _tp
        self._slippage_bps = slippage_bps
        self._fee_buffer_bps = fee_buffer_bps
        self._fee_ceiling_wei = fee_ceiling_wei
        self._state_dir = os.path.expanduser(state_dir or "~/.gmxexec")
        self._keyfile = os.path.expanduser(keyfile) if keyfile else None
        self._signer = None
        self._journal = None
        self._submitter = None
        self._market_tokens_cache: dict[str, tuple[str, ...]] = {}
        if keyfile is None and account is None:
            raise ExchangeError("pass account= (keyless: read & plan) or keyfile= (armed: can send)")
        self.account = account  # armed clients resolve this from the keyfile at first send
        if self._keyfile and not os.path.exists(self._keyfile):
            raise ExchangeError(f"keyfile not found: {self._keyfile}")

    # -- market resolution -------------------------------------------------------------

    def _resolve_market(self, market: str) -> str:
        if market in MARKET_ALIASES:
            return addresses.ADDRESSES[MARKET_ALIASES[market]]
        if isinstance(market, str) and market.startswith("0x") and len(market) == 42:
            return market
        raise ExchangeError(f"unknown market {market!r}: pass an alias {sorted(MARKET_ALIASES)} or a 0x address")

    def market_tokens(self, market: str) -> tuple[str, ...]:
        """The oracle tokens a market touches (index first, deduped), resolved once via
        Reader.getMarket and cached — this is what lets any market address work."""
        addr = self._resolve_market(market)
        cached = self._market_tokens_cache.get(addr.lower())
        if cached:
            return cached
        data = feeds.calldata("getMarket(address,address)",
                              feeds.abi_address(addresses.ADDRESSES["DataStore"]), feeds.abi_address(addr))
        raw = self._tp.call(addresses.ADDRESSES["Reader"], data)
        if raw is None or len(raw) < 2 + 64 * 4:
            raise ExchangeError(f"Reader.getMarket returned nothing for {addr} — is this a market?")
        words = [("0x" + raw[2:][i * 64 + 24:(i + 1) * 64]) for i in range(4)]  # token addresses
        index_token, long_token, short_token = words[1], words[2], words[3]
        tokens = tuple(dict.fromkeys([index_token, long_token, short_token]))   # dedupe, order kept
        self._market_tokens_cache[addr.lower()] = tokens
        return tokens

    # -- planning (keyless-safe; nothing here can send) --------------------------------

    def plan_open(self, market: str, *, collateral_eth: str, size_usd: int | None = None,
                  leverage: int | str | None = None, long: bool,
                  slippage_bps: int | None = None) -> Plan:
        """Build + simulate an opening increase. Size the position either explicitly
        (`size_usd=50`) or by `leverage=` ("2", "2.5", 5 — int or decimal string, never a
        float): size = collateral value (at the conservative min oracle price) × leverage.
        GMX has no leverage parameter on-chain; it is exactly this ratio. `collateral_eth`
        is a decimal string ("0.03") — money never comes from float."""
        if (size_usd is None) == (leverage is None):
            raise ExchangeError("pass exactly one of size_usd= or leverage=")
        addr = self._resolve_market(market)
        collateral_wei = units.eth_to_wei(collateral_eth)
        if leverage is not None:
            if isinstance(leverage, float):
                raise ExchangeError('leverage must be an int or a decimal string like "2.5"')
            from decimal import Decimal
            lev = Decimal(str(leverage))
            if lev <= 0:
                raise ExchangeError("leverage must be positive")
            wnt_min, _ = self._tp.oracle_price(addresses.ADDRESSES["WNT"], self._tp.block_number())
            size_usd30 = int(lev * collateral_wei * wnt_min)      # collateral valued at min: conservative
        else:
            if size_usd <= 0:
                raise ExchangeError("size_usd must be positive")
            size_usd30 = size_usd * units.FLOAT_PRECISION
        request = _Request("open", addr, long, size_usd30, collateral_wei,
                           slippage_bps if slippage_bps is not None else self._slippage_bps)
        return self._build(request)

    def plan_deposit(self, market: str, *, collateral_eth: str, long: bool) -> Plan:
        """Top up an existing position's collateral: a zero-size increase. Lowers
        leverage and moves the liquidation floor away; refuses when there is no position."""
        addr = self._resolve_market(market)
        if self.position(addr, long=long).is_empty:
            raise ExchangeError(f"no open {'long' if long else 'short'} on {addr} to top up")
        request = _Request("deposit", addr, long, 0, units.eth_to_wei(collateral_eth),
                           self._slippage_bps)
        return self._build(request)

    def plan_withdraw(self, market: str, *, collateral_eth: str, long: bool) -> Plan:
        """Withdraw collateral from an existing position: a zero-size decrease. GUARDED:
        the contract silently ZEROES a withdrawal that would drop remaining collateral
        below max(MIN_COLLATERAL_USD, the leverage floor) — confirmed against a forked
        mainnet — so this refuses up front when the predictor says the withdrawal would
        not survive, instead of letting it no-op on-chain."""
        addr = self._resolve_market(market)
        position = self.position(addr, long=long)
        if position.is_empty:
            raise ExchangeError(f"no open {'long' if long else 'short'} on {addr} to withdraw from")
        withdrawal_wei = units.eth_to_wei(collateral_eth)
        if withdrawal_wei > position.collateral_amount:
            raise ExchangeError("withdrawal exceeds the position's collateral")
        wnt_min, _ = self._tp.oracle_price(addresses.ADDRESSES["WNT"], self._tp.block_number())
        min_pos, min_coll, factor = self._decrease_minimums(addr)
        outcome = predict.predict_decrease(
            size_usd=position.size_usd, collateral_usd=position.collateral_amount * wnt_min,
            size_delta_usd=0, withdrawal_usd=withdrawal_wei * wnt_min, is_market=True,
            min_position_size_usd=min_pos, min_collateral_usd=min_coll, min_collateral_factor=factor)
        if outcome is not predict.DecreaseOutcome.PARTIAL:
            raise ExchangeError(
                f"the contract would make this withdrawal {outcome.name} (not a clean withdrawal) "
                "— withdraw less, or close the position")
        request = _Request("withdraw", addr, long, 0, withdrawal_wei, self._slippage_bps)
        return self._build(request)

    def _decrease_minimums(self, market: str) -> tuple[int, int, int]:
        """The live DataStore minimums the decrease predictor needs: global MIN_POSITION_
        SIZE_USD / MIN_COLLATERAL_USD and the market's MIN_COLLATERAL_FACTOR."""
        min_pos = self._tp.get_uint(feeds.data_store_constant("MIN_POSITION_SIZE_USD"))
        min_coll = self._tp.get_uint(feeds.data_store_constant("MIN_COLLATERAL_USD"))
        factor_key = feeds.keccak(feeds.data_store_constant("MIN_COLLATERAL_FACTOR")
                                  + feeds.abi_address(market))
        return min_pos, min_coll, self._tp.get_uint(factor_key)

    def plan_close(self, market: str, *, long: bool, slippage_bps: int | None = None) -> Plan:
        """Build + simulate a FULL close of the live position (withdrawal 0: the
        contract's collateral floors would zero a withdrawal anyway; a full close
        returns everything)."""
        addr = self._resolve_market(market)
        position = self.position(addr, long=long)
        if position.is_empty:
            raise ExchangeError(f"no open {'long' if long else 'short'} on {addr}")
        request = _Request("close", addr, long, position.size_usd, 0,
                           slippage_bps if slippage_bps is not None else self._slippage_bps)
        return self._build(request)

    def _build(self, request: _Request) -> Plan:
        account = self._account_for_build()
        tokens = list(self.market_tokens(request.market))
        block = self._tp.block_number()
        prices = [self._tp.oracle_price(t, block) for t in tokens]
        is_increase = request.kind in ("open", "deposit")
        # the acceptable-price base is the oracle side WORSE for us; acceptable_price
        # then slips it further worse. increase long / decrease short buy -> max side.
        mark = prices[0][1] if (request.is_long == is_increase) else prices[0][0]
        order_type = OrderType.MARKET_INCREASE if is_increase else OrderType.MARKET_DECREASE
        fee = fees.quote(order_type, 0, DecreaseSwapType.NO_SWAP,
                         10 * self._tp.base_fee_per_gas(), buffer_bps=self._fee_buffer_bps,
                         ceiling_wei=self._fee_ceiling_wei, tp=self._tp)
        acceptable = units.acceptable_price(mark, is_long=request.is_long,
                                            is_increase=is_increase, slippage_bps=request.slippage_bps)
        wnt = addresses.ADDRESSES["WNT"]
        if is_increase:
            intent = IncreaseIntent(
                account=account, market=request.market, collateral_token=wnt,
                size_delta_usd=Usd30(request.size_usd30),
                collateral_delta=TokenAmount(wnt, request.collateral_wei),
                acceptable_price=acceptable, execution_fee=Wei(1), is_long=request.is_long)
        else:
            intent = DecreaseIntent(
                account=account, market=request.market, collateral_token=wnt,
                size_delta_usd=Usd30(request.size_usd30),
                collateral_delta=TokenAmount(wnt, request.collateral_wei),
                acceptable_price=acceptable, execution_fee=Wei(1), is_long=request.is_long,
                should_unwrap_native=True)
        compiled = comp.compile_order(intent, fee)
        gate = simgate.simulate(compiled, tokens, prices, self._tp.block_timestamp(block),
                                account, block=block)
        return Plan(self, request, compiled, fee, gate, block)

    # -- reads -------------------------------------------------------------------------

    def position(self, market: str, *, long: bool):
        """The live position for (account, market, native-WETH collateral, direction)."""
        addr = self._resolve_market(market)
        key = positions.position_key(self._account_for_build(), addr, addresses.ADDRESSES["WNT"], long)
        return positions.get_position(key)

    def liquidation(self, market: str, *, long: bool) -> health.Liquidation:
        """The keeper's own isPositionLiquidatable verdict for the live position, with
        `distance_usd` — the margin number that actually binds."""
        addr = self._resolve_market(market)
        tokens = self.market_tokens(addr)
        m = health.Market(address=addr, index_token=tokens[0],
                          long_token=tokens[1] if len(tokens) > 1 else tokens[0],
                          short_token=tokens[-1])
        key = positions.position_key(self._account_for_build(), addr, addresses.ADDRESSES["WNT"], long)
        return health.is_liquidatable(key, m, health.market_prices(m, self._tp.block_number()))

    def balance_wei(self) -> int:
        return self._tp.get_balance(self._account_for_build())

    # -- the armed path ----------------------------------------------------------------

    def close(self, market: str, *, long: bool) -> OrderResult:
        """Convenience: plan_close + send in one call (still fresh-built at send time)."""
        return self.plan_close(market, long=long).send()

    def _account_for_build(self) -> str:
        if self.account:
            return self.account
        self._arm()
        return self.account

    def _arm(self) -> None:
        """Load the key, verify identity, acquire the single-writer journal, reconcile
        any in-flight tx. Idempotent; called on first need, only for keyfile clients."""
        if self._submitter is not None:
            return
        if self._keyfile is None:
            raise ExchangeError("this Exchange is keyless (account=): it can read and plan, never send")
        from .core.journal import Journal
        from .core.signer import KEYFILE_ENV, load as load_signer
        from .core.submit import Submitter

        os.environ[KEYFILE_ENV] = self._keyfile
        self._signer = load_signer()               # prompts for the passphrase
        if self.account and self.account.lower() != self._signer.address.lower():
            raise ExchangeError(f"keyfile address {self._signer.address} != account {self.account}")
        self.account = self._signer.address
        self._journal = Journal(self._state_dir)
        self._journal.acquire()
        self._submitter = Submitter(self._signer, self._journal)
        self._submitter.reconcile()

    def _send(self, request: _Request, *, deadline_margin_s: int) -> OrderResult:
        self._arm()
        plan = self._build(request)                # FRESH: the pass ages in blocks
        if not plan.ok:
            raise ExchangeError(f"refusing to send: simulation {plan.gate.reason}")
        data = plan.compiled.to_calldata()
        from_block = self._tp.block_number()
        tx_hash = self._submitter.send(plan.gate.gate_pass, data, plan.compiled.msg_value_wei,
                                       2 * self._tp.base_fee_per_gas(), CREATE_GAS_LIMIT)
        order_key = self._find_order_key(tx_hash, from_block)
        state = self._watch(order_key, from_block, deadline_margin_s)
        return OrderResult(state.status is watch.Status.EXECUTED, state.status.value,
                           state.reason, tx_hash, order_key)

    def _find_order_key(self, tx_hash: str, from_block: int) -> str:
        topic = "0x" + feeds.event_name_hash("OrderCreated").hex()
        logs = self._tp.get_logs(feeds.EVENT_EMITTER, [None, topic], from_block, self._tp.block_number())
        for log in logs:
            if log.get("transactionHash", "").lower() == tx_hash.lower():
                return log["topics"][2]
        if logs:
            return logs[-1]["topics"][2]
        raise ExchangeError("could not locate the created order for the broadcast tx")

    def _watch(self, order_key: str, from_block: int, margin_s: int,
               *, poll_s: float = 3.0, sleep=time.sleep, now=time.time) -> watch.OrderState:
        deadline_ts = int(now()) + watch.default_deadline_seconds(margin_s)
        while True:
            state = watch.order_state(order_key, from_block, self._tp.block_number(),
                                      deadline_ts=deadline_ts, now_ts=int(now()))
            if state.is_terminal or state.status is watch.Status.STALLED:
                return state
            sleep(poll_s)

    # -- lifecycle ---------------------------------------------------------------------

    def close_client(self) -> None:
        """Release the journal lock (armed clients). Safe to call on keyless clients."""
        if self._journal is not None:
            self._journal.release()
            self._journal = self._submitter = None

    def __enter__(self) -> "Exchange":
        return self

    def __exit__(self, *exc) -> None:
        self.close_client()
