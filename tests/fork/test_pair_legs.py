"""Two execution paths proven on the fork (the rule: verified against chain or a fork,
never against hope):

  * a SHORT lifecycle on ETH/USDC — `is_long=False` through intents → compile → keeper
    execution → full close; and
  * the single-token [WETH-WETH] market (index == long == short == WETH), whose keeper
    pricing needs exactly ONE token.

Not in the offline suite. Start the fork per tests/fork/README.md, then:

    GMX_RPC_URL=<archive> python -m pytest tests/fork -m fork -q
"""

import urllib.error
import urllib.request

import pytest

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
    return dict(rig=forkrig, client=client, keeper=keeper, provider=provider, weth=weth, usdc=usdc)


def _lifecycle(env, account_index, market, is_long, tokens):
    """Open → assert the position exists with the right direction → full close → flat."""
    rig, client, keeper = env["rig"], env["client"], env["keeper"]

    def prices(block):
        return [rig.feeds.oracle_price(t, block) for t in tokens]

    creator = rig.account(account_index)
    rig.install_arbsys_mock(client)
    order_key = rig.create_increase(client, creator, size_usd=2000, collateral_wei=10**17,
                                    market=market, is_long=is_long)
    block = int(client.rpc("eth_blockNumber", []), 16)
    receipt = rig.execute_order(client, keeper, order_key, env["provider"], tokens, prices(block))
    assert int(receipt["status"], 16) == 1
    assert len(rig.logs_for(client, "PositionIncrease", receipt)) == 1

    key = rig.positions.position_key(creator.address, market, env["weth"], is_long)
    pos = rig.read_position(client, key)
    assert not pos.is_empty and pos.is_long is is_long and pos.market.lower() == market.lower()

    rig.install_arbsys_mock(client)
    close_key = rig.create_decrease(client, creator, pos.size_usd, 0, market=market, is_long=is_long)
    block = int(client.rpc("eth_blockNumber", []), 16)
    receipt = rig.execute_order(client, keeper, close_key, env["provider"], tokens, prices(block))
    assert int(receipt["status"], 16) == 1
    assert len(rig.logs_for(client, "PositionDecrease", receipt)) == 1
    assert rig.read_position(client, key).is_empty, "full close did not flatten"


def test_short_lifecycle_eth_usdc(env):
    """A SHORT with WETH collateral on ETH/USDC, opened and fully
    closed by the keeper. Proves the is_long=False path end-to-end — acceptable-price
    direction, funding side, decrease buy-back."""
    rig = env["rig"]
    _lifecycle(env, 17, rig.ETH_USDC_MARKET, is_long=False, tokens=[env["weth"], env["usdc"]])


def test_long_lifecycle_weth_weth_market(env):
    """A long on the single-token [WETH-WETH] market (index == long ==
    short == WETH, verified via Reader.getMarket). Keeper pricing carries exactly ONE
    token — the market-surface difference that makes this worth a fork proof."""
    rig = env["rig"]
    market = rig.A.ADDRESSES["ETH_WETH_MARKET"]
    _lifecycle(env, 18, market, is_long=True, tokens=[env["weth"]])
