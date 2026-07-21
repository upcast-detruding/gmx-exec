# Examples

Each example is runnable as-is — configuration comes from environment variables, never
from editing source. All of them except `03` are **keyless and broadcast nothing**.

| # | What it shows | Needs | Cost |
|---|---|---|---|
| [`01_plan_an_order.py`](01_plan_an_order.py) | Build + simulate long and short orders; market-token resolution | `GMX_ACCOUNT` | zero — nothing sent |
| [`02_read_positions_and_health.py`](02_read_positions_and_health.py) | Positions, balance, and the keeper's own liquidation margin | `GMX_ACCOUNT` | zero |
| [`03_open_and_close_live.py`](03_open_and_close_live.py) | **A real round trip** — open, hold, close, with typed confirmation before each send | a funded V3 keyfile | ~$0.50–0.60 all-in, real exposure while open |
| [`04_predict_decrease_outcomes.py`](04_predict_decrease_outcomes.py) | The decrease-outcome predictor, incl. the three fork-confirmed floor-breach fates | nothing — pure, offline | zero |
| [`05_watch_order_lifecycles.py`](05_watch_order_lifecycles.py) | Fold chain events into per-order terminal states with keeper reasons | `GMX_ACCOUNT` | zero |
| [`06_compose_the_layers.py`](06_compose_the_layers.py) | The low-level composition `Exchange` wraps: intent → fee → compile → simulate | `GMX_ACCOUNT` | zero |
| [`07_collateral_and_leverage.py`](07_collateral_and_leverage.py) | Leverage-sized opens; collateral deposits/withdrawals with the predictor guard | `GMX_ACCOUNT` | zero |

`GMX_RPC_URL` is optional everywhere (falls back to the public Arbitrum RPC, which is
slower and rate-limited). The failure-mode scenarios — cancelled legs, withdrawal
zeroing, oversize decreases, short lifecycles — live in [`tests/fork/`](../tests/fork/)
as executable proofs against a forked mainnet; run them with anvil rather than real funds.

None of these examples contain a strategy, and `03` deliberately keeps a human
confirmation in the loop: inspect-then-act is the intended workflow.
