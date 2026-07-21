"""The examples must not rot: every file compiles, and the pure one runs offline. The
network examples are exercised by running them live (documented in examples/README.md);
here we pin their syntax and their refusal to run unconfigured."""

import os
import py_compile
import subprocess
import sys
from pathlib import Path

EXAMPLES = Path(__file__).resolve().parent.parent / "examples"
ROOT = EXAMPLES.parent


def _env(**overrides):
    """Subprocess env with the repo root importable, so the smoke test works both from a
    checkout (no install) and an installed package."""
    env = {k: v for k, v in os.environ.items()}
    env["PYTHONPATH"] = str(ROOT) + os.pathsep + env.get("PYTHONPATH", "")
    for k, v in overrides.items():
        if v is None:
            env.pop(k, None)
        else:
            env[k] = v
    return env


def test_every_example_compiles():
    files = sorted(EXAMPLES.glob("*.py"))
    assert len(files) >= 6, "examples went missing"
    for f in files:
        py_compile.compile(str(f), doraise=True)


def test_pure_predictor_example_runs_offline():
    out = subprocess.run([sys.executable, str(EXAMPLES / "04_predict_decrease_outcomes.py")],
                        capture_output=True, text=True, timeout=60, env=_env())
    assert out.returncode == 0, out.stderr
    assert "WITHDRAWAL_ZEROED" in out.stdout and "OVERSIZE_REVERT" in out.stdout


def test_examples_refuse_to_run_unconfigured():
    """Without GMX_ACCOUNT the keyless examples exit with a clear message instead of a
    traceback — copy-paste must fail helpfully."""
    env = _env(GMX_ACCOUNT=None, GMX_EXAMPLE_KEYFILE=None)
    for name in ("01_plan_an_order.py", "03_open_and_close_live.py"):
        out = subprocess.run([sys.executable, str(EXAMPLES / name)],
                            capture_output=True, text=True, timeout=60, env=env)
        assert out.returncode == 1, f"{name}: expected a clean refusal"
        assert "set GMX_" in out.stderr, f"{name}: unhelpful refusal: {out.stderr[:120]}"
