"""the encoder is byte-identical to what Arbitrum accepted.

The differential vectors in tests/vectors/ are real createOrder element calldata pulled
from live create transactions (tools/record_order_vectors.py). For each: decode with our
codec, re-encode, assert the bytes are identical. A wrong type in the tuple string, a
transposed field, a padding error — any of them breaks byte identity against reality.
"""

import json
from pathlib import Path

import pytest

from gmxexec import addresses as A
from gmxexec import encode

VECTORS = json.loads((Path(__file__).parent / "vectors" / "create_order_vectors.json").read_text(
    encoding="utf-8"))["vectors"]


def test_there_are_vectors_of_both_market_types():
    types = {v["order_type"] for v in VECTORS}
    assert 2 in types and 4 in types, f"need increase(2) and decrease(4); have {types}"


@pytest.mark.parametrize("vec", VECTORS, ids=lambda v: v["label"])
def test_decode_reencode_is_byte_identical(vec):
    element = bytes.fromhex(vec["calldata"][2:])
    params = encode.decode_create_order(element)
    assert encode.encode_create_order(params) == element


@pytest.mark.parametrize("vec", VECTORS, ids=lambda v: v["label"])
def test_decoded_order_type_and_side_match_the_recorded_metadata(vec):
    params = encode.decode_create_order(bytes.fromhex(vec["calldata"][2:]))
    assert int(params[2]) == vec["order_type"]
    assert bool(params[4]) == vec["is_long"]
    assert len(params[0][6]) == vec["swap_path_len"]  # swapPath[]


def test_selector_agrees_with_the_address_table():
    assert encode.CREATE_ORDER_SELECTOR == A.SELECTORS["createOrder"]
    assert encode.MULTICALL_SELECTOR == A.SELECTORS["multicall"]


def test_decode_rejects_a_non_createorder_calldata():
    with pytest.raises(ValueError):
        encode.decode_create_order(bytes.fromhex("deadbeef") + b"\x00" * 32)


def test_split_multicall_rejects_non_multicall():
    with pytest.raises(ValueError):
        encode.split_multicall(bytes.fromhex("aabbccdd"))
