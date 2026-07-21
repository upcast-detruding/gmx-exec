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
