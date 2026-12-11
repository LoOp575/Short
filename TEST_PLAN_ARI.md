# ARI-SAI v2 Test Plan: Rebound -> Sideways -> Anomaly Intelligence

**Purpose:** verify the staged strategy in `ARI_BLUEPRINT.md`. This plan supersedes generic-only regime testing. Tests must be executed and recorded before merge to `main`.

## 1. Required test layers

| Layer | What it proves | Required |
|---|---|---|
| Formula unit tests | each imported/adapted formula matches its definition | Yes |
| Data validation | corrupt, stale or incomplete inputs fail safely | Yes |
| Property / invariant | mathematical bounds and invariants hold | Yes |
| Event scenario | rebound -> sideways -> anomaly sequence is interpreted correctly | Yes |
| Integration | full data-to-event-to-state pipeline works | Yes |
| No-look-ahead | future data cannot alter past decisions | Yes |
| Regression | fixed historical cases do not silently change | Yes |
| Backtest | chronological behavior net of realistic costs | Yes |
| Walk-forward | results persist on unseen periods | Yes |

## 2. Rebound event tests

- Exactly +3.000% passes at a 3% threshold, within numeric tolerance.
- +2.999% fails; +3.001% passes.
- Rolling low uses only the trailing 24h data available at the evaluation timestamp.
- For complete 5m data, 24h corresponds to 288 candles.
- Missing intervals, duplicate candles and stale feeds are detected.
- A low leaving the 24h window is removed.
- Future lows appended after timestamp T do not change the candidate result at T.
- Repeated qualifying candles create one event, not a new event on every scan.
- Event reset, expiry and re-arm behavior are deterministic.
- Liquidity and spread filters are tested independently of the 3% formula.

## 3. Sideways gate tests

### Efficiency Ratio (CYT FP Live reference)

[
ER=\frac{|\sum r_i|}{\sum |r_i|}
]

- ER remains in [0, 1].
- Monotonic movement approaches 1.
- A flat or strongly oscillating path approaches 0.
- Zero denominator and insufficient history are handled explicitly.
- The event-conditioned 5m implementation is compared with the source formula.

### Variance Ratio (CYT FP Live reference)

[
VR_{blend}=0.65VR_{5m}+0.35VR_{1m}
]

- Test the native source implementation against a trusted reference.
- Test persistent, random-walk and mean-reverting synthetic paths.
- Do not calculate the blend if genuine 1m data is unavailable.
- Never synthesize 1m candles from 5m candles.
- If a 5m-only fallback exists, it must have its own name, configuration and tests.
- Validate the source's reference thresholds (ER <= 0.20, VR <= 0.86) on event-conditioned data before production use.

### Range and structure

- Narrow range and contracting ATR with intact support can qualify as sideways.
- One flat candle cannot qualify as confirmed sideways.
- Wide range or directional breakout cannot qualify as sideways.
- A support break with persistent downside structure blocks healthy-sideways classification.
- Candle overlap, wick ratios and VWAP distance have bounded/defined behavior.
- Minimum persistence and warm-up requirements are enforced.

## 4. Sideways anomaly formula tests

### CYT FP Live: multi-scale CVD

[
CVD_{imbalance}=\frac{\sum_i w_i(2TB_i-V_i)}{\sum_i w_iV_i},
\quad w_i=e^{-\lambda age_i}
]

- Positive taker delta indicates aggressive buy pressure; negative indicates aggressive sell pressure.
- Imbalance is bounded when denominator is valid.
- Age decay decreases with age for positive lambda.
- Time units and multi-horizon aggregation are fixed and tested.
- Missing native taker data never silently becomes native CVD.
- Proxy and native paths produce distinct source labels.

### CYT FP Live: absorption estimate

[
ExpectedMove=|CVD_{15m}|\times1.15\times\sigma_{15m}
]

[
Progress=Clamp\left(\frac{Direction\times Return_{15m}}{ExpectedMove},0,1\right)
]

[
Absorption=Strength\times(1-Progress)
]

- Strong buy flow + weak upside progress raises possible sell-absorption evidence.
- Strong sell flow + weak downside progress raises possible buy-absorption evidence.
- Strong directional progress reduces absorption estimate.
- Zero expected movement, missing volatility and invalid direction fail safely.
- Absorption is never treated as proof of hidden orders.
- Require persistence / independent price confirmation before state promotion.

### WhaleGlass Flow outlier

[
\Delta=2TB-V
]

[
Dominance=\frac{|\Delta|}{V}
]

Reference source signature:
[
Dominance\geq0.25
\quad\land\quad
|\Delta|\times Price\geq2.5\times Median(|\Delta|USD)
]

- Delta sign and dominance are correct for buy/sell pressure.
- Zero volume is handled explicitly.
- Median baseline uses prior observations only, never the current observation.
- Sparse baseline does not emit a confident outlier.
- Reference thresholds are configurable and evaluated per venue / symbol / event timeframe.

### WhaleGlass GateFlow sell-spike/reclaim

Reference source signature:
[
GrossSell_j\geq3\times Median(GrossSell_{96})
]
with oversold context such as (MFI(14)<30), then:
[
GrossBuy_k\geq0.6\times GrossSell_j
]
and close above spike close.

- Confirm exact source timeframe and meaning of the 96-sample window before porting.
- Spike without reclaim must not emit reclaim confirmation.
- Reclaim must occur after the sell spike.
- Later candles cannot be used to label the earlier timestamp.
- Treat as a specialized washout/reclaim signature, not general sideways logic.

### CYT Fokker-Planck V2 corroboration

- Exact source functions, parameters, units and guard conditions must be recorded before implementation.
- Test source parity on pinned fixtures.
- Missing inputs must reduce evidence / return unavailable, not fabricate a value.
- FP corroboration must not override invalid data or a failed event gate.

## 5. Required end-to-end scenario fixtures

Each fixture must contain deterministic timestamps, warm-up data, a rebound event and the post-rebound window.

1. `rebound_then_healthy_sideways`: +3% rebound, tight range, intact support, low adverse flow.
2. `rebound_then_accumulation_hypothesis`: sideways, aggressive sell pressure, weak downside progress, then reclaim/support.
3. `rebound_then_distribution_hypothesis`: sideways, aggressive buy pressure, weak upside progress, upper-wick rejection / VWAP weakness.
4. `rebound_then_abnormal_buy_flow`: flow dominance and USD delta exceed prior-only baseline.
5. `rebound_then_abnormal_sell_flow`: sell-side outlier with price impact context.
6. `sell_spike_then_reclaim`: GateFlow-like washout/reclaim sequence.
7. `sell_spike_no_reclaim`: no false buy-absorption confirmation.
8. `sideways_then_breakout_up`: range exit with price, volume and flow confirmation.
9. `sideways_then_breakdown`: support loss and confirmed bearish structure.
10. `high_volume_no_price_progress`: abnormal volume / absorption hypothesis, not automatic reversal.
11. `false_support_sweep_reclaim`: temporary breakdown then reclaim; avoid premature reversal.
12. `rebound_below_three_percent`: no event created.
13. `thin_liquidity_wide_spread`: candidate filtered or quality downgraded.
14. `missing_native_taker_data`: proxy disclosed; native CVD unavailable.
15. `missing_1m_data`: multi-scale VR unavailable; no fabricated blend.
16. `gap_stale_or_corrupt_feed`: invalid/insufficient state, never confident classification.
17. `rolling_low_expires`: rolling 24h low updates correctly.
18. `conflicting_flow_and_structure`: state remains unresolved / mixed evidence.

For each fixture, document expected primary state, expected anomaly flags, unavailable features and acceptable numeric tolerances. Do not tune against final holdout fixtures.

## 6. No-look-ahead tests

- At timestamp T, mutate all candles after T; every output at T remains byte-for-byte identical.
- Rolling low at T is unchanged when future lows are appended.
- Current candle is excluded from its own robust-Z / median anomaly baseline.
- Event creation timestamp is the first qualifying observation.
- Sideways state at T uses only candles closed by T.
- Absorption and GateFlow reclaim labels are emitted only after the required later evidence is observable.
- Backtest signal and fill timestamps respect actual data availability.
- Threshold fitting and normalization use training folds only.

## 7. Backtest and walk-forward protocol

- Split by time, never randomly shuffle candles.
- Use chronological train / validation / final holdout.
- Freeze parameters before each test fold.
- Include fees, spread, slippage and funding for perpetual markets.
- Compare against rebound-only, simple range-breakout and no-trade baselines.
- Report event count, state distribution, precision/recall where labels exist, expectancy, net return, profit factor, drawdown, MAE/MFE, holding time and cost contribution.
- Report per-symbol, venue and market-regime dispersion; include failure cases.
- Keep accumulation/distribution as hypotheses until labels and outcomes validate them.
- If sample count is too small, result is inconclusive, not a pass.
- Record dataset source, retrieval time, symbol universe, candle range, code commit, config hash and exact command.

## 8. Release gates

- No formula is marked implemented until its source, timeframe, units and adaptation are documented.
- No test is marked passed until it has actually run.
- No probability wording without calibration and reliability evaluation.
- No merge to `main` before unit, scenario, integration, no-look-ahead, backtest and walk-forward gates pass.
- No live execution as part of this research branch.
