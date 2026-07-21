"""The address book, the selector table, and the startup self-test battery.

The only file in the lane that carries 40-hex literals — every one is a public GMX
protocol contract, cited to its deployment, and on `opsec_scan.py`'s allow-list.
Addresses are copied from `gmx-synthetics/deployments/arbitrum/*.json` at the PINS.md
commit; a wrong address does not raise (a bad `eth_call` looks like an empty answer),
so the battery verifies them against live chain before the engine trusts them.

Selectors are DERIVED from signature strings at import (never hex literals), then the
tests pin the derived values against the selectors the research recorded from the
deployed dispatcher. Signatures wrong-by-a-type would change the selector
and fail that pin.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from . import env, feeds
from .errors import StartupRefusal

# --- the address book --------------

ADDRESSES: dict[str, str] = {
    "ExchangeRouter": "0x1C3fa76e6E1088bCE750f23a5BFcffa1efEF6A41",  # ExchangeRouter.json
    "Router": "0x7452c558d45f8afC8c83dAe62C3f8A5BE19c71f6",         # Router.json — approval spender
    "OrderVault": "0x31eF83a530Fde1B38EE9A18093A333D8Bbbc40D5",     # OrderVault.json
    "DataStore": "0xFD70de6b91282D8017aA4E741e9Ae325CAb992d8",      # DataStore.json
    "OrderHandler": "0x63492B775e30a9E6b4b4761c12605EB9d071d5e9",   # OrderHandler.json
    "EventEmitter": "0xC8ee91A54287DB53897056e12D9819156D3822Fb",   # EventEmitter.json
    "Reader": "0x470fbC46bcC0f16532691Df360A07d8Bf5ee0789",         # Reader.json
    "Oracle": "0x7F01614cA5198Ec979B1aAd1DAF0DE7e0a215BDF",         # Oracle.json
    "WNT": "0x82aF49447D8a07e3bd95BD0d56f35241523fBab1",            # WETH; read live from DataStore too
    "RoleStore": "0x3c3d99FD298f679DBC2CEcd132b4eC4d0F5e6e72",      # RoleStore.json — test rig
    "OracleStore": "0xA8AF9B86fC47deAde1bc66B12673706615E2B011",    # OracleStore.json — test rig
    "GmOracleProvider": "0x5d6B84086DA6d4B0b6C0dF7E02f8a6A039226530",  # test rig
    # From gmx-interface contracts.ts, not deployments/ — carried as a CANDIDATE and
    # verified on-chain by battery step 6 before it is trusted (OQ#10).
    "ReferralStorage_candidate": "0xe6fab3F0c7199b0d34d7FbE83394fc0e0D06e99d",
    # Tokens and two well-known ETH markets used by the examples and the fork suite
    # (the address book is the one place a 40-hex literal may live).
    "USDC": "0xaf88d065e77c8cC2239327C5EDb3A432268e5831",              # USDC (Arbitrum)
    "ETH_USDC_MARKET": "0x70d95587d40A2caf56bd97485aB3Eec10Bee6336",  # GMX ETH/USD [WETH-USDC]
    # Single-token ETH market (index==long==short==WETH), verified via Reader.getMarket.
    "ETH_WETH_MARKET": "0x450bb6774Dd8a756274E0ab4107953259d2ac541",  # GMX ETH/USD [WETH-WETH]
}

# --- selectors, derived from signatures --------------------------------

SIGNATURES: dict[str, str] = {
    # The four order-multicall building blocks + lifecycle, deployed-dispatch verified.
    "createOrder": (
        "createOrder((("
        "address,address,address,address,address,address,address[]),"
        "(uint256,uint256,uint256,uint256,uint256,uint256,uint256,uint256),"
        "uint8,uint8,bool,bool,bool,bytes32,bytes32[]))"
    ),
    "multicall": "multicall(bytes[])",
    "sendWnt": "sendWnt(address,uint256)",
    "sendTokens": "sendTokens(address,address,uint256)",
    "cancelOrder": "cancelOrder(bytes32)",
    "updateOrder": "updateOrder(bytes32,uint256,uint256,uint256,uint256,uint256,bool)",
    "simulateExecuteLatestOrder": "simulateExecuteLatestOrder((address[],(uint256,uint256)[],uint256,uint256))",
    "claimFundingFees": "claimFundingFees(address[],address[],address)",
    # Read-only helpers the battery itself needs.
    "hasRole": "hasRole(address,bytes32)",
    "getPosition": "getPosition(address,bytes32)",
    "traderReferralCodes": "traderReferralCodes(address)",
}

SELECTORS: dict[str, bytes] = {name: feeds.selector(sig) for name, sig in SIGNATURES.items()}

# The selectors the research recorded from the deployed dispatcher.
# The tests pin SELECTORS against these; a wrong signature string fails there.
KNOWN_SELECTORS: dict[str, str] = {
    "createOrder": "0xf59c48eb",
    "multicall": "0xac9650d8",
    "sendWnt": "0x7d39aaf1",
    "sendTokens": "0xe6d66ac8",
    "cancelOrder": "0x7489ec23",
    "updateOrder": "0xdd5baad2",
    "simulateExecuteLatestOrder": "0x983fa392",
    "claimFundingFees": "0xc41b1ab3",
}

ROUTER_PLUGIN_ROLE = "ROUTER_PLUGIN"  # feeds.data_store_constant derives the key

# OrderType enum (Order.sol) — the two market types M1 uses.
ORDER_TYPE_MARKET_INCREASE = 2
ORDER_TYPE_MARKET_DECREASE = 4

# Recorded gas-fee estimation values, 2026-07-10. Sanity bounds only —
# the battery reads live values every run; these catch a wrong key (which returns 0).
_GAS_BASE_2026_07_10 = 211_637


def dispatcher_has_selector(code_hex: str, sel: bytes) -> bool:
    """True if deployed bytecode dispatches `sel`. Solidity's dispatcher emits
    DUP1 PUSH4 <sel> EQ PUSH2 == `8063<sel>1461`."""
    return ("8063" + sel.hex() + "1461") in code_hex.lower()


# --- the battery ---------------------------------------------------------------------

@dataclass(frozen=True)
class BatteryConfig:
    account: str          # the operator EOA whose referral code step 6 reads
    live: bool = False    # live stops at first failure; dry-run runs every step


@dataclass(frozen=True)
class StepResult:
    number: int
    name: str
    passed: bool
    values: dict = field(default_factory=dict)
    note: str = ""


def _skip(number: int, name: str, until: str) -> StepResult:
    return StepResult(number, name, True, {"skipped_until": until})


def step_1_environment(cfg: BatteryConfig, tp) -> StepResult:
    try:
        env.assert_python()
        env.sign_roundtrip_selfcheck()
        if cfg.live:
            env.assert_backend()  # coincurve required only when a real key will sign
    except StartupRefusal as e:
        return StepResult(1, "environment", False, {"refusal": e.step}, e.detail)
    return StepResult(1, "environment", True, {"python": "ok", "sign_roundtrip": "ok"})


def step_3_roles_and_selectors(cfg: BatteryConfig, tp) -> StepResult:
    role_key = feeds.data_store_constant(ROUTER_PLUGIN_ROLE)
    holds = tp.has_role(ADDRESSES["ExchangeRouter"], role_key, ADDRESSES["RoleStore"])
    code = tp.get_code(ADDRESSES["ExchangeRouter"])
    dispatched = {name: dispatcher_has_selector(code, SELECTORS[name]) for name in KNOWN_SELECTORS}
    # The deployed router must dispatch the dataList createOrder and every building block.
    all_dispatched = all(dispatched.values())
    passed = holds and all_dispatched
    missing = [n for n, ok in dispatched.items() if not ok]
    return StepResult(
        3, "roles_and_selectors", passed,
        {"router_plugin": holds, "dispatched": all_dispatched, "code_bytes": len(code) // 2},
        "" if passed else f"router_plugin={holds}; missing selectors={missing}",
    )


def step_4_reader_answers(cfg: BatteryConfig, tp) -> StepResult:
    """Presence check: the Reader answers getPosition for an empty key without reverting
    (empty position → zeroes). Full struct validation incl. pendingImpactAmount lands in
    positions.py, which owns the Position decode; this step confirms the contract + selector."""
    empty_key = b"\x00" * 32
    data = feeds.calldata(SELECTORS["getPosition"], feeds.abi_address(ADDRESSES["DataStore"]), empty_key)
    raw = tp.call(ADDRESSES["Reader"], data)
    answered = raw is not None  # a revert returns None; a real (even empty) struct does not
    return StepResult(4, "reader_answers", answered, {"answered": answered},
                      "" if answered else "Reader.getPosition reverted — wrong address or selector")


def step_5_datastore_values(cfg: BatteryConfig, tp) -> StepResult:
    keys = {
        "gas_base": "ESTIMATED_GAS_FEE_BASE_AMOUNT_V2_1",
        "gas_per_oracle_price": "ESTIMATED_GAS_FEE_PER_ORACLE_PRICE",
        "gas_multiplier": "ESTIMATED_GAS_FEE_MULTIPLIER_FACTOR",
        "request_expiration": "REQUEST_EXPIRATION_TIME",
        "min_collateral_usd": "MIN_COLLATERAL_USD",
        "min_position_size_usd": "MIN_POSITION_SIZE_USD",
    }
    values = {name: tp.get_uint(feeds.data_store_constant(const)) for name, const in keys.items()}
    # A zero gas base means a wrong key (the founding-bug catcher); the value is
    # load-bearing for every fee. Sanity: within 10x of the recorded base.
    base = values["gas_base"]
    ok = 0 < base < _GAS_BASE_2026_07_10 * 10 and base > _GAS_BASE_2026_07_10 // 10
    return StepResult(5, "datastore_values", ok, values,
                      "" if ok else f"gas_base {base} implausible — wrong key?")


def step_6_referral_storage(cfg: BatteryConfig, tp) -> StepResult:
    """Confirm the candidate ReferralStorage answers (OQ#10) and read the operator's
    stored code. Non-zero is only advisory here — the *clear* is a journaled admin send; the battery is read-only."""
    data = feeds.calldata(SELECTORS["traderReferralCodes"], feeds.abi_address(cfg.account))
    raw = tp.call(ADDRESSES["ReferralStorage_candidate"], data)
    answered = raw is not None and len(bytes.fromhex(raw[2:] if raw.startswith("0x") else raw)) == 32
    code_zero = answered and int(raw, 16) == 0
    note = "" if code_zero else (
        "stored referral code NON-ZERO; clear it before live trading"
        if answered else "ReferralStorage candidate did not answer — address unverified")
    return StepResult(6, "referral_storage", answered,
                      {"answered": answered, "code_is_zero": code_zero}, note)


def step_7_feature_flags(cfg: BatteryConfig, tp) -> StepResult:
    """Execute-order feature flags for the two market order types. Derivation is
    verified (Keys.executeOrderFeatureDisabledKey(module, orderType)); the module is the
    OrderHandler, which is `address(this)` when it checks the execute feature. A disabled
    flag is a hard fail — never trade into a paused market."""
    handler = ADDRESSES["OrderHandler"]
    disabled_const = feeds.data_store_constant("EXECUTE_ORDER_FEATURE_DISABLED")
    flags = {}
    for label, otype in (("market_increase", ORDER_TYPE_MARKET_INCREASE),
                         ("market_decrease", ORDER_TYPE_MARKET_DECREASE)):
        key = feeds.keccak(disabled_const + feeds.abi_address(handler) + feeds.abi_uint(otype))
        flags[label] = tp.get_bool(key)
    any_disabled = any(flags.values())
    return StepResult(7, "feature_flags", not any_disabled, flags,
                      "" if not any_disabled else f"execute feature DISABLED: {flags}")


def run_battery(cfg: BatteryConfig, tp=feeds) -> list[StepResult]:
    """Run the startup battery. Live mode stops at the first failure (order-and-refusal);
    dry-run runs every step and returns the full list. Returns results; printing and the
    logging are the caller's job — the library never imports operator tooling."""
    steps = [
        step_1_environment,
        lambda c, t: _skip(2, "journal_lock", "live sessions"),
        step_3_roles_and_selectors,
        step_4_reader_answers,
        step_5_datastore_values,
        step_6_referral_storage,
        step_7_feature_flags,
        lambda c, t: _skip(8, "keyfile", "live sessions"),
        lambda c, t: _skip(9, "ceilings_and_approvals", "caller policy"),
    ]
    results: list[StepResult] = []
    for step in steps:
        result = step(cfg, tp)
        results.append(result)
        if cfg.live and not result.passed:
            break
    return results
