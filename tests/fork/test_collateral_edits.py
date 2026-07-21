"""The zero-size collateral-edit orders, proven on the fork: a DEPOSIT (increase with
sizeDelta 0) tops up a live position's collateral, and a WITHDRAWAL (decrease with
sizeDelta 0) takes it out. The floor-breach case pins a behaviour distinct from the
size>0 path: a pure withdrawal that breaches the floor has nothing left to execute, so
the contract CANCELS the whole order (position untouched) — it does not zero-and-proceed.
`gmxexec.predict` models both, and this suite is where the model met the chain.

Not in the offline suite. Start the fork per tests/fork/README.md, then:

    GMX_RPC_URL=<archive> python -m pytest tests/fork -m fork -q
"""

import urllib.error
import urllib.request

import pytest

from gmxexec.predict import DecreaseOutcome as O
from gmxexec.predict import predict_decrease

pytestmark = pytest.mark.fork


def _anvil_up() -> bool:
    try:
        urllib.request.urlopen(urllib.request.Request(
            "http://127.0.0.1:8545",
            data=b'{"jsonrpc":"2.0","id":1,"method":"eth_chainId","params":[]}',
            headers={"Content-Type": "application/json"}), timeout=3)
        return True
    except (urllib.error.URLError, OSError):
        return False


@pytest.fixture(scope="module")
def env():
    if not _anvil_up():
        pytest.skip("no anvil fork on :8545 — see tests/fork/README.md")
    from tests.fork import forkrig
    client = forkrig.ForkClient()
    keeper, deployer = forkrig.account(0), forkrig.account(1)
    weth, usdc = forkrig.A.ADDRESSES["WNT"], forkrig.USDC
    forkrig.grant_order_keeper(client, keeper.address)
    provider = forkrig.deploy_mock_provider(client, deployer)
    forkrig.point_provider(client, provider, [weth, usdc])
    return dict(rig=forkrig, client=client, keeper=keeper, provider=provider,
                weth=weth, usdc=usdc, tokens=[weth, usdc])


def _prices(env, block):
    rig = env["rig"]
    return [rig.feeds.oracle_price(env["weth"], block), rig.feeds.oracle_price(env["usdc"], block)]


def _execute(env, order_key):
    rig, client = env["rig"], env["client"]
    block = int(client.rpc("eth_blockNumber", []), 16)
    receipt = rig.execute_order(client, env["keeper"], order_key, env["provider"],
                                env["tokens"], _prices(env, block))
    assert int(receipt["status"], 16) == 1
    return receipt


def test_deposit_and_withdraw_zero_size(env):
    rig, client = env["rig"], env["client"]
    creator = rig.account(21)
    rig.install_arbsys_mock(client)

    # open a $2000 long on 0.1 WETH
    _execute(env, rig.create_increase(client, creator, size_usd=2000, collateral_wei=10**17))
    key = rig.positions.position_key(creator.address, rig.ETH_USDC_MARKET, env["weth"], True)
    pos = rig.read_position(client, key)
    assert not pos.is_empty

    # DEPOSIT: a zero-size increase adds 0.02 WETH of collateral; size untouched
    rig.install_arbsys_mock(client)
    _execute(env, rig.create_increase(client, creator, size_usd=0, collateral_wei=2 * 10**16))
    topped = rig.read_position(client, key)
    assert topped.size_usd == pos.size_usd
    assert topped.collateral_amount > pos.collateral_amount + 19 * 10**15   # ~0.02 more

    # WITHDRAW: a zero-size decrease takes 0.01 WETH back out; size untouched, still open
    rig.install_arbsys_mock(client)
    _execute(env, rig.create_decrease(client, creator, 0, 10**16))
    after = rig.read_position(client, key)
    assert after.size_usd == pos.size_usd and not after.is_empty
    assert topped.collateral_amount - after.collateral_amount == pytest.approx(10**16, rel=0.01)


def test_floor_breaching_pure_withdrawal_cancels(env):
    """Withdraw almost everything on a zero-size decrease: the leverage floor binds, and —
    with no size cut left to execute — the contract CANCELS the whole order. Position
    untouched, collateral intact. (With size > 0 the same breach zeroes the withdrawal
    and proceeds; the two behaviours are distinct and both fork-verified.)"""
    rig, client = env["rig"], env["client"]
    creator = rig.account(22)
    rig.install_arbsys_mock(client)
    _execute(env, rig.create_increase(client, creator, size_usd=2000, collateral_wei=10**17))
    key = rig.positions.position_key(creator.address, rig.ETH_USDC_MARKET, env["weth"], True)
    pos = rig.read_position(client, key)
    block = int(client.rpc("eth_blockNumber", []), 16)
    price = sum(rig.feeds.oracle_price(env["weth"], block)) // 2
    floor = rig.read_floor(client, key, block)
    withdrawal_wei = pos.collateral_amount * 95 // 100          # almost everything

    predicted = predict_decrease(
        size_usd=pos.size_usd, collateral_usd=pos.collateral_amount * price,
        size_delta_usd=0, withdrawal_usd=withdrawal_wei * price, is_market=True,
        min_position_size_usd=rig.get_uint_fork(client, "MIN_POSITION_SIZE_USD"),
        min_collateral_usd=floor.min_collateral_usd,
        min_collateral_factor=floor.min_collateral_for_leverage * 10**30 // pos.size_usd)
    assert predicted is O.WITHDRAWAL_CANCELLED

    rig.install_arbsys_mock(client)
    receipt = _execute(env, rig.create_decrease(client, creator, 0, withdrawal_wei))
    assert len(rig.logs_for(client, "OrderCancelled", receipt)) == 1
    assert len(rig.logs_for(client, "OrderExecuted", receipt)) == 0
    assert len(rig.logs_for(client, "PositionDecrease", receipt)) == 0
    after = rig.read_position(client, key)
    # decisive: the position is byte-for-byte untouched — the order cancelled outright
    assert after.size_usd == pos.size_usd
    assert after.collateral_amount == pos.collateral_amount
