"""Scan the working tree, and optionally git history, for identifying data.

Three tenets, from the project owner:

  1. no reference to the owner's wallet
  2. no personal information
  3. no private RPC endpoint or API key

Anything published — the tool, the forum post, a hosted page — must pass this.
Note that on-chain *balances* identify an address just as well as the address
does: a staked balance is public, so quoting an exact figure is equivalent to
naming the wallet. Express positions as ratios instead.

    python scripts/opsec_scan.py            # working tree
    python scripts/opsec_scan.py --history  # every commit, every blob

Exit code 1 if anything is found.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
ROOT = SCRIPT_DIR.parent  # overridden by --root

# Endpoints that embed an API key in the path or host.
KEYED_RPC = re.compile(
    r"https?://[\w.-]*\.?(?:alchemy\.com|infura\.io|quiknode\.pro|quicknode\.com|"
    r"blastapi\.io|chainstack\.com|ankr\.com/\w+/|drpc\.org)\S*",
    re.I,
)
# Any 0x-address. Contract addresses are fine; wallet addresses are not. We
# allow-list the protocol contracts we legitimately reference.
ADDRESS = re.compile(r"0x[0-9a-fA-F]{40}\b")
ADDRESS_PREFIX = re.compile(r"0x[0-9a-fA-F]{4,8}[….]{1,3}[0-9a-fA-F]{4}")
EMAIL = re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.]+\b")
PRIVATE_KEY = re.compile(r"\b(0x)?[0-9a-fA-F]{64}\b")

# Public GMX protocol contracts. Referencing these leaks nothing.
ALLOWED_ADDRESSES = {
    "0xfc5a1a6eb076a2c7ad06ed22c90d7e710e35ad0a",  # GMX (Arbitrum)
    "0x62edc0692bd897d2295872a9ffcac5425011c661",  # GMX (Avalanche)
    "0xf42ae1d54fd613c9bb14810b0588faaa09a426ca",  # esGMX
    "0x35247165119b69a40edd5304969560d0ef486921",  # bnGMX
    "0x908c4d94d34924765f1edc22a1dd098397c59dd4",  # stakedGmxTracker
    "0x4d268a7d4c16ceb5a606c173bd974984343fea13",  # bonusGmxTracker
    "0xd2d1162512f927a7e282ef43a362659e4f2a728f",  # feeGmxTracker
    "0x0755d33e45ed2b874c9ebf5b279023c8bd1e5e93",  # extendedGmxTracker
    "0x199070ddfd1cfb69173aa2f7e20906f26b363004",  # GmxVester
    "0x80a9ae39310abf666a87c743d6ebbd0e8c42158e",  # UniswapGmxEthPool
    "0x0c91a070f862666bbcce281346be45766d874d98",  # TraderJoeGmxAvaxPool
    "0x2bd10f8e93b3669b6d42e74eeedc65dd1b0a1342",  # stakedGmxTracker (Avalanche)
    "0xfd70de6b91282d8017aa4e741e9ae325cab992d8",  # gmx-synthetics DataStore
    "0x7eb417637a3e6d1c19e6d69158c47610b7a5d9b3",  # gmx-synthetics FeeHandler
    "0x43ce1d475e06c65dd879f4ec644b8e0e10ff2b6d",  # Keys.FEE_RECEIVER (buyback destination)
    "0x7f01614ca5198ec979b1aad1daf0de7e0a215bdf",  # gmx-synthetics Oracle
    "0xe1d5a068c5b75e0c7ea1a9fe8ea056f9356c6ffd",  # gmx-synthetics ChainlinkDataStreamProvider
    "0x38b8db61b724b51e42a88cb8ec564cd685a0f53b",  # gmx-synthetics ChainlinkPriceFeedProvider
    "0x1c3fa76e6e1088bce750f23a5bfcffa1efef6a41",  # gmx-synthetics ExchangeRouter
    "0x7452c558d45f8afc8c83dae62c3f8a5be19c71f6",  # gmx-synthetics Router (approval spender)
    "0x31ef83a530fde1b38ee9a18093a333d8bbbc40d5",  # gmx-synthetics OrderVault
    "0x63492b775e30a9e6b4b4761c12605eb9d071d5e9",  # gmx-synthetics OrderHandler
    "0x470fbc46bcc0f16532691df360a07d8bf5ee0789",  # gmx-synthetics Reader
    "0x3c3d99fd298f679dbc2cecd132b4ec4d0f5e6e72",  # gmx-synthetics RoleStore
    "0xa8af9b86fc47deade1bc66b12673706615e2b011",  # gmx-synthetics OracleStore
    "0x5d6b84086da6d4b0b6c0df7e02f8a6a039226530",  # gmx-synthetics GmOracleProvider
    # ReferralStorage per gmx-interface contracts.ts; lane E resolves and re-verifies
    # it on-chain at runtime (no deployments/ entry exists to pin it against).
    "0xe6fab3f0c7199b0d34d7fbe83394fc0e0d06e99d",
    "0x639fe6ab55c921f74e7fac1ee960c0b6293ba612",  # Chainlink ETH/USD aggregator (Arbitrum)
    "0x50834f3163758fcc1df9973b6e91f0f0f0434ad3",  # Chainlink USDC/USD aggregator (Arbitrum)
    "0xc36442b4a4522e871399cd717abdd847ab11fe88",  # Uniswap V3 NonfungiblePositionManager
    "0xc8ee91a54287db53897056e12d9819156d3822fb",  # gmx-synthetics EventEmitter
    "0x70d95587d40a2caf56bd97485ab3eec10bee6336",  # GMX market ETH/USD [WETH-USDC]
    "0x450bb6774dd8a756274e0ab4107953259d2ac541",  # GMX market ETH/USD [WETH-WETH]
    "0x82af49447d8a07e3bd95bd0d56f35241523fbab1",  # WETH (Arbitrum)
    "0xaf88d065e77c8cc2239327c5edb3a432268e5831",  # USDC (Arbitrum)
    # The GMX treasury, per gmx-interface src/domain/stats/treasury/useTreasury.ts
    "0x4bd1cdaab4254fc43ef6424653ca2375b4c94c0e",
    "0xc6378ddf536410c14666dc59bc92b5ebc0f2f79e",
    "0x0263ad94023a5df6d64f54bfef089f1fbf8a4ca0",
    "0xea8a734db4c7ea50c32b5db8a0cb811707e8ace3",
    "0xe1f7c5209938780625e354dc546e28397f6ce174",
    "0x68863dde14303bced249ca8ec6af85d4694dea6a",
    "0x0339740d92fb8baf73bab0e9eb9494bc0df1cafd",
    "0x2c247a44928d66041d9f7b11a69d7a84d25207ba",
    "0x0a2962120b11a4a36700c5de00d4980e58a2d1c0",
    "0xe57fe47902a35bc0d82c83e39610af546e1d18b9",
    "0x0000000000000000000000000000000000000000",  # zero address
    "0x0000000000000000000000000000000000000064",  # ArbSys precompile (Arbitrum, address 100)
}

# Public 64-hex constants. A private key and a keccak hash are indistinguishable to
# a regex, so each permitted hash is listed explicitly with its derivation. Never
# relax PRIVATE_KEY itself: that check is the one that matters most.
ALLOWED_HASHES = {
    # gmx-synthetics Keys.sol, keccak256(abi.encode(...)) - all publicly derivable.
    "27b063950f8f840ec54a6c89264fe84c340d2e36c5461ab6fdfb822573067108",  # FEE_RECEIVER
    "b9a123e841c2e2a9ae6e3f605be46e1b17662eb1590bfc0bd8001858bb411b64",  # withdrawable(GMX)
    "d3e5af97fbd55e60584cd04c8aa2a96eb0e81b10e6178fc41fed3239c3e84e98",  # batchAmount(GMX)
    "18c894c391181efbfb35ae67956508b7be98e2eb082023afcae4ed94c7f6d0ab",  # buybackGmxFactor(1)
    "493ac1d95c6487c680f3bf61423aed80575cf52d905f2a6d079f4eb5776c5de7",  # buybackGmxFactor(2)
    "2b88ca05099085c49a5b3a47bec5166e91b81ecf14c8e7defd75f6a0e89886df",  # positionFeeReceiverFactor
    "c5d2460186f7233c927e7db2dcc703c0e500b653ca82273b7bfad8045d85a470",  # keccak256("")
    "4e03657aea45a94fc7d47ba826c8d667c0d1e6e33a64a036ec44f58fa12d6c45",  # keccak256("abc")
    # DataStore storage keys recorded in test fixtures are permitted structurally, by
    # _fixture_key_hashes, not listed here -- there is one per market per accumulator.
    # EventEmitter eventNameHash = keccak256(bytes(name)) -- the *other* hashing scheme.
    "d7711de9bbcf6742f3644c5088104e3d8801f3e2732c153b19be5cffff228586",  # FundingFeeAmountPerSizeUpdated
    "1336d7b983bef888d52a7d383be4fb19e1d508ddcb665f140c2f4475666927fb",  # ClaimableFundingAmountPerSizeUpdated
    "ee37215cac2e30d52faa22ac5f257cc28b963bc20a6aaada17b5814ab489013e",  # CumulativeBorrowingFactorUpdated
    "41c7b30afab659d385f1996d0addfa6e647694862e72378d0b43773f556cbeb2",  # OraclePriceUpdate
}

# Identities permitted to author published commits. A real name or a personal
# email in commit metadata is displayed by GitHub on every single commit, and is
# not visible anywhere in the files themselves.
ALLOWED_AUTHORS = {
    "noreply@anthropic.com",
    "users.noreply.github.com",  # any GitHub-provided noreply address
}


SKIP_DIRS = {".git", "__pycache__", ".pytest_cache", ".idea", ".venv", "node_modules"}
# These two name the things they hunt for; scanning them is self-defeating.
SKIP_FILES = {"opsec_scan.py", "opsec_forbidden.txt", "opsec_forbidden.example.txt"}
# Gitignored OPERATOR STATE (desk/state: config, journal, oplog). It holds the operator's
# wallet address and position keys BY DESIGN and is never committed — the scanner protects
# what could be published, and the --history scan would catch it if it ever were committed.
# Matched as the consecutive pair so a future committed dir merely named "state" is NOT
# exempted.
SKIP_PATH_PAIRS = {("desk", "state")}


def _in_skipped_state_dir(parts: tuple[str, ...]) -> bool:
    return any(parts[i:i + 2] == pair for pair in SKIP_PATH_PAIRS
               for i in range(len(parts) - 1))


def _forbidden_literals() -> list[str]:
    """Extra strings to hunt for: the owner's address, distinctive balances.

    Kept in a gitignored file so the list itself never ships. One per line;
    blank lines and '#' comments ignored. Balances matter as much as addresses:
    an exact staked figure is public on-chain and identifies the wallet.
    """
    path = SCRIPT_DIR / "opsec_forbidden.txt"
    if not path.exists():
        return []
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            out.append(line)
    return out


FORBIDDEN = _forbidden_literals()


def _is_known_prefix(fragment: str) -> bool:
    """True if a truncated form like 0xfc5A1A6…ad0a refers to an allowed contract."""
    body = fragment[2:]
    parts = re.split(r"[….]{1,3}", body)
    if len(parts) != 2:
        return False
    head, tail = parts[0].lower(), parts[1].lower()
    return any(a[2:].startswith(head) and a.endswith(tail) for a in ALLOWED_ADDRESSES)


def _fixture_key_hashes(where: str, text: str) -> set[str]:
    """64-hex values stored as a `"key"` field of a test fixture are DataStore keys.

    Recording a market's storage keys is routine, and hand-adding each one to
    ALLOWED_HASHES would train the eye to wave through 64-hex strings -- the exact
    habit that check exists to prevent. So the exemption is narrow and structural: the
    file must live under a `fixtures` directory, parse as JSON, and the hash must appear
    as the value of a field literally named `key`. Anything else in the same file is
    still scanned. A private key stored under some other field name still fails.
    """
    normalised = where.replace("\\", "/")
    if not normalised.endswith(".json") or "fixtures/" not in normalised:
        return set()
    try:
        data = json.loads(text)
    except (ValueError, TypeError):
        return set()

    found: set[str] = set()

    def walk(node: object) -> None:
        if isinstance(node, dict):
            for k, v in node.items():
                if k == "key" and isinstance(v, str):
                    found.add(v.lower().removeprefix("0x"))
                else:
                    walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)

    walk(data)
    return found


def _pip_hash_digests(where: str, text: str) -> set[str]:
    """64-hex digests in a pip hash-locked requirements file are public artifact hashes.

    `pip install --require-hashes` pins every wheel and sdist as `--hash=sha256:<64hex>`.
    Those are SHA-256 digests of published packages, verifiable by anyone -- not secrets.
    The exemption is as narrow as the fixture one: the file must be named
    `requirements*.txt`, and the hash must appear as the value of a `sha256:` prefix. A
    bare 64-hex on its own line in the same file is still scanned.
    """
    normalised = where.replace("\\", "/")
    name = normalised.rsplit("/", 1)[-1]
    if not re.fullmatch(r"requirements.*\.txt", name):
        return set()
    return {m.lower() for m in re.findall(r"sha256:([0-9a-fA-F]{64})", text)}


def _check(text: str, where: str, path_hint: str | None = None) -> list[str]:
    """`path_hint` is the file's path when `where` is decorated (e.g. a git blob label)."""
    hits: list[str] = []
    for m in KEYED_RPC.finditer(text):
        hits.append(f"{where}: private RPC endpoint -> {m.group(0)[:60]}")
    for m in ADDRESS.finditer(text):
        if m.group(0).lower() not in ALLOWED_ADDRESSES:
            hits.append(f"{where}: unrecognised address -> {m.group(0)}")
    for m in ADDRESS_PREFIX.finditer(text):
        if not _is_known_prefix(m.group(0)):
            hits.append(f"{where}: truncated address -> {m.group(0)}")
    for m in EMAIL.finditer(text):
        # Same allow-list as commit identities: noreply addresses reveal nothing.
        if not any(m.group(0).endswith(a) for a in ALLOWED_AUTHORS):
            hits.append(f"{where}: email -> {m.group(0)}")
    permitted = (ALLOWED_HASHES | _fixture_key_hashes(path_hint or where, text)
                 | _pip_hash_digests(path_hint or where, text))
    for m in PRIVATE_KEY.finditer(text):
        if m.group(0).lower().removeprefix("0x") not in permitted:
            hits.append(f"{where}: 64-hex string (private key?) -> {m.group(0)[:12]}...")
    for literal in FORBIDDEN:
        if literal in text:
            hits.append(f"{where}: forbidden literal -> {literal[:24]}...")
    return hits


def scan_tree() -> list[str]:
    hits: list[str] = []
    for path in ROOT.rglob("*"):
        if not path.is_file() or path.name in SKIP_FILES:
            continue
        if any(part in SKIP_DIRS for part in path.parts) or _in_skipped_state_dir(path.parts):
            continue
        if path.suffix not in {".md", ".py", ".txt", ".json", ".toml", ".cfg", ".html", ".js", ""}:
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        hits += _check(text, str(path.relative_to(ROOT)))
    return hits


def _git(*args: str) -> str:
    """Run git and decode as UTF-8.

    Never use text=True here: on Windows that decodes with the locale codec and
    silently drops characters like the ellipsis in "0xBbCB...7D17", so a
    truncated address slips past the scan. Decode explicitly.
    """
    out = subprocess.run(["git", *args], cwd=ROOT, capture_output=True)
    return out.stdout.decode("utf-8", errors="replace")


def _check_identity(rev: str) -> list[str]:
    hits = []
    for field, label in (("%an <%ae>", "author"), ("%cn <%ce>", "committer")):
        ident = _git("log", "-1", f"--format={field}", rev).strip()
        email = ident.partition("<")[2].rstrip(">")
        if not any(email.endswith(a) for a in ALLOWED_AUTHORS):
            hits.append(f"commit {rev[:8]} {label} identity -> {ident}")
    return hits


def is_private_repo() -> bool:
    """A repo marked `.opsec-private` is never pushed anywhere public.

    Its commits legitimately carry the owner's git identity. Failing the scan on
    that every time would train the eye to ignore a red result, which is worse
    than not scanning. Identity findings are downgraded to warnings there, and
    remain hard failures anywhere else -- notably the public build.
    """
    return (ROOT / ".opsec-private").exists()


def scan_history() -> tuple[list[str], list[str]]:
    """(findings, warnings)."""
    hits: list[str] = []
    warnings: list[str] = []
    revs = _git("rev-list", "--all").split()
    if not revs:
        return ["(no git history)"], []

    private = is_private_repo()
    for rev in revs:
        hits += _check(_git("log", "-1", "--format=%B", rev), f"commit {rev[:8]} message")
        identity = _check_identity(rev)
        (warnings if private else hits).extend(identity)

    for line in _git("rev-list", "--objects", "--all").splitlines():
        parts = line.split(maxsplit=1)
        if len(parts) != 2:
            continue
        sha, name = parts
        if not name.endswith((".md", ".py", ".txt", ".json")) or "opsec_scan" in name:
            continue
        hits += _check(_git("cat-file", "-p", sha), f"blob {sha[:8]} ({name})", path_hint=name)
    return hits, warnings


def main() -> int:
    global ROOT
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--history", action="store_true", help="also scan every commit and blob")
    ap.add_argument("--root", help="directory to scan (default: this repo)")
    args = ap.parse_args()
    if args.root:
        ROOT = Path(args.root).resolve()

    hits = scan_tree()
    warnings: list[str] = []
    scope = "working tree"
    if args.history:
        found, warnings = scan_history()
        hits += found
        scope = "working tree + git history"

    for w in warnings:
        print(f"  warning (private repo, not published): {w}")

    if not hits:
        print(f"opsec scan clean ({scope}).")
        return 0

    print(f"opsec scan FAILED ({scope}): {len(hits)} finding(s)\n", file=sys.stderr)
    for h in dict.fromkeys(hits):  # dedupe, keep order
        print(f"  {h}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
