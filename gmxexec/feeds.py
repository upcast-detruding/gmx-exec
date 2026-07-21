"""The single seam to the chain layer — the ONLY module that imports `gmxexec.chain`.

The chain subpackage is the read-only transport and the keccak / ABI / DataStore-key
primitives. Confining the import here keeps `test_chain_import_confined_to_the_seam`
meaningful: every other module reads the chain through this facade, so the read
surface is one file wide.

Everything here is READ-ONLY. There is no send-capable method in this module, now or
ever (`test_only_read_only_rpc_methods_outside_core`). Keys are derived at call time,
never hardcoded — a wrong key returns 0 and looks like an answer.
"""

from __future__ import annotations

import json as _json
import urllib.error as _urlerr
import urllib.request as _urlreq


from .chain import keys as _keys  # noqa: E402
from .chain import prices as _prices  # noqa: E402
from .chain import rpc as _rpc  # noqa: E402
from .chain.events import decode_event_log as _decode_event_log  # noqa: E402
from .chain.keccak import keccak256 as _keccak256  # noqa: E402
from .chain.keccak import selector as _selector_hex  # noqa: E402

DATA_STORE = _keys.DATA_STORE
EVENT_EMITTER = _keys.EVENT_EMITTER

_HEADERS = {"Content-Type": "application/json", "User-Agent": "Mozilla/5.0 (gmxexec)"}


# --- pure primitives (no network) ----------------------------------------------------

def keccak(data: bytes) -> bytes:
    return _keccak256(data)


def selector(signature: str) -> bytes:
    """4-byte function selector as bytes. the chain layer returns 0x-hex; this package wants bytes."""
    return bytes.fromhex(_selector_hex(signature)[2:])


def data_store_constant(name: str) -> bytes:
    return _keys.data_store_constant(name)


def event_name_hash(name: str) -> bytes:
    return _keys.event_name_hash(name)


def decode_event_log(data: bytes):
    """Decode an EventLog1/EventLog2 payload (the generic EventLogData decoder). The
    truth half of the seam — the watcher reads every order event through here."""
    return _decode_event_log(data)


def abi_address(addr: str) -> bytes:
    return _keys.abi_address(addr)


def abi_bool(value: bool) -> bytes:
    return _keys.abi_bool(value)


def abi_uint(value: int) -> bytes:
    return _keys.abi_uint(value)


def calldata(sig_or_selector: str | bytes, *encoded_args: bytes) -> str:
    """0x-prefixed calldata from a signature (str) or 4-byte selector + ABI-encoded words."""
    sel = selector(sig_or_selector) if isinstance(sig_or_selector, str) else sig_or_selector
    return "0x" + sel.hex() + b"".join(encoded_args).hex()


# --- read-only network ---------------------------------------------------------------

def call(to: str, data: str, block: int | str = "latest") -> str | None:
    return _rpc.call(to, data, block)


def get_uint(key: bytes, block: int | str = "latest") -> int:
    return _rpc.get_uint(key, block)


def get_bool(key: bytes, block: int | str = "latest") -> bool:
    return _rpc.get_bool(key, block)


def get_address(key: bytes, block: int | str = "latest") -> str:
    return _rpc.get_address(key, block)


def get_logs(address: str, topics: list, from_block: int, to_block: int) -> list:
    return _rpc.get_logs(address, topics, from_block, to_block)


def block_number() -> int:
    return _rpc.block_number()


def base_fee_per_gas(block: int | str = "latest") -> int:
    """The block base fee (Arbitrum type-2). maxFeePerGas = 2 x this."""
    tag = block if isinstance(block, str) else hex(block)
    blk = _rpc._rpc("eth_getBlockByNumber", [tag, False])
    if not blk or "baseFeePerGas" not in blk:
        raise _rpc.RpcError("no baseFeePerGas in block header")
    return int(blk["baseFeePerGas"], 16)


def get_code(address: str, block: int | str = "latest") -> str:
    """eth_getCode — deployed runtime bytecode. Read-only; used for selector-dispatch
    verification."""
    tag = block if isinstance(block, str) else hex(block)
    return _rpc._rpc("eth_getCode", [address, tag]) or "0x"


def get_balance(address: str, block: int | str = "latest") -> int:
    """eth_getBalance — the account's native ETH balance in wei. Read-only; a cost
    reconcile reads it before and after a full cycle so the all-in cost is exact to the wei."""
    tag = block if isinstance(block, str) else hex(block)
    return int(_rpc._rpc("eth_getBalance", [address, tag]), 16)


def get_transaction(tx_hash: str) -> dict | None:
    """eth_getTransactionByHash — read-only. The `input` field is the calldata a create
    tx sent to ExchangeRouter (a multicall); watch.py and the vector recorder read it."""
    return _rpc._rpc("eth_getTransactionByHash", [tx_hash])


def block_timestamp(block: int) -> int:
    return _rpc.block_timestamp(block)


def oracle_price(token: str, block: int) -> tuple[int, int]:
    """The (min, max) index price the protocol used at `block`, reconstructed from
    OraclePriceUpdate logs (the chain layer's price reconstruction). The simulation gate feeds
    these to simulateExecuteLatestOrder."""
    point = _prices.price_at(token, block)
    return (point.min_price, point.max_price)


def _has_revert_data(err: dict) -> bool:
    data = err.get("data")
    if isinstance(data, dict):
        data = data.get("data")
    return isinstance(data, str) and data.startswith("0x") and len(data) >= 10


def eth_call_raw(call_obj: dict, block: int | str = "latest", overrides: dict | None = None) -> dict:
    """A read-only eth_call that PRESERVES the revert payload — chain.rpc.call swallows
    errors, but the simulation gate needs the revert selector and data. Tries
    each endpoint, preferring a response that carries a result or decodable revert data.
    `overrides` is the state-override third param (provider-dependent; used only in tests)."""
    params: list = [call_obj, block if isinstance(block, str) else hex(block)]
    if overrides is not None:
        params.append(overrides)
    payload = _json.dumps({"jsonrpc": "2.0", "id": 1, "method": "eth_call", "params": params}).encode()
    last: dict = {"error": {"message": "no endpoint responded"}}
    for url in _rpc.endpoints():
        req = _urlreq.Request(url, data=payload, headers=_HEADERS)
        try:
            with _urlreq.urlopen(req, timeout=45) as resp:
                out = _json.load(resp)
        except _urlerr.HTTPError as http_err:      # a revert may arrive as a 4xx with a JSON body
            try:
                out = _json.load(http_err)
            except Exception:  # noqa: BLE001
                continue
        except Exception:  # noqa: BLE001
            continue
        if "result" in out or _has_revert_data(out.get("error") or {}):
            return out
        if "error" in out:
            last = out
    return last


def has_role(account: str, role_key: bytes, role_store: str) -> bool:
    """RoleStore.hasRole(address account, bytes32 roleKey) -> bool (verified arg order)."""
    raw = call(role_store, calldata("hasRole(address,bytes32)", abi_address(account), role_key))
    return bool(raw and int(raw, 16))
