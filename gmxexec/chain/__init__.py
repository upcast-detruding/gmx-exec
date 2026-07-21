"""Read-only chain primitives: keccak/selectors, DataStore keys, a minimal JSON-RPC
transport, the EventLog decoder, and oracle-price reconstruction. Self-contained
(stdlib only). The rest of the package reaches the chain ONLY through feeds.py,
which is the sole importer of this subpackage — a tested boundary.
"""
