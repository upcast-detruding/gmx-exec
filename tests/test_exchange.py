"""The high-level Exchange facade — offline, fakes only. Ergonomics change; the rails do
not: these tests pin that a keyless client can never send, that `send()` rebuilds fresh,
and that a failed fresh simulation refuses the broadcast."""

import hashlib

import pytest

from gmxexec import Exchange, ExchangeError, addresses, exchange as exmod, fees, simgate, units
from gmxexec.watch import OrderState, Status

WETH = addresses.ADDRESSES["WNT"]
USDC = addresses.ADDRESSES["USDC"]
MARKET = addresses.ADDRESSES["ETH_USDC_MARKET"]
ACCT = addresses.ADDRESSES["Reader"]  # any allowlisted address works as a fake account


class _Tp:
    """A fake feeds: canned answers, no sockets."""

    def __init__(self):
        self.calls = []

    def block_number(self):
        return 1000

    def base_fee_per_gas(self):
        return 10**7

    def block_timestamp(self, block):
        return 1_700_000_000

    def oracle_price(self, token, block):
        return (1900 * 10**12, 1910 * 10**12)

    def call(self, to, data, block="latest"):
        # Reader.getMarket: (marketToken, index=WETH, long=WETH, short=USDC)
        def word(addr):
            return "0" * 24 + addr[2:].lower()
        return "0x" + word(MARKET) + word(WETH) + word(WETH) + word(USDC)

    def get_logs(self, address, topics, frm, to):
        return [{"transactionHash": "0x" + "ab" * 32, "topics": [None, None, "0x" + "cd" * 32]}]

    def get_balance(self, account, block="latest"):
        return 10**18


def _fee(*_a, **_k):
    return fees.FeeQuote(2_000_000, 10**8, 2 * 10**14, 26 * 10**13, 3, 13000)


def _pass_sim(compiled, tokens, prices, ts, acct, block="latest", overrides=None):
    gp = simgate.GatePass(hashlib.sha256(compiled.to_calldata()).hexdigest(), 1000, "ph")
    return simgate.GateResult(simgate.Verdict.PASS, "EndOfOracleSimulation", "0x0", gp)


def _fail_sim(compiled, tokens, prices, ts, acct, block="latest", overrides=None):
    return simgate.GateResult(simgate.Verdict.FAIL, "InsufficientExecutionFee", "0x5dac504d")


def _keyless(monkeypatch, sim=_pass_sim):
    monkeypatch.setattr(exmod.fees, "quote", _fee)
    monkeypatch.setattr(exmod.simgate, "simulate", sim)
    return Exchange(account=ACCT, _tp=_Tp())


def test_constructor_requires_account_or_keyfile():
    with pytest.raises(ExchangeError):
        Exchange(_tp=_Tp())


def test_constructor_refuses_missing_keyfile():
    with pytest.raises(ExchangeError):
        Exchange(keyfile="C:/definitely/not/a/keyfile.json", _tp=_Tp())


def test_market_aliases_and_refusal(monkeypatch):
    gmx = _keyless(monkeypatch)
    assert gmx._resolve_market("ETH_USDC") == MARKET
    assert gmx._resolve_market(MARKET) == MARKET          # addresses pass through
    with pytest.raises(ExchangeError):
        gmx._resolve_market("DOGE_PERP")


def test_market_tokens_resolved_and_cached(monkeypatch):
    gmx = _keyless(monkeypatch)
    tokens = gmx.market_tokens("ETH_USDC")
    assert [t.lower() for t in tokens] == [WETH.lower(), USDC.lower()]  # deduped, index first
    assert gmx.market_tokens("ETH_USDC") is tokens                       # cached


def test_plan_open_builds_and_simulates(monkeypatch):
    gmx = _keyless(monkeypatch)
    plan = gmx.plan_open("ETH_USDC", size_usd=50, collateral_eth="0.03", long=True)
    assert plan.ok
    text = str(plan)
    assert "$50.00" in text and "PASS" in text and "0.030000 ETH" in text
    assert plan.compiled.msg_value_wei == 26 * 10**13 + 3 * 10**16       # fee + collateral


def test_plan_rejects_float_collateral(monkeypatch):
    gmx = _keyless(monkeypatch)
    with pytest.raises(TypeError):
        gmx.plan_open("ETH_USDC", size_usd=50, collateral_eth=0.03, long=True)


def test_keyless_client_can_never_send(monkeypatch):
    gmx = _keyless(monkeypatch)
    plan = gmx.plan_open("ETH_USDC", size_usd=50, collateral_eth="0.03", long=True)
    with pytest.raises(ExchangeError, match="keyless"):
        plan.send()


def test_send_rebuilds_fresh_and_reports(monkeypatch):
    gmx = _keyless(monkeypatch)
    builds = []
    real_build = gmx._build

    def counting_build(request):
        builds.append(request.kind)
        return real_build(request)
    monkeypatch.setattr(gmx, "_build", counting_build)

    sent = []

    class _Sub:
        def send(self, gate, data, value, max_fee, gas):
            sent.append((gate, value))
            return "0x" + "ab" * 32
    monkeypatch.setattr(gmx, "_arm", lambda: None)
    gmx._submitter = _Sub()
    monkeypatch.setattr(exmod.watch, "default_deadline_seconds", lambda margin=60: 1)
    monkeypatch.setattr(exmod.watch, "order_state",
                        lambda *a, **k: OrderState("0xkey", Status.EXECUTED))

    plan = gmx.plan_open("ETH_USDC", size_usd=50, collateral_eth="0.03", long=True)
    result = plan.send()
    assert builds == ["open", "open"]          # once to inspect, once FRESH at send time
    assert len(sent) == 1 and result.executed and result.status == "executed"


def test_send_refuses_failed_fresh_simulation(monkeypatch):
    gmx = _keyless(monkeypatch)
    plan = gmx.plan_open("ETH_USDC", size_usd=50, collateral_eth="0.03", long=True)
    monkeypatch.setattr(exmod.simgate, "simulate", _fail_sim)   # the world moved
    monkeypatch.setattr(gmx, "_arm", lambda: None)
    gmx._submitter = object()
    with pytest.raises(ExchangeError, match="simulation"):
        plan.send()


def test_eth_to_wei_is_exact_and_rejects_float():
    assert units.eth_to_wei("0.03") == 3 * 10**16
    assert units.eth_to_wei("1") == 10**18
    with pytest.raises(TypeError):
        units.eth_to_wei(0.03)
    with pytest.raises(ValueError):
        units.eth_to_wei("0")


# --- leverage sizing and collateral edits --------------------------------------------

def test_leverage_sizing_and_refusals(monkeypatch):
    gmx = _keyless(monkeypatch)
    plan = gmx.plan_open("ETH_USDC", collateral_eth="0.03", leverage="2", long=True)
    # size = leverage x collateral x min oracle price (conservative valuation)
    assert plan._request.size_usd30 == 2 * (3 * 10**16) * (1900 * 10**12)
    with pytest.raises(ExchangeError, match="exactly one"):
        gmx.plan_open("ETH_USDC", collateral_eth="0.03", size_usd=50, leverage=2, long=True)
    with pytest.raises(ExchangeError, match="exactly one"):
        gmx.plan_open("ETH_USDC", collateral_eth="0.03", long=True)
    with pytest.raises(ExchangeError, match="decimal string"):
        gmx.plan_open("ETH_USDC", collateral_eth="0.03", leverage=2.5, long=True)


class _Pos:
    def __init__(self, size_usd30, collateral_wei):
        self.is_empty = False
        self.size_usd = size_usd30
        self.collateral_amount = collateral_wei


def test_plan_deposit_builds_zero_size_increase(monkeypatch):
    gmx = _keyless(monkeypatch)
    monkeypatch.setattr(gmx, "position", lambda m, long: _Pos(50 * units.FLOAT_PRECISION, 3 * 10**16))
    plan = gmx.plan_deposit("ETH_USDC", collateral_eth="0.02", long=True)
    assert plan._request.kind == "deposit" and plan._request.size_usd30 == 0
    assert plan.compiled.msg_value_wei == 26 * 10**13 + 2 * 10**16   # fee + the top-up
    assert "$0.00" in str(plan)


def test_plan_deposit_refuses_without_position(monkeypatch):
    gmx = _keyless(monkeypatch)
    class _Empty:
        is_empty = True
    monkeypatch.setattr(gmx, "position", lambda m, long: _Empty())
    with pytest.raises(ExchangeError, match="no open"):
        gmx.plan_deposit("ETH_USDC", collateral_eth="0.02", long=True)


def test_plan_withdraw_guarded_by_the_predictor(monkeypatch):
    """The contract ZEROES a floor-breaching withdrawal (fork-confirmed); the facade
    refuses it up front instead of letting the order silently no-op on-chain."""
    gmx = _keyless(monkeypatch)
    # $1000 position on 0.1 WETH (~$190 at the fake min price); floor = 5% => $50
    monkeypatch.setattr(gmx, "position", lambda m, long: _Pos(1000 * units.FLOAT_PRECISION, 10**17))
    monkeypatch.setattr(gmx, "_decrease_minimums",
                        lambda m: (units.FLOAT_PRECISION, units.FLOAT_PRECISION,
                                   5 * units.FLOAT_PRECISION // 100))
    plan = gmx.plan_withdraw("ETH_USDC", collateral_eth="0.01", long=True)   # ~$19: clean
    assert plan._request.kind == "withdraw" and plan._request.collateral_wei == 10**16
    assert "withdrawal" in str(plan)
    with pytest.raises(ExchangeError, match="WITHDRAWAL_CANCELLED"):
        gmx.plan_withdraw("ETH_USDC", collateral_eth="0.08", long=True)      # breaches the floor
    with pytest.raises(ExchangeError, match="exceeds"):
        gmx.plan_withdraw("ETH_USDC", collateral_eth="0.2", long=True)       # > collateral
