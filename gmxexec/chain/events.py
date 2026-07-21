"""Decode EventEmitter payloads. Pure, offline; fixture-tested against recorded logs.

GMX emits every protocol event through generic `EventLog1`/`EventLog2` events whose
non-indexed payload is always the same shape:

    (address msgSender, string eventName, EventUtils.EventLogData eventData)

`EventLogData` is seven groups — address, uint, int, bool, bytes32, bytes, string —
each holding named single values and named arrays. The event's meaning lives in this
data, not in the ABI, so one decoder serves every event.

Topics are the caller's job, and carry the usual trap: `topics[1]` is
`keccak256(bytes(name))` — the raw-UTF-8 scheme, see `keys.py` — while `topics[2]`
is event-specific (the market for the accumulator updates, the TOKEN for
`OraclePriceUpdate`).
"""

from __future__ import annotations

from dataclasses import dataclass

# --- type descriptors for the one struct we ever decode --------------------------------
# ("tuple", [...]) and ("array", t) nest; everything else is a 32-byte word.

def _kv(value_type: object) -> tuple:
    return ("tuple", ["string", value_type])


def _group(value_type: object) -> tuple:
    """One EventUtils group: KeyValue[] items, then ArrayKeyValue[] arrayItems."""
    return ("tuple", [("array", _kv(value_type)), ("array", ("tuple", ["string", ("array", value_type)]))])


EVENT_LOG_DATA = ("tuple", [_group("address"), _group("uint"), _group("int"),
                            _group("bool"), _group("bytes32"), _group("bytes"), _group("string")])


class DecodeError(ValueError):
    pass


def _is_dynamic(t: object) -> bool:
    if t in ("string", "bytes"):
        return True
    return isinstance(t, tuple) and (t[0] == "array" or any(_is_dynamic(c) for c in t[1]))


def _static_size(t: object) -> int:
    if isinstance(t, tuple) and t[0] == "tuple":
        return sum(_static_size(c) for c in t[1])
    return 32


def _word(data: bytes, offset: int) -> int:
    if offset + 32 > len(data):
        raise DecodeError(f"truncated payload: word at {offset} past end ({len(data)} bytes)")
    return int.from_bytes(data[offset:offset + 32], "big")


def _decode(t: object, data: bytes, frame: int, head: int) -> object:
    """`frame` is where the enclosing tuple/array body starts — dynamic offsets are
    relative to it, which is the part of ABI encoding that is easy to get wrong."""
    if _is_dynamic(t):
        body = frame + _word(data, head)
        if t == "string":
            n = _word(data, body)
            return data[body + 32:body + 32 + n].decode("utf-8", errors="replace")
        if t == "bytes":
            n = _word(data, body)
            return data[body + 32:body + 32 + n]
        if t[0] == "array":
            n = _word(data, body)
            inner, step = body + 32, 32 if _is_dynamic(t[1]) else _static_size(t[1])
            return [_decode(t[1], data, inner, inner + i * step) for i in range(n)]
        out, offset = [], 0  # dynamic tuple: fresh frame at its body
        for component in t[1]:
            out.append(_decode(component, data, body, body + offset))
            offset += 32 if _is_dynamic(component) else _static_size(component)
        return tuple(out)
    if t == "address":
        return "0x" + data[head + 12:head + 32].hex()
    if t == "bool":
        return bool(_word(data, head))
    if t == "int":
        v = _word(data, head)
        return v - (1 << 256) if v >= 1 << 255 else v
    if t == "bytes32":
        return data[head:head + 32]
    return _word(data, head)  # uint


@dataclass(frozen=True)
class DecodedEvent:
    """One EventLog1/EventLog2 payload, with the seven groups flattened by key.

    GMX keys are unique within an event; if one ever repeats across groups the later
    group wins, silently — check `gmx-synthetics` before trusting a new event's keys.
    """

    msg_sender: str
    name: str
    items: dict[str, object]
    array_items: dict[str, list]


def decode_event_log(data: bytes) -> DecodedEvent:
    """Decode the `data` blob of an EventLog1/EventLog2 log. Topics are not consumed
    here: match `topics[1]` against `keys.event_name_hash(...)` before calling."""
    msg_sender = _decode("address", data, 0, 0)
    name = _decode("string", data, 0, 32)
    groups = _decode(EVENT_LOG_DATA, data, 0, 64)
    items: dict[str, object] = {}
    array_items: dict[str, list] = {}
    for single, arrays in groups:
        for key, value in single:
            items[key] = value
        for key, value in arrays:
            array_items[key] = value
    return DecodedEvent(msg_sender=msg_sender, name=name, items=items, array_items=array_items)
