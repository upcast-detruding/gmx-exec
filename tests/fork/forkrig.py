"""The fork acceptance rig. Runs a FULL order lifecycle against an anvil
Arbitrum fork with zero real funds -- create -> keeper-execute -> OrderExecuted. NOT part
of the offline suite: needs Foundry's anvil and a fork endpoint (opt-in, @pytest.mark.fork).

    anvil --fork-url <archive> --fork-block-number 482500000 --compute-units-per-second 90 --port 8545 --silent
    GMX_RPC_URL=<archive> python -m pytest tests/fork -m fork -q

Two fork-specific facts the rig handles, both learned by decoding reverts (see README):

  * ArbSys precompile -- GMX's Chain.currentBlockNumber() is ArbSys.arbBlockNumber() at
    0x64, which anvil does not emulate (it hits INVALID). A constant mock is installed so
    that GMX's maxOracleBlockNumber < currentBlockNumber check passes.
  * Legacy GmOracleProvider -- the deployed GmOracleProvider predates the current Oracle's
    IOracleProvider interface (no shouldAdjustTimestamp / isChainlinkOnChainProvider), so
    signing GM reports against it cannot work. Instead we DEPLOY a MockProvider
    (MockProvider.sol, compiled with forge) that returns our price directly and reports
    isChainlinkOnChainProvider()=true to skip the Chainlink ref-price check. No oracle
    signing is needed -- the keeper supplies the price as abi.encode(min, max) per token.

Keys are the public Foundry mnemonic accounts (0=keeper, 1=deployer, 2=order creator),
derived not hardcoded. Nothing signs a real transaction or leaves the fork.
"""

from __future__ import annotations

import json
import time
import urllib.request

from eth_abi import encode as abi_encode
from eth_account import Account

from gmxexec import addresses as A
from gmxexec import compile as comp
from gmxexec import feeds, fees, health, positions
from gmxexec.feeds import abi_address, data_store_constant, keccak, selector
from gmxexec.intents import DecreaseIntent, DecreaseSwapType, IncreaseIntent, OrderType
from gmxexec.units import TokenAmount, Usd30, Wei

FOUNDRY_MNEMONIC = "test test test test test test test test test test test junk"
USDC = "0xaf88d065e77c8cC2239327C5EDb3A432268e5831"
ETH_USDC_MARKET = "0x70d95587d40A2caf56bd97485aB3Eec10Bee6336"
ARBSYS = "0x0000000000000000000000000000000000000064"

# MockProvider.sol creation bytecode (forge, solc 0.8.35). A continuous hex blob: opsec-safe.
MOCK_PROVIDER_CREATION = "0x6080604052348015600e575f5ffd5b5061053b8061001c5f395ff3fe608060405234801561000f575f5ffd5b506004361061004a575f3560e01c8063377bbdaf1461004e5780638263c28e1461007e578063bb2191e31461009c578063eed790c7146100ba575b5f5ffd5b6100686004803603810190610063919061036a565b6100d8565b6040516100759190610451565b60405180910390f35b610086610157565b6040516100939190610484565b60405180910390f35b6100a461015e565b6040516100b19190610484565b60405180910390f35b6100c2610165565b6040516100cf9190610484565b60405180910390f35b6100e061016d565b5f5f838060200190518101906100f691906104c7565b915091506040518060a001604052808673ffffffffffffffffffffffffffffffffffffffff1681526020018381526020018281526020014281526020013073ffffffffffffffffffffffffffffffffffffffff168152509250505092915050565b5f5f905090565b5f5f905090565b5f6001905090565b6040518060a001604052805f73ffffffffffffffffffffffffffffffffffffffff1681526020015f81526020015f81526020015f81526020015f73ffffffffffffffffffffffffffffffffffffffff1681525090565b5f604051905090565b5f5ffd5b5f5ffd5b5f73ffffffffffffffffffffffffffffffffffffffff82169050919050565b5f6101fd826101d4565b9050919050565b61020d816101f3565b8114610217575f5ffd5b50565b5f8135905061022881610204565b92915050565b5f5ffd5b5f5ffd5b5f601f19601f8301169050919050565b7f4e487b71000000000000000000000000000000000000000000000000000000005f52604160045260245ffd5b61027c82610236565b810181811067ffffffffffffffff8211171561029b5761029a610246565b5b80604052505050565b5f6102ad6101c3565b90506102b98282610273565b919050565b5f67ffffffffffffffff8211156102d8576102d7610246565b5b6102e182610236565b9050602081019050919050565b828183375f83830152505050565b5f61030e610309846102be565b6102a4565b90508281526020810184848401111561032a57610329610232565b5b6103358482856102ee565b509392505050565b5f82601f8301126103515761035061022e565b5b81356103618482602086016102fc565b91505092915050565b5f5f604083850312156103805761037f6101cc565b5b5f61038d8582860161021a565b925050602083013567ffffffffffffffff8111156103ae576103ad6101d0565b5b6103ba8582860161033d565b9150509250929050565b6103cd816101f3565b82525050565b5f819050919050565b6103e5816103d3565b82525050565b60a082015f8201516103ff5f8501826103c4565b50602082015161041260208501826103dc565b50604082015161042560408501826103dc565b50606082015161043860608501826103dc565b50608082015161044b60808501826103c4565b50505050565b5f60a0820190506104645f8301846103eb565b92915050565b5f8115159050919050565b61047e8161046a565b82525050565b5f6020820190506104975f830184610475565b92915050565b6104a6816103d3565b81146104b0575f5ffd5b50565b5f815190506104c18161049d565b92915050565b5f5f604083850312156104dd576104dc6101cc565b5b5f6104ea858286016104b3565b92505060206104fb858286016104b3565b915050925092905056fea2646970667358221220ed928ce3e06957a92440dffd5b1b759bd49f07e24cf2fa9746016cba0cac4ec564736f6c63430008230033"


def account(index: int):
    Account.enable_unaudited_hdwallet_features()
    return Account.from_mnemonic(FOUNDRY_MNEMONIC, account_path=f"m/44'/60'/0'/0/{index}")


class ForkClient:
    """A thin JSON-RPC client for a local anvil fork, with impersonation helpers."""

    def __init__(self, url: str = "http://127.0.0.1:8545") -> None:
        self.url = url
        self._id = 0

    def rpc(self, method: str, params: list):
        self._id += 1
        body = json.dumps({"jsonrpc": "2.0", "id": self._id, "method": method, "params": params}).encode()
        req = urllib.request.Request(self.url, data=body, headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=120) as resp:
            out = json.load(resp)
        if "error" in out:
            raise RuntimeError(f"{method}: {str(out['error'])[:160]}")
        return out.get("result")

    def calldata(self, sig: str, *args: bytes) -> str:
        return "0x" + (selector(sig) + b"".join(args)).hex()

    def call(self, to: str, data: str) -> str:
        return self.rpc("eth_call", [{"to": to, "data": data}, "latest"])

    def impersonate(self, addr: str, balance_wei: int = 20 * 10**18) -> None:
        self.rpc("anvil_impersonateAccount", [addr])
        self.rpc("anvil_setBalance", [addr, hex(balance_wei)])

    def send(self, frm: str, to, data: str, value: int = 0, gas: int = 25_000_000,
             gas_price=None) -> dict:
        tx = {"from": frm, "data": data, "value": hex(value), "gas": hex(gas)}
        if to is not None:
            tx["to"] = to
        if gas_price is not None:
            tx["gasPrice"] = hex(gas_price)
        txh = self.rpc("eth_sendTransaction", [tx])
        # A throttled archive fork (90 CU/s) can take well over a few seconds to surface a
        # receipt; poll patiently (up to ~90s) so a slow block is not read as a failure.
        for _ in range(180):
            receipt = self.rpc("eth_getTransactionReceipt", [txh])
            if receipt:
                return receipt
            time.sleep(0.5)
        raise RuntimeError(f"no receipt for {txh} after 90s")

    def role_member(self, role: str) -> str:
        raw = self.call(A.ADDRESSES["RoleStore"],
                        self.calldata("getRoleMembers(bytes32,uint256,uint256)",
                                      data_store_constant(role), (0).to_bytes(32, "big"), (1).to_bytes(32, "big")))
        return "0x" + bytes.fromhex(raw[2:])[64 + 12:96].hex()

    def base_fee(self) -> int:
        return int(self.rpc("eth_getBlockByNumber", ["latest", False])["baseFeePerGas"], 16)


def grant_order_keeper(client: ForkClient, keeper: str) -> None:
    admin = client.role_member("ROLE_ADMIN")
    client.impersonate(admin)
    client.send(admin, A.ADDRESSES["RoleStore"],
                client.calldata("grantRole(address,bytes32)", abi_address(keeper), data_store_constant("ORDER_KEEPER")))


def install_arbsys_mock(client: ForkClient) -> int:
    """anvil does not emulate ArbSys.arbBlockNumber() at 0x64; install a constant just
    above the fork block so GMX's maxOracleBlockNumber < currentBlockNumber check passes."""
    k = int(client.rpc("eth_blockNumber", []), 16) + 100
    runtime = b"\x7f" + k.to_bytes(32, "big") + bytes([0x60, 0x00, 0x52, 0x60, 0x20, 0x60, 0x00, 0xf3])
    client.rpc("anvil_setCode", [ARBSYS, "0x" + runtime.hex()])
    return k


def deploy_mock_provider(client: ForkClient, deployer) -> str:
    """Deploy MockProvider.sol; return its address. Returns our price directly and reports
    isChainlinkOnChainProvider()=true so the Oracle skips ref-price validation."""
    client.impersonate(deployer.address)
    return client.send(deployer.address, None, MOCK_PROVIDER_CREATION, gas=2_000_000)["contractAddress"]


def point_provider(client: ForkClient, provider: str, tokens: list) -> None:
    """Repoint each token's oracle provider to `provider` and enable it (impersonate a
    CONTROLLER). Replaces the oracle surgery -- no signer/GM-report path is needed."""
    controller = client.role_member("CONTROLLER")
    client.impersonate(controller)
    ds, oracle = A.ADDRESSES["DataStore"], A.ADDRESSES["Oracle"]
    for token in tokens:
        key = keccak(data_store_constant("ORACLE_PROVIDER_FOR_TOKEN") + abi_address(oracle) + abi_address(token))
        client.send(controller, ds, client.calldata("setAddress(bytes32,address)", key, abi_address(provider)))
    enabled = keccak(data_store_constant("IS_ORACLE_PROVIDER_ENABLED") + abi_address(provider))
    client.send(controller, ds, client.calldata("setBool(bytes32,bool)", enabled, (1).to_bytes(32, "big")))


def create_increase(client: ForkClient, creator, size_usd: int, collateral_wei: int,
                    market: str = ETH_USDC_MARKET, is_long: bool = True) -> str:
    """Create a native-WETH increase via the engine's compile.py; return the order key.
    Sent at gasPrice=basefee so the contract's executionFee minimum matches the quote.
    Long buys no higher than +5% of max; short sells no lower than -5% of min."""
    client.impersonate(creator.address)
    weth = A.ADDRESSES["WNT"]
    block = int(client.rpc("eth_blockNumber", []), 16)
    wmin, wmax = feeds.oracle_price(weth, block)
    acceptable = wmax * 105 // 100 if is_long else wmin * 95 // 100
    quote = fees.quote(OrderType.MARKET_INCREASE, 0, DecreaseSwapType.NO_SWAP,
                       10 * client.base_fee(), buffer_bps=13000, ceiling_wei=10**18, tp=feeds)
    intent = IncreaseIntent(account=creator.address, market=market, collateral_token=weth,
                            size_delta_usd=Usd30(size_usd * 10**30), collateral_delta=TokenAmount(weth, collateral_wei),
                            acceptable_price=acceptable, execution_fee=Wei(1), is_long=is_long)
    compiled = comp.compile_order(intent, quote)
    receipt = client.send(creator.address, A.ADDRESSES["ExchangeRouter"], "0x" + compiled.to_calldata().hex(),
                          compiled.msg_value_wei, gas_price=client.base_fee())
    if int(receipt["status"], 16) != 1:
        raise RuntimeError("create reverted on fork")
    topic = "0x" + feeds.event_name_hash("OrderCreated").hex()
    logs = client.rpc("eth_getLogs", [{"address": feeds.EVENT_EMITTER, "fromBlock": receipt["blockNumber"],
                                       "toBlock": receipt["blockNumber"], "topics": [None, topic]}])
    return logs[-1]["topics"][2]


def create_decrease(client: ForkClient, creator, size_delta_usd30: int, withdrawal_wei: int,
                    market: str = ETH_USDC_MARKET, is_long: bool = True) -> str:
    """Create a MARKET_DECREASE via the engine's compiler; return the order key.
    `size_delta_usd30` is already 10^30-scaled (the tests derive it from the on-chain
    size), `withdrawal_wei` is the initialCollateralDeltaAmount to withdraw (0 = pure size
    reduction). acceptablePrice is set well past mark on the worse side so the decrease
    always executes: a long sells no lower than -10%, a short buys back no higher than +10%."""
    client.impersonate(creator.address)
    weth = A.ADDRESSES["WNT"]
    wmin, wmax = feeds.oracle_price(weth, int(client.rpc("eth_blockNumber", []), 16))
    acceptable = wmin * 90 // 100 if is_long else wmax * 110 // 100
    quote = fees.quote(OrderType.MARKET_DECREASE, 0, DecreaseSwapType.NO_SWAP,
                       10 * client.base_fee(), buffer_bps=13000, ceiling_wei=10**18, tp=feeds)
    intent = DecreaseIntent(account=creator.address, market=market, collateral_token=weth,
                            size_delta_usd=Usd30(size_delta_usd30), collateral_delta=TokenAmount(weth, withdrawal_wei),
                            acceptable_price=acceptable, execution_fee=Wei(1), is_long=is_long)
    compiled = comp.compile_order(intent, quote)
    receipt = client.send(creator.address, A.ADDRESSES["ExchangeRouter"], "0x" + compiled.to_calldata().hex(),
                          compiled.msg_value_wei, gas_price=client.base_fee())
    if int(receipt["status"], 16) != 1:
        raise RuntimeError("decrease create reverted on fork")
    topic = "0x" + feeds.event_name_hash("OrderCreated").hex()
    logs = client.rpc("eth_getLogs", [{"address": feeds.EVENT_EMITTER, "fromBlock": receipt["blockNumber"],
                                       "toBlock": receipt["blockNumber"], "topics": [None, topic]}])
    return logs[-1]["topics"][2]


def execute_order(client: ForkClient, keeper, order_key: str, provider: str,
                  tokens: list, prices: list) -> dict:
    """Keeper-execute the order: SetPricesParams with each token priced via the mock
    provider (data = abi.encode(min, max)). Returns the receipt."""
    data = [abi_encode(["uint256", "uint256"], [mn, mx]) for mn, mx in prices]
    spp = "(address[],address[],bytes[])"
    exec_data = client.calldata("executeOrder(bytes32," + spp + ")") + abi_encode(
        ["bytes32", spp], [bytes.fromhex(order_key[2:]), (list(tokens), [provider] * len(tokens), data)]).hex()
    client.impersonate(keeper.address)
    return client.send(keeper.address, A.ADDRESSES["OrderHandler"], exec_data, gas=30_000_000, gas_price=client.base_fee())


# -- reads back off the FORK (not the live archive) via the engine's pure decoders --------

def eth_usdc_market() -> "health.Market":
    """The ETH/USDC market's four addresses (index=long=WETH, short=USDC)."""
    weth = A.ADDRESSES["WNT"]
    return health.Market(address=ETH_USDC_MARKET, index_token=weth, long_token=weth, short_token=USDC)


def read_position(client: ForkClient, key: bytes) -> "positions.Position":
    """Reader.getPosition through the fork, decoded by the engine's own pure decoder."""
    data = "0x" + (selector("getPosition(address,bytes32)")
                   + abi_address(A.ADDRESSES["DataStore"]) + key).hex()
    raw = client.call(A.ADDRESSES["Reader"], data)
    return positions.decode_position(bytes.fromhex(raw[2:]))


def read_floor(client: ForkClient, key: bytes, block: int) -> "health.Liquidation":
    """Reader.isPositionLiquidatable through the fork — the keeper's own check, giving the
    live min_collateral_usd and the binding leverage floor (min_collateral_for_leverage) so
    a withdrawal-zeroing scenario can size itself into the window from real chain values."""
    m = eth_usdc_market()
    prices = health.market_prices(m, block)
    args = abi_encode(
        ["address", "address", "bytes32", health._MARKET_PROPS, health._MARKET_PRICES, "bool", "bool"],
        [A.ADDRESSES["DataStore"], A.ADDRESSES["ReferralStorage_candidate"], key,
         (m.address, m.index_token, m.long_token, m.short_token), prices.as_tuple(), True, True])
    data = "0x" + selector(health._LIQ_SIG).hex() + args.hex()
    raw = client.call(A.ADDRESSES["Reader"], data)
    return health.decode_liquidation(bytes.fromhex(raw[2:]))


def get_uint_fork(client: ForkClient, name: str) -> int:
    """A DataStore uint read through the fork (globals like MIN_POSITION_SIZE_USD, so the
    predictor cross-check uses the same values the executing contract will)."""
    data = "0x" + (selector("getUint(bytes32)") + data_store_constant(name)).hex()
    return int(client.call(A.ADDRESSES["DataStore"], data), 16)


def logs_for(client: ForkClient, name: str, receipt: dict) -> list:
    """Every EventEmitter log of the given GMX event name in the receipt's block."""
    topic = "0x" + feeds.event_name_hash(name).hex()
    return client.rpc("eth_getLogs", [{"address": feeds.EVENT_EMITTER, "fromBlock": receipt["blockNumber"],
                                       "toBlock": receipt["blockNumber"], "topics": [None, topic]}])
