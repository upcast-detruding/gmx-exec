"""Fork scenarios: drive the decrease outcomes the predictor models on a
REAL forked GMX, and confirm the contract does what `gmxexec.predict.predict_decrease` says.

The pure tests (`tests/test_predict.py`) prove the model reasons correctly ABOUT GMX; these
prove the model MATCHES GMX. Each scenario opens its own position (its own account, so the
scenarios are independent), builds a decrease with the engine's own compiler, keeper-executes
it against the fork, reads the mutated position back through the pure decoders, and asserts
both the on-chain outcome AND that the predictor named that same outcome from the same inputs.

The centrepiece is `test_withdrawal_zeroed_on_leverage_floor`: it sizes its own withdrawal
into the [min_collateral, leverage_floor) window using the keeper's OWN live numbers, then
shows the contract zeroes the withdrawal and keeps the position open — never a full close.
That is the one reading the verification pass refuted, now confirmed against the chain itself.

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
    """One-time fork setup: keeper role, mock oracle provider, tokens repointed. Each test
    then opens its own position on its own account, so nothing bleeds between scenarios."""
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


def _price_mid(env, block):
    lo, hi = env["rig"].feeds.oracle_price(env["weth"], block)
    return (lo + hi) // 2


def _open(env, account_index, size_usd):
    """Open a fresh WETH-long of `size_usd` (dollars) on 0.1 WETH collateral; return
    (key, position, block, price_mid). The arbsys mock is refreshed so its constant block
    stays ahead of anvil's advancing head across the many txs a full run mines."""
    rig, client = env["rig"], env["client"]
    creator = rig.account(account_index)
    rig.install_arbsys_mock(client)
    order_key = rig.create_increase(client, creator, size_usd=size_usd, collateral_wei=10**17)
    block = int(client.rpc("eth_blockNumber", []), 16)
    receipt = rig.execute_order(client, env["keeper"], order_key, env["provider"], env["tokens"], _prices(env, block))
    assert int(receipt["status"], 16) == 1, "open did not execute"
    key = rig.positions.position_key(creator.address, rig.ETH_USDC_MARKET, env["weth"], True)
    pos = rig.read_position(client, key)
    assert not pos.is_empty, "position did not open"
    return creator, key, pos, int(client.rpc("eth_blockNumber", []), 16)


def _decrease(env, creator, key, size_delta_usd30, withdrawal_wei):
    """Create + keeper-execute a decrease; return (receipt, position_after, block)."""
    rig, client = env["rig"], env["client"]
    rig.install_arbsys_mock(client)
    order_key = rig.create_decrease(client, creator, size_delta_usd30, withdrawal_wei)
    block = int(client.rpc("eth_blockNumber", []), 16)
    receipt = rig.execute_order(client, env["keeper"], order_key, env["provider"], env["tokens"], _prices(env, block))
    return receipt, rig.read_position(client, key), block


# ----------------------------------------------------------------------------------------

def test_clean_partial_decrease(env):
    """Positive control: a 25% size reduction with no withdrawal is a clean PARTIAL — the
    position shrinks and stays open, and the predictor agrees."""
    rig, client = env["rig"], env["client"]
    creator, key, pos, _ = _open(env, 10, size_usd=2000)
    size_delta = pos.size_usd // 4

    floor = rig.read_floor(client, key, int(client.rpc("eth_blockNumber", []), 16))
    price = _price_mid(env, int(client.rpc("eth_blockNumber", []), 16))
    predicted = predict_decrease(
        size_usd=pos.size_usd, collateral_usd=pos.collateral_amount * price, size_delta_usd=size_delta,
        withdrawal_usd=0, is_market=True,
        min_position_size_usd=rig.get_uint_fork(client, "MIN_POSITION_SIZE_USD"),
        min_collateral_usd=floor.min_collateral_usd,
        min_collateral_factor=floor.min_collateral_for_leverage * 10**30 // pos.size_usd)
    assert predicted is O.PARTIAL

    receipt, after, _ = _decrease(env, creator, key, size_delta, withdrawal_wei=0)
    assert int(receipt["status"], 16) == 1
    assert len(rig.logs_for(client, "PositionDecrease", receipt)) == 1
    assert not after.is_empty and after.size_usd < pos.size_usd
    assert after.size_usd > pos.size_usd // 2                 # ~75% remained, not a close


def test_withdrawal_zeroed_on_leverage_floor(env):
    """The centrepiece. A tiny size decrease paired with a withdrawal that would
    drop remaining collateral below the leverage floor: the contract ZEROES the withdrawal
    and lets the partial proceed — it does NOT convert to a full close. Self-configured from
    the keeper's own live floor so it lands inside [min_collateral, floor)."""
    rig, client = env["rig"], env["client"]
    creator, key, pos, _ = _open(env, 11, size_usd=4000)
    block = int(client.rpc("eth_blockNumber", []), 16)
    price = _price_mid(env, block)
    floor = rig.read_floor(client, key, block)

    # the window must exist: a leverage floor strictly above the flat min-collateral floor.
    assert floor.min_collateral_for_leverage > floor.min_collateral_usd, "no leverage-floor window at this size"

    size_delta = pos.size_usd // 100                         # 1% — floor barely moves
    collateral_usd = pos.collateral_amount * price
    # aim the remaining collateral into the middle of [min_collateral, floor): below the
    # leverage floor (so it binds) but comfortably above the flat min (so it is NOT a close).
    target_remaining = floor.min_collateral_usd + (floor.min_collateral_for_leverage - floor.min_collateral_usd) // 2
    withdrawal_usd = collateral_usd - target_remaining
    withdrawal_wei = withdrawal_usd // price
    assert 0 < withdrawal_wei < pos.collateral_amount

    predicted = predict_decrease(
        size_usd=pos.size_usd, collateral_usd=collateral_usd, size_delta_usd=size_delta,
        withdrawal_usd=withdrawal_wei * price, is_market=True,
        min_position_size_usd=rig.get_uint_fork(client, "MIN_POSITION_SIZE_USD"),
        min_collateral_usd=floor.min_collateral_usd,
        min_collateral_factor=floor.min_collateral_for_leverage * 10**30 // pos.size_usd)
    assert predicted is O.WITHDRAWAL_ZEROED, f"model did not predict zeroing: {predicted}"

    receipt, after, _ = _decrease(env, creator, key, size_delta, withdrawal_wei)
    assert int(receipt["status"], 16) == 1
    assert len(rig.logs_for(client, "OrderExecuted", receipt)) == 1
    assert not after.is_empty, "position was closed — the refuted full-close reading"
    # decisive: had the withdrawal applied, collateral would sit at ~target (a few $); it is
    # instead ~untouched. Assert it is far above where the withdrawal would have left it.
    assert after.collateral_amount * price > target_remaining * 5


def test_full_close_on_exact_size(env):
    """A FULL_CLOSE is SIZE-driven: an exact-size decrease closes the position entirely. The
    contract executes it (not a revert) and the position reads back empty. Predictor agrees."""
    rig, client = env["rig"], env["client"]
    creator, key, pos, _ = _open(env, 12, size_usd=2000)
    price = _price_mid(env, int(client.rpc("eth_blockNumber", []), 16))

    predicted = predict_decrease(
        size_usd=pos.size_usd, collateral_usd=pos.collateral_amount * price, size_delta_usd=pos.size_usd,
        withdrawal_usd=0, is_market=True,
        min_position_size_usd=rig.get_uint_fork(client, "MIN_POSITION_SIZE_USD"),
        min_collateral_usd=1 * 10**30, min_collateral_factor=5 * 10**28)
    assert predicted is O.FULL_CLOSE

    receipt, after, _ = _decrease(env, creator, key, pos.size_usd, withdrawal_wei=0)
    assert int(receipt["status"], 16) == 1
    assert len(rig.logs_for(client, "OrderExecuted", receipt)) == 1
    assert after.is_empty, "exact-size decrease should have closed the position"


def test_withdraw_all_collateral_is_zeroed_not_closed(env):
    """The SECOND refutation, confirmed on-chain: withdrawing ALL collateral on a small size
    decrease does NOT convert to a full close. The contract zeroes the withdrawal, the size
    decrease proceeds, and the position stays open with its collateral intact. A MIN_COLLATERAL
    breach behaves exactly like the leverage floor — only SIZE drives a full close."""
    rig, client = env["rig"], env["client"]
    creator, key, pos, _ = _open(env, 13, size_usd=2000)
    block = int(client.rpc("eth_blockNumber", []), 16)
    price = _price_mid(env, block)
    floor = rig.read_floor(client, key, block)
    size_delta = pos.size_usd // 100
    withdrawal_wei = pos.collateral_amount                    # ask to withdraw everything

    predicted = predict_decrease(
        size_usd=pos.size_usd, collateral_usd=pos.collateral_amount * price, size_delta_usd=size_delta,
        withdrawal_usd=withdrawal_wei * price, is_market=True,
        min_position_size_usd=rig.get_uint_fork(client, "MIN_POSITION_SIZE_USD"),
        min_collateral_usd=floor.min_collateral_usd,
        min_collateral_factor=floor.min_collateral_for_leverage * 10**30 // pos.size_usd)
    assert predicted is O.WITHDRAWAL_ZEROED, f"model did not predict zeroing: {predicted}"

    receipt, after, _ = _decrease(env, creator, key, size_delta, withdrawal_wei)
    assert int(receipt["status"], 16) == 1
    assert len(rig.logs_for(client, "PositionDecrease", receipt)) == 1
    assert not after.is_empty, "withdraw-all was wrongly converted to a full close"
    assert after.size_usd < pos.size_usd                     # the size decrease did proceed
    assert after.collateral_amount > pos.collateral_amount // 2   # collateral kept: withdrawal zeroed


def test_oversize_market_decrease_reverts_and_cancels(env):
    """A MARKET decrease with sizeDelta > size. The predictor says OVERSIZE_REVERT: a market
    order reverts and cancels, leaving the position untouched (a limit order would cap
    instead). An order that reaches a terminal state WITHOUT executing is exactly what a
    caller's orchestration must treat as a failed leg."""

    rig, client = env["rig"], env["client"]
    creator, key, pos, _ = _open(env, 14, size_usd=2000)

    assert predict_decrease(
        size_usd=pos.size_usd, collateral_usd=pos.collateral_amount * _price_mid(env, int(client.rpc("eth_blockNumber", []), 16)),
        size_delta_usd=pos.size_usd * 2, withdrawal_usd=0, is_market=True,
        min_position_size_usd=rig.get_uint_fork(client, "MIN_POSITION_SIZE_USD"),
        min_collateral_usd=1 * 10**30, min_collateral_factor=5 * 10**28) is O.OVERSIZE_REVERT

    receipt, after, _ = _decrease(env, creator, key, pos.size_usd * 2, withdrawal_wei=0)
    executed = rig.logs_for(client, "OrderExecuted", receipt)
    # oversize market decrease must NOT apply: the position is left exactly as it was.
    assert not executed, "oversize market decrease unexpectedly executed"
    assert after.size_usd == pos.size_usd, "position size changed on a rejected decrease"

