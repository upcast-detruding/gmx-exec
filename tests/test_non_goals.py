"""Non-goals are enforced, not trusted. These run from commit one and prevent drift:
dependency creep, hardcoded secrets, a second send path, the chain layer imported outside
its seam. Most are text/AST walks over the source; a violation is a policy breach, not a
runtime error.
"""

import ast
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PKG = ROOT / "gmxexec"
CHAIN = PKG / "chain"
CORE = PKG / "core"


def _py_sources():
    return sorted(PKG.rglob("*.py"))


def test_the_package_has_sources_to_check():
    assert _py_sources(), "no modules found; these tests would pass vacuously"


def test_deps_are_exactly_the_three_pins():
    lines = [ln.strip() for ln in (ROOT / "requirements.in").read_text(encoding="utf-8").splitlines()]
    pins = [ln for ln in lines if ln and not ln.startswith("#")]
    assert set(pins) == {"eth-account==0.13.7", "coincurve==21.0.0", "eth-abi==5.2.0"}, pins


def test_no_web3py_anywhere():
    for path in _py_sources():
        text = path.read_text(encoding="utf-8")
        assert "import web3" not in text and "from web3" not in text, f"{path.name} imports web3"


def test_hex_literals_are_confined():
    """64-hex is barred everywhere (a keccak hash and a private key are indistinguishable
    to a regex); a 40-hex address may appear only in gmxexec/addresses.py — plus the
    vendored chain layer, whose two protocol constants (DataStore, EventEmitter) are its
    own self-contained stratum (importing upward would invert the layering)."""
    key_pat = re.compile(r"\b(?:0x)?[0-9a-fA-F]{64}\b")
    addr_pat = re.compile(r"\b0x[0-9a-fA-F]{40}\b")
    for path in _py_sources():
        text = path.read_text(encoding="utf-8")
        for m in key_pat.finditer(text):
            raise AssertionError(f"{path.name}: 64-hex literal (private key?) {m.group(0)[:12]}...")
        if path.name != "addresses.py" and CHAIN not in path.parents:
            for m in addr_pat.finditer(text):
                raise AssertionError(f"{path.name}: 40-hex address outside addresses.py: {m.group(0)}")


def test_no_send_capable_rpc_outside_core():
    """`eth_sendRawTransaction` lives in core/submit.py alone — one send path, ever."""
    for path in _py_sources():
        if CORE in path.parents:
            continue
        assert "eth_sendRawTransaction" not in path.read_text(encoding="utf-8"), path.name


def test_opsec_scan_clean():
    scan = ROOT / "scripts" / "opsec_scan.py"
    out = subprocess.run([sys.executable, str(scan), "--root", str(ROOT)], capture_output=True, text=True)
    assert out.returncode == 0, out.stdout + out.stderr


def _code_line_count(text: str) -> int:
    """Non-blank, non-comment, non-docstring source lines (a budget proxy)."""
    count, in_triple = 0, None
    for raw in text.splitlines():
        line = raw.strip()
        if in_triple:
            if in_triple in line:
                in_triple = None
            continue
        if not line or line.startswith("#"):
            continue
        opened = False
        for q in ('"""', "'''"):
            if line.startswith(q):
                if q not in line[3:]:
                    in_triple = q
                opened = True
                break
        if opened:
            continue
        count += 1
    return count


def test_core_line_budget():
    """The signing core is three modules within a hard 450-line budget. Small enough to
    audit in one sitting is the point; raising it is an amendment, not a refactor."""
    total = sum(_code_line_count(p.read_text(encoding="utf-8")) for p in sorted(CORE.glob("*.py")))
    assert total <= 450, f"core is {total} source lines, over the 450 budget"


def _constructs(path: Path, name: str) -> bool:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    return any(isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == name
               for n in ast.walk(tree))


def test_gatepass_minted_only_by_simgate():
    for path in _py_sources():
        if path.name != "simgate.py":
            assert not _constructs(path, "GatePass"), f"{path.name} constructs GatePass"


def test_adminpass_minted_only_by_admin():
    for path in _py_sources():
        if path.name != "admin.py":
            assert not _constructs(path, "AdminPass"), f"{path.name} constructs AdminPass"


def test_scale_literals_confined_to_units():
    """The GMX scale literals (10**30, 1e30, 10**15) live in units.py and nowhere else —
    conversion happens at the edge, never inline."""
    patterns = ("10**30", "1e30", "10**15", "10 ** 30", "10 ** 15")
    for path in _py_sources():
        if path.name == "units.py" or CHAIN in path.parents:
            continue
        text = path.read_text(encoding="utf-8")
        for pat in patterns:
            assert pat not in text, f"{path.name} uses scale literal {pat!r} outside units.py"


def _imports_chain(path: Path) -> bool:
    """True if the module imports gmxexec.chain — an AST check, so docstring prose that
    merely mentions the chain layer does not count."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            if any(a.name.startswith("gmxexec.chain") for a in node.names):
                return True
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            if module.startswith("gmxexec.chain") or (node.level == 1 and module.split(".")[0] == "chain"):
                return True
    return False


def test_chain_import_confined_to_the_seam():
    """The chain layer is imported by gmxexec/feeds.py and nowhere else — every other
    module reads the chain through the feeds facade, so the read surface is one file wide."""
    for path in _py_sources():
        if CHAIN in path.parents or path.name == "feeds.py":
            continue
        assert not _imports_chain(path), f"{path.name} imports the chain layer outside the seam"
    assert _imports_chain(PKG / "feeds.py"), "the seam must exist"


def test_no_referral_parameter_anywhere():
    """referralCode is pinned to zero and has no parameter in any code path — a deliberate
    product line: this library carries no referral economics. Scans argument names, so the
    ReferralStorage read helpers (function/constant names, not params) are unaffected."""
    for path in _py_sources():
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                args = [*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs]
                for a in args:
                    assert "referral" not in a.arg.lower(), f"{path.name}:{node.name}({a.arg})"


def test_only_read_only_rpc_methods_outside_core():
    """Every eth_* method named outside core is read-only. eth_sendRawTransaction is
    guarded separately to core/submit.py (test_no_send_capable_rpc_outside_core)."""
    allowed = {
        "eth_call", "eth_getCode", "eth_getBalance", "eth_blockNumber", "eth_getBlockByNumber",
        "eth_getLogs", "eth_getTransactionByHash", "eth_getTransactionCount",
        "eth_getTransactionReceipt", "eth_chainId", "eth_gasPrice", "eth_maxPriorityFeePerGas",
        "eth_feeHistory",
    }
    found: set[str] = set()
    for path in _py_sources():
        if CORE in path.parents:
            continue
        found |= set(re.findall(r'"(eth_[A-Za-z]+)"', path.read_text(encoding="utf-8")))
    assert found <= allowed, f"unexpected RPC methods outside core: {found - allowed}"
