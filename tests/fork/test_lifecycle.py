"""Opt-in fork acceptance test. Not in the offline suite — needs a running
anvil Arbitrum fork on :8545 and GMX_RPC_URL. Start the fork per tests/fork/README.md, then:

    GMX_RPC_URL=<archive> python -m pytest tests/fork -m fork -q

It runs the full order lifecycle against the fork: grant the keeper role, deploy the mock
oracle provider and repoint the tokens to it, create a real order via the engine's own
compiler, and keeper-execute it to OrderExecuted + PositionIncrease.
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
def fork():
    if not _anvil_up():
        pytest.skip("no anvil fork on :8545 — see tests/fork/README.md")
    from tests.fork import forkrig
    return forkrig


def test_full_lifecycle_create_execute(fork):
    """Create a real order via compile.py, then keeper-execute it to OrderExecuted +
    PositionIncrease — the whole engine driven end-to-end against forked state."""
    client = fork.ForkClient()
    keeper, deployer, creator = fork.account(0), fork.account(1), fork.account(2)
    weth, usdc = fork.A.ADDRESSES["WNT"], fork.USDC

    fork.grant_order_keeper(client, keeper.address)
    role_key = client.calldata("hasRole(address,bytes32)",
                               fork.abi_address(keeper.address), fork.data_store_constant("ORDER_KEEPER"))
    assert int(client.call(fork.A.ADDRESSES["RoleStore"], role_key), 16) == 1

    provider = fork.deploy_mock_provider(client, deployer)
    fork.point_provider(client, provider, [weth, usdc])
    fork.install_arbsys_mock(client)

    order_key = fork.create_increase(client, creator, size_usd=200, collateral_wei=10**17)
    assert order_key.startswith("0x") and len(order_key) == 66

    block = int(client.rpc("eth_blockNumber", []), 16)
    prices = [fork.feeds.oracle_price(weth, block), fork.feeds.oracle_price(usdc, block)]
    receipt = fork.execute_order(client, keeper, order_key, provider, [weth, usdc], prices)
    assert int(receipt["status"], 16) == 1

    for name in ("OrderExecuted", "PositionIncrease"):
        topic = "0x" + fork.feeds.event_name_hash(name).hex()
        logs = client.rpc("eth_getLogs", [{"address": fork.feeds.EVENT_EMITTER, "fromBlock": receipt["blockNumber"],
                                           "toBlock": receipt["blockNumber"], "topics": [None, topic]}])
        assert len(logs) == 1, f"expected exactly one {name}"
