"""The submitter — the ONLY module that broadcasts. Its own minimal urllib
transport: chain/rpc.py is read-only and stays that way. Method allowlist is exactly
eth_sendRawTransaction / eth_getTransactionReceipt / eth_getTransactionCount / eth_chainId.
Endpoint URLs never appear in a message.

Exactly-once (R7 — the chain offers no order-level idempotency):
  * the JOURNAL is the sole nonce authority; chain-ahead-of-journal HALTS (foreign signer),
    never adopts the chain's number;
  * a record is written and fsynced before the action it authorizes (journal-then-act);
  * retries resend the SAME raw bytes (same nonce cannot double-execute); re-signing never
    happens automatically; one in-flight tx per wallet;
  * crash recovery reconciles an in-flight SIGNED against chain: nonce consumed ⇒ it
    landed (CONFIRMED); not consumed ⇒ halt for the operator, never auto-resend.

Accepts exactly two pass types, GatePass or AdminPass, both from closed producers.
"""

from __future__ import annotations

import hashlib
import json
import os
import time
import urllib.request

from .. import addresses, feeds, tx
from ..admin import AdminPass
from ..errors import NonceAuthorityViolation, PassError, SubmitError
from ..simgate import GatePass

_ALLOWED_METHODS = ("eth_sendRawTransaction", "eth_getTransactionReceipt",
                    "eth_getTransactionCount", "eth_chainId")
_PUBLIC = ("https://arb1.arbitrum.io/rpc",)
_HEADERS = {"Content-Type": "application/json", "User-Agent": "Mozilla/5.0 (gmxexec)"}


class Submitter:
    # Freshness bound, calibrated to Arbitrum: ~4 blocks/s, so 150 blocks ~= 35-40 s. The
    # build pipeline itself spends seconds in sequential RPC between minting a pass and
    # verifying it (live testing found 20 blocks ~= 5 s REFUSED an honest same-pipeline send).
    # A bound that fires on the happy path teaches retry-until-lucky, which is worse than
    # a bound sized to the pipeline; the binding price protection is acceptablePrice,
    # enforced on-chain at execution -- this is defense-in-depth against a FORGOTTEN pass.
    def __init__(self, signer, journal, *, endpoints=None, chain_id=tx.ARBITRUM_CHAIN_ID,
                 max_gate_age_blocks=150):
        self.signer = signer
        self.journal = journal
        self.chain_id = chain_id
        self.max_gate_age_blocks = max_gate_age_blocks
        self._endpoints = tuple(endpoints) if endpoints else self._env_endpoints()

    @staticmethod
    def _env_endpoints() -> tuple[str, ...]:
        private = os.environ.get("GMX_RPC_URL")
        eps = ([private] if private else []) + list(_PUBLIC)
        return tuple(eps)

    def _rpc(self, method: str, params: list):
        if method not in _ALLOWED_METHODS:
            raise SubmitError(f"method not allowed in the send path: {method}")
        payload = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode()
        for url in self._endpoints:
            req = urllib.request.Request(url, data=payload, headers=_HEADERS)
            try:
                with urllib.request.urlopen(req, timeout=45) as resp:
                    out = json.load(resp)
            except Exception:  # noqa: BLE001 - try the next endpoint; never surface the URL
                continue
            if "error" in out:
                raise SubmitError(f"rpc error: {(out['error'] or {}).get('message', '')[:80]} (URL withheld)")
            return out.get("result")
        raise SubmitError("all endpoints failed (URLs withheld)")

    def account_nonce(self, tag: str = "pending") -> int:
        return int(self._rpc("eth_getTransactionCount", [self.signer.address, tag]), 16)

    def _in_flight(self) -> dict | None:
        """The last SIGNED record with no matching terminal for its nonce, else None."""
        pending: dict | None = None
        for record in self.journal.entries():
            if record["kind"] == "SIGNED":
                pending = record
            elif record["kind"] in ("CONFIRMED", "ABANDONED") and pending and record.get("nonce") == pending["nonce"]:
                pending = None
        return pending

    def reconcile(self) -> None:
        """Resolve an in-flight record at startup (crash recovery). Never auto-resends."""
        pending = self._in_flight()
        if pending is None:
            return
        if self.account_nonce("latest") > pending["nonce"]:
            self.journal.append("CONFIRMED", nonce=pending["nonce"], status="reconciled")
        else:
            raise NonceAuthorityViolation(
                f"in-flight nonce {pending['nonce']} did not land; operator must resolve")

    def _next_nonce(self) -> int:
        chain = self.account_nonce("pending")
        last_signed = max((r["nonce"] for r in self.journal.entries() if r["kind"] == "SIGNED"), default=None)
        if last_signed is not None and chain > last_signed + 1:
            raise NonceAuthorityViolation(
                f"chain nonce {chain} is ahead of journal {last_signed}; another signer used this wallet")
        return chain

    def _verify_pass(self, gate, data: bytes) -> None:
        if not isinstance(gate, (GatePass, AdminPass)):
            raise PassError("a send requires a GatePass or AdminPass; there is no bypass")
        if gate.intent_hash != hashlib.sha256(data).hexdigest():
            raise PassError("pass does not match the calldata being sent")
        if feeds.block_number() - gate.block > self.max_gate_age_blocks:
            raise PassError(f"pass is stale (older than {self.max_gate_age_blocks} blocks)")

    def send(self, gate, data: bytes, value_wei: int, max_fee_per_gas: int, gas_limit: int, *,
             to: str | None = None, deadline_s: float = 120.0, poll_s: float = 0.4,
             now=time.monotonic, sleep=time.sleep) -> str:
        """Verify the pass, pin the nonce, journal-then-broadcast, poll to a verdict."""
        self._verify_pass(gate, data)
        if self._in_flight() is not None:
            raise NonceAuthorityViolation("an in-flight tx exists; reconcile first (one in-flight per wallet)")
        nonce = self._next_nonce()
        target = to or addresses.ADDRESSES["ExchangeRouter"]
        unsigned = tx.build_unsigned(target, data, value_wei, nonce, max_fee_per_gas, gas_limit, chain_id=self.chain_id)
        raw = self.signer.sign(unsigned)
        self.journal.append("SIGNED", nonce=nonce, raw_sha256=hashlib.sha256(raw).hexdigest(),
                             to=target, value=value_wei)
        tx_hash = self._rpc("eth_sendRawTransaction", ["0x" + raw.hex()])   # retry = resend same raw bytes
        self.journal.append("BROADCAST", nonce=nonce, tx_hash=tx_hash)
        deadline = now() + deadline_s
        while now() < deadline:
            receipt = self._rpc("eth_getTransactionReceipt", [tx_hash])
            if receipt:
                status = int(receipt.get("status", "0x0"), 16)
                self.journal.append("CONFIRMED", nonce=nonce, tx_hash=tx_hash, status=status)
                if status != 1:
                    raise SubmitError(f"transaction reverted on chain: {tx_hash}")
                return tx_hash
            sleep(poll_s)
        self.journal.append("ABANDONED", nonce=nonce, tx_hash=tx_hash, reason="deadline")
        raise SubmitError(f"no receipt by deadline: {tx_hash}")
