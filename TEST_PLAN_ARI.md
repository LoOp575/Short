# ARI Test Plan and Final Acceptance Checklist

**Purpose:** define the complete test campaign before implementing the remaining ARI modules. Tests must be run and results recorded before merge to `main`.

## 1. Test layers

| Layer | What it proves | Required |
|---|---|---|
| Unit | each formula and boundary condition works | Yes |
| Property / invariant | mathematical and data invariants hold over many inputs | Yes |
| Scenario / fixture | known market shapes produce explainable expected behavior | Yes |
| Integration | data -> candidate -> event -> features -> state pipeline works | Yes |
| No-look-ahead | no future observation leaks into a decision | Yes |
| Regression | prior fixed cases do not silently change | Yes |
| Historical backtest | chronological behavior under realistic costs | Yes |
| Walk-forward | performance survives unseen periods | Yes |
| Stress / fault | missing, corrupt, stale and extreme data fail safely | Yes |

## 2. Unit test matrix

### Data validation
- Valid chronological OHLCV is accepted.
- Duplicate, reversed and missing timestamps are detected.
- Negative volume, non-positive prices, high below low, open/close outside high-low and impossible taker-buy volume are rejected or flagged according to the schema.
- NaN, infinity, null and numeric strings have explicit handling.
- A stale last candle is never treated as current.

### Candidate gate and rolling low
- Exactly +3.000% passes at a 3% threshold, subject to floating-point tolerance.
- +2.999% fails; +3.001% passes.
- Price equal to rolling low returns 0%; below the low is handled explicitly.
- Invalid or zero price/low fails safely.
- The low is calculated from the trailing 24h window available at the timestamp, not a future 24h low.
- A low leaving the rolling window is removed.
- Missing bars do not silently extend the time window.
- Optional maximum rebound and liquidity/spread gates are independently tested.

### Features
- ER is bounded [0, 1]; monotonic returns approach 1; flat path returns 0.
- Robust Z-score is finite for flat, sparse and outlier-heavy samples.
- Current observation is excluded from its own anomaly baseline.
- ATR is non-negative and responds to range expansion.
- VWAP is volume-weighted; zero-volume behavior is explicit.
- Flow imbalance is bounded [-1, 1]; taker data and proxy paths are distinguishable.
- Variance Ratio is checked against a trusted reference and synthetic random-walk / persistent / mean-reverting data.
- Wick ratios are bounded [0, 1] and do not divide by zero.

### Intelligence
- Strong higher-high/higher-low recovery with supportive flow can classify as continuation.
- Narrow compression with intact structure and no distribution evidence can classify as sideways.
- High sell pressure, VWAP loss and bearish structure can classify as reversal.
- Large upper-wick rejection with abnormal sell volume raises reversal evidence.
- Conflicting features classify as mixed rather than forcing a directional label.
- Insufficient history returns INSUFFICIENT_DATA.
- Anomaly flags do not automatically imply reversal.

### Risk layer (later stage)
- Initial stop distance is positive and bounded by configured max risk.
- Adaptive stop never widens initial risk.
- Squeeze alone does not trigger stop.
- Fees, spread and slippage reduce net reward and are included in TP/SL evaluation.
- Gap-through-stop and ambiguous intrabar TP/SL ordering use conservative fill assumptions.
- No output is presented as guaranteed or as a calibrated probability without calibration evidence.

## 3. Scenario fixture matrix

Create deterministic, timestamped fixtures with at least 100 warm-up candles plus the event window where required:

1. `healthy_rebound_continuation`: rebound >=3%, higher lows, positive taker flow, expanding but orderly volume.
2. `healthy_sideways_compression`: rebound >=3%, tight range, stable support, no persistent sell-flow deterioration.
3. `distribution_after_rebound`: price stalls, sell flow rises, upper wicks and negative CVD appear.
4. `confirmed_bearish_reversal`: VWAP loss plus lower-high/lower-low and downside impulse.
5. `false_breakdown_recovery`: temporary support sweep followed by reclaim; avoid premature confirmed reversal.
6. `volume_spike_no_price_progress`: abnormal volume with low directional progress.
7. `thin_liquidity_noise`: wide spread / low quote volume; candidate must be filtered or confidence reduced.
8. `missing_taker_flow`: proxy source must be clearly disclosed.
9. `gap_and_stale_feed`: output must be invalid/insufficient, not a confident signal.
10. `extreme_candle`: anomaly detected without crashing or overflowing.
11. `rebound_below_three_percent`: candidate rejected.
12. `rolling_low_expires`: old low rolls out after 24 hours and rebound is recalculated correctly.

Expected state labels and acceptable score ranges must be documented with each fixture. Do not tune thresholds on the final holdout fixtures.

## 4. No-look-ahead and leakage tests

- At timestamp T, mutate all candles after T; output at T must remain byte-for-byte identical.
- Rolling 24h low at T must not change when future lows are appended.
- Feature windows end at or before T.
- Event origin is the first eligible observation at or before T, not a future trigger.
- Backtest orders/fills occur only after signal availability.
- Normalization, imputation and threshold fitting use training data only.
- Test/holdout labels never influence feature selection or parameter tuning.

## 5. Integration tests

- Valid raw fixture passes adapter -> normalization -> validation -> rolling low -> candidate gate.
- Candidate pass creates exactly one event for a rebound episode.
- Event segmenter supplies only post-trigger candles to the intelligence layer.
- Missing optional data is reflected in data_quality.
- Invalid required data blocks downstream classification.
- Output schema is stable and serializable.
- Same pinned input + config produces same output hash.
- A scanner batch with mixed valid/invalid symbols isolates failures per symbol.

## 6. Backtest and walk-forward protocol

- Split by time, never randomly shuffle candle rows.
- Use chronological train / validation / final holdout periods.
- Apply rolling or anchored walk-forward folds; freeze parameters before each test fold.
- Include maker/taker fees as applicable, spread, slippage, funding for perpetuals, and conservative fill rules.
- Compare against baselines: buy-and-hold over event horizon, simple rebound-only entry, and a no-trade baseline.
- Report event count, win rate, expectancy, profit factor, max drawdown, average win/loss, MAE, MFE, turnover, exposure, net return and per-regime confusion matrix.
- Report per-symbol and per-market-regime dispersion; do not hide failed symbols.
- Bootstrap confidence intervals where sample size permits.
- Require a minimum sample size to be set before running the final evaluation; if not met, mark results inconclusive rather than passing.
- Record dataset source, retrieval time, symbol universe, candle range, code commit, config hash and test command.

## 7. Release gates

A stage passes only if:
- All tests in its layer pass.
- No unresolved critical data-integrity or look-ahead defect remains.
- Failures and skipped tests are listed explicitly.
- Backtest results include costs and baselines.
- Walk-forward performance is not dependent on one symbol or one short market window.
- The final holdout is evaluated once after parameters are frozen.
- No claim of profitability is made from in-sample performance alone.

## 8. Final run commands (after test harness is implemented)

```bash
python -m unittest discover -s tests/unit -v
python -m unittest discover -s tests/property -v
python -m unittest discover -s tests/integration -v
python -m unittest discover -s tests/regression -v
python scripts/validate_data.py --input DATASET_PATH
python scripts/run_backtest.py --config ari_config.py --input DATASET_PATH --walk-forward
```

The commands above define the target test interface; some commands will not run until their modules and scripts are implemented. Do not report them as passing before execution.
