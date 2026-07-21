"""Minimal JSON-RPC, able to read state at a historical block.

Historical `eth_call` needs an archive node. Supply one via GMX_RPC_URL. Its URL is
never logged, never included in an exception, and never written to a file: these
endpoints usually carry the API key in the path.

Public endpoints serve `latest` fine but will reject historical state with
"missing trie node".
"""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request

from .keccak import selector
from .keys import DATA_STORE

_HEADERS = {"Content-Type": "application/json", "User-Agent": "Mozilla/5.0 (gmxexec)"}

PUBLIC_RPC = (
    "https://arb1.arbitrum.io/rpc",
    "https://arbitrum-one.publicnode.com",
)

SEL_GET_UINT = selector("getUint(bytes32)")
SEL_GET_BOOL = selector("getBool(bytes32)")
SEL_GET_ADDRESS = selector("getAddress(bytes32)")
SEL_GET_ADDRESS_COUNT = selector("getAddressCount(bytes32)")
SEL_GET_ADDRESS_VALUES_AT = selector("getAddressValuesAt(bytes32,uint256,uint256)")


class RpcError(RuntimeError):
    pass


class ArchiveRequired(RpcError):
    pass


def endpoints() -> list[str]:
    private = os.environ.get("GMX_RPC_URL")
    return ([private] if private else []) + list(PUBLIC_RPC)


def has_archive() -> bool:
    return bool(os.environ.get("GMX_RPC_URL"))


def _post(url: str, payload: dict) -> dict:
    req = urllib.request.Request(url, data=json.dumps(payload).encode(), headers=_HEADERS)
    with urllib.request.urlopen(req, timeout=45) as r:
        return json.load(r)


def _rpc(method: str, params: list, *, retries: int = 4) -> object:
    failures = 0
    for url in endpoints():
        for attempt in range(retries):
            try:
                out = _post(url, {"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
            except (urllib.error.URLError, TimeoutError, json.JSONDecodeError):
                failures += 1
                time.sleep(0.5 * (attempt + 1))
                continue
            if "error" in out:
                failures += 1
                break  # a real RPC error; try the next endpoint, not the same one again
            return out.get("result")
    raise RpcError(f"all endpoints failed after {failures} attempts (URLs withheld)")


def block_number() -> int:
    return int(_rpc("eth_blockNumber", []), 16)


def block_timestamp(block: int) -> int:
    blk = _rpc("eth_getBlockByNumber", [hex(block), False])
    if not blk:
        raise RpcError(f"no block {block}")
    return int(blk["timestamp"], 16)


def call(to: str, data: str, block: int | str = "latest") -> str | None:
    """A read-only eth_call to any contract. This library sends nothing, ever."""
    tag = block if isinstance(block, str) else hex(block)
    if tag != "latest" and not has_archive():
        raise ArchiveRequired("historical state needs an archive node; set GMX_RPC_URL")
    result = _rpc("eth_call", [{"to": to, "data": data}, tag])
    return None if not result or result == "0x" else result


def get_uint(key: bytes, block: int | str = "latest") -> int:
    raw = call(DATA_STORE, SEL_GET_UINT + key.hex(), block)
    return 0 if raw is None else int(raw, 16)


def get_logs(address: str, topics: list[str | None], from_block: int, to_block: int) -> list[dict]:
    """eth_getLogs over a block range. Returns raw log dicts, oldest first.

    Logs come from receipts, not state, so this does NOT need an archive node —
    verified to 90-day depth on a public endpoint. What public endpoints do cap is
    the block range per request; callers keep spans small and walk.
    """
    if to_block < from_block:
        raise ValueError("to_block before from_block")
    out = _rpc("eth_getLogs", [{
        "address": address,
        "fromBlock": hex(from_block),
        "toBlock": hex(to_block),
        "topics": topics,
    }])
    return out or []


def get_bool(key: bytes, block: int | str = "latest") -> bool:
    raw = call(DATA_STORE, SEL_GET_BOOL + key.hex(), block)
    return bool(raw and int(raw, 16))


def get_address(key: bytes, block: int | str = "latest") -> str:
    """DataStore getAddress. The zero address means the key is unset — or wrong;
    like getUint's 0, absence and error are indistinguishable here."""
    raw = call(DATA_STORE, SEL_GET_ADDRESS + key.hex(), block)
    return "0x" + (raw[-40:] if raw else "0" * 40)


def get_address_count(set_key: bytes, block: int | str = "latest") -> int:
    """Size of a DataStore enumerable address set (e.g. Keys.MARKET_LIST)."""
    raw = call(DATA_STORE, SEL_GET_ADDRESS_COUNT + set_key.hex(), block)
    return 0 if raw is None else int(raw, 16)


def get_address_values_at(set_key: bytes, start: int, end: int, block: int | str = "latest") -> list[str]:
    """A slice [start, end) of a DataStore address set."""
    payload = SEL_GET_ADDRESS_VALUES_AT + set_key.hex() + start.to_bytes(32, "big").hex() + end.to_bytes(32, "big").hex()
    raw = call(DATA_STORE, payload, block)
    if raw is None:
        return []
    data = bytes.fromhex(raw[2:])
    n = int.from_bytes(data[32:64], "big")
    return ["0x" + data[64 + 32 * i + 12:64 + 32 * (i + 1)].hex() for i in range(n)]
