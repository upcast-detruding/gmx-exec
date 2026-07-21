"""The simulation gate.

Append `simulateExecuteLatestOrder(SimulatePricesParams)` to the SAME compiled multicall
and `eth_call` it. The keyless router entry resolves the order just created in that
multicall and runs the real execution path with the supplied prices. The verdicts are
exactly four, and only the first is a pass:

    revert EndOfOracleSimulation      -> PASS   (the sentinel always throws)
    revert <known error>              -> FAIL(name)
    revert <unknown selector / data>  -> FAIL(raw selector) — never pass
    no revert at all                  -> GateIntegrityError (the sim never ran; halt sends)

Prices come from `feeds.oracle_price` for every token the order touches — a missing price
reverts with a real reason, which is a genuine verdict, not a gate bug.
`minTimestamp = maxTimestamp = blockTimestamp + 10`.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, replace
from enum import Enum

from eth_abi import encode as _abi_encode

from . import addresses, encode, feeds
from .compile import CompiledMulticall
from .errors import EngineError

SIMULATE_PARAMS_TYPE = "(address[],(uint256,uint256)[],uint256,uint256)"
SIMULATE_SELECTOR = feeds.selector("simulateExecuteLatestOrder(" + SIMULATE_PARAMS_TYPE + ")")  # 0x983fa392
_SIM_TIMESTAMP_OFFSET = 10  # min = max = blockTimestamp + 10 (§5.2)

# Curated Errors.sol table, signatures verbatim from source. Unknown selectors fall back
# to the raw hex (§5.3); this table only makes the common verdicts readable.
_ERROR_SIGNATURES = (
    "EndOfOracleSimulation()",
    "InsufficientExecutionFee(uint256,uint256)",
    "OrderNotFulfillableAtAcceptablePrice(uint256,uint256)",
    "InsufficientWntAmountForExecutionFee(uint256,uint256)",
    "EmptyPosition()",
    "InvalidPositionSizeValues(uint256,uint256)",
    "UnexpectedPositionState()",
)
ERROR_TABLE = {feeds.selector(sig): sig.split("(")[0] for sig in _ERROR_SIGNATURES}
SENTINEL_SELECTOR = feeds.selector("EndOfOracleSimulation()")


class Verdict(Enum):
    PASS = "pass"
    FAIL = "fail"


@dataclass(frozen=True)
class GatePass:
    """The token a PASS mints. simgate is its ONLY constructor
    (`test_gatepass_minted_only_by_simgate`). core/submit.py refuses a broadcast whose
    pass is missing, stale (current block − `block` past the freshness bound), or whose
    `intent_hash` does not match the calldata being sent. Freshness is block-based:
    prices age in blocks, and a block count is deterministic to test."""

    intent_hash: str    # sha256 of the augmented multicall calldata that was simulated
    block: int          # the block the simulation ran against
    prices_hash: str    # sha256 of the token/price set fed to the simulation


@dataclass(frozen=True)
class GateResult:
    verdict: Verdict
    reason: str
    selector: str = ""
    gate_pass: GatePass | None = None

    @property
    def ok(self) -> bool:
        return self.verdict is Verdict.PASS


class GateIntegrityError(EngineError):
    """The simulation returned without reverting. The sentinel ALWAYS throws ([C2]), so a
    clean return means the simulation never ran — wrong contract, wrong calldata, a broken
    gate. The engine treats it as its own bug and halts sends (§5.3)."""


def build_simulate_element(tokens: list[str], prices: list[tuple[int, int]], block_timestamp: int) -> bytes:
    """simulateExecuteLatestOrder calldata. `prices[i]` is the (min, max) for `tokens[i]`."""
    if len(tokens) != len(prices):
        raise ValueError("one (min,max) price per token")
    ts = block_timestamp + _SIM_TIMESTAMP_OFFSET
    params = (list(tokens), [(int(mn), int(mx)) for mn, mx in prices], ts, ts)
    return SIMULATE_SELECTOR + _abi_encode([SIMULATE_PARAMS_TYPE], [params])


def augmented_calldata(compiled: CompiledMulticall, simulate_element: bytes) -> bytes:
    """The compiled multicall with the simulate element appended — one calldata to
    eth_call. simulateExecuteLatestOrder resolves the order created earlier in the list."""
    elements = list(compiled.elements) + [simulate_element]
    return encode.MULTICALL_SELECTOR + _abi_encode(["bytes[]"], [elements])


def _revert_data(response: dict) -> str | None:
    data = (response.get("error") or {}).get("data")
    if isinstance(data, dict):
        data = data.get("data")
    return data if isinstance(data, str) and data.startswith("0x") and len(data) >= 10 else None


def classify(response: dict) -> GateResult:
    """Turn a raw eth_call response into a verdict. Raises GateIntegrityError on a clean
    (non-reverting) return — only a revert can be a verdict."""
    if "result" in response and "error" not in response:
        raise GateIntegrityError("simulation did not revert; the sentinel always throws")
    data = _revert_data(response)
    if data is None:
        message = (response.get("error") or {}).get("message", "")
        return GateResult(Verdict.FAIL, f"revert without decodable data: {message[:80]}")
    selector = bytes.fromhex(data[2:10])
    if selector == SENTINEL_SELECTOR:
        return GateResult(Verdict.PASS, "EndOfOracleSimulation", "0x" + selector.hex())
    name = ERROR_TABLE.get(selector)
    return GateResult(Verdict.FAIL, name or "unknown error", "0x" + selector.hex())


def simulate(
    compiled: CompiledMulticall,
    tokens: list[str],
    prices: list[tuple[int, int]],
    block_timestamp: int,
    from_address: str,
    *,
    block: int | str = "latest",
    overrides: dict | None = None,
) -> GateResult:
    """Compile-then-simulate: eth_call the augmented multicall and classify the result.
    `from_address` must be able to fund the transfers (the operator, pre-trade); tests use
    a state `overrides` to stand one up. Never sends — this is eth_call only."""
    element = build_simulate_element(tokens, prices, block_timestamp)
    augmented = augmented_calldata(compiled, element)
    call_obj = {
        "from": from_address,
        "to": addresses.ADDRESSES["ExchangeRouter"],
        "data": "0x" + augmented.hex(),
        "value": hex(compiled.msg_value_wei),
    }
    result = classify(feeds.eth_call_raw(call_obj, block, overrides))
    if not result.ok:
        return result
    # A PASS mints the GatePass — bound to the exact ORDER calldata the submitter will
    # send (the compiled multicall, not the augmented one that carries the simulate).
    resolved_block = block if isinstance(block, int) else feeds.block_number()
    prices_hash = hashlib.sha256(repr((list(tokens), list(prices))).encode()).hexdigest()
    intent_hash = hashlib.sha256(compiled.to_calldata()).hexdigest()
    return replace(result, gate_pass=GatePass(intent_hash, resolved_block, prices_hash))
