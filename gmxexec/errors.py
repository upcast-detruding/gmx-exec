"""The error taxonomy.

Rule for the whole tree: no exception ever carries key material, an endpoint URL, or a
wallet-identifying absolute in its message. The signer's exceptions are wrapped; these base types keep messages to policy facts.
"""

from __future__ import annotations


class EngineError(Exception):
    """Base for every error this lane raises."""


class StartupRefusal(EngineError):
    """A startup self-test refused to let the engine run. Fail loud, fail early —
    the alternative is discovering the problem at broadcast time."""

    def __init__(self, step: str, detail: str = "") -> None:
        self.step = step
        self.detail = detail
        super().__init__(f"startup refusal [{step}]" + (f": {detail}" if detail else ""))


class IntentError(EngineError):
    """An order intent violated a schema invariant. Raised before any encoding — an
    intent is unencodable until it passes every check."""


class FeePolicyError(EngineError):
    """The execution fee fell below the buffered minimum or above the configured
    ceiling. Both bounds are refusals, not clamps."""


class CompileError(EngineError):
    """The multicall could not be assembled, or the msg.value identity failed. A compile-time refusal never reaches the wire."""


class AdminError(EngineError):
    """An admin send failed its closed-allowlist or invariant check."""


class SignerError(EngineError):
    """Key load or signing failed. Its message never carries key material."""


class JournalError(EngineError):
    """The write-ahead journal or its single-writer lock refused."""


class SubmitError(EngineError):
    """A broadcast could not proceed. The base for the halt conditions below."""


class NonceAuthorityViolation(SubmitError):
    """Chain is ahead of the journal — something else signed with this wallet.
    Single-writer is violated; halt for operator reconciliation, never adopt the
    chain's nonce. Also raised when an in-flight tx cannot be resolved."""


class PassError(SubmitError):
    """The send carried no valid GatePass/AdminPass, or it was stale or hash-mismatched. The pass is in the type signature; there is no bypass."""
