"""The decrease-outcome predictor — pure function, no network, no key, run it anywhere.

    python examples/04_predict_decrease_outcomes.py

Before emitting a decrease, model which of the contract's outcomes it will produce, so
your code can refuse an order whose real effect differs from what you intended. Three of
these behaviours are subtle enough that they were confirmed against a forked mainnet — a
floor breach has three different fates depending on the order's shape:

  * size decrease + breaching withdrawal  -> withdrawal ZEROED, the size cut proceeds
  * pure withdrawal (size 0) breaching    -> the whole order CANCELS, position untouched
  * full close                            -> everything returned

"""

from gmxexec.predict import DecreaseOutcome, predict_decrease
from gmxexec.units import FLOAT_PRECISION as USD

# live-read these in real code (DataStore); typical mainnet values shown here
MINIMUMS = dict(min_position_size_usd=1 * USD, min_collateral_usd=1 * USD,
                min_collateral_factor=USD // 100)   # 0.01 => a 100x leverage ceiling

CASES = [
    ("halve a $1000 position, withdraw nothing",
     dict(size_usd=1000 * USD, collateral_usd=200 * USD, size_delta_usd=500 * USD,
          withdrawal_usd=0, is_market=True)),
    ("close it exactly",
     dict(size_usd=1000 * USD, collateral_usd=200 * USD, size_delta_usd=1000 * USD,
          withdrawal_usd=0, is_market=True)),
    ("ask for 2x the position size (market order)",
     dict(size_usd=1000 * USD, collateral_usd=200 * USD, size_delta_usd=2000 * USD,
          withdrawal_usd=0, is_market=True)),
    ("the same oversize as a limit order",
     dict(size_usd=1000 * USD, collateral_usd=200 * USD, size_delta_usd=2000 * USD,
          withdrawal_usd=0, is_market=False)),
    ("withdraw ALL collateral on a small decrease (fork-confirmed: NOT a close!)",
     dict(size_usd=1000 * USD, collateral_usd=200 * USD, size_delta_usd=10 * USD,
          withdrawal_usd=200 * USD, is_market=True)),
    ("under-collateralised even with the withdrawal zeroed",
     dict(size_usd=10000 * USD, collateral_usd=50 * USD, size_delta_usd=100 * USD,
          withdrawal_usd=0, is_market=True)),
    ("a clean PURE withdrawal (size 0) above the floor",
     dict(size_usd=1000 * USD, collateral_usd=200 * USD, size_delta_usd=0,
          withdrawal_usd=50 * USD, is_market=True)),
    ("the same pure withdrawal, breaching the floor (fork-confirmed: CANCELS!)",
     dict(size_usd=1000 * USD, collateral_usd=200 * USD, size_delta_usd=0,
          withdrawal_usd=195 * USD, is_market=True)),
]

for label, case in CASES:
    outcome = predict_decrease(**case, **MINIMUMS)
    print(f"{outcome.name:18s} <- {label}")

# your pre-flight check is one comparison:
intended = DecreaseOutcome.PARTIAL
actual = predict_decrease(size_usd=1000 * USD, collateral_usd=200 * USD, size_delta_usd=10 * USD,
                          withdrawal_usd=200 * USD, is_market=True, **MINIMUMS)
print(f"\nblock the send when predicted != intended: {actual is not intended} "
      f"({actual.name} != {intended.name})")
