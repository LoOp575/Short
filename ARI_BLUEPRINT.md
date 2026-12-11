# ARI Blueprint: Anomaly & Reversal Intelligence

**Project:** Short  
**Branch:** `feature/ari-anomaly-reversal`  
**Status:** Architecture baseline, not production-ready  
**Primary market:** liquid crypto spot/perpetual markets  
**Primary decision timeframe:** 5-minute candles

## 1. Objective and strategy contract

ARI studies this exact setup:

1. Find a market whose current price is at least **3% above its rolling 24-hour low**.
2. Mark the first qualifying rebound as the event origin.
3. Analyze only market observations at or after that origin to determine whether the post-rebound move is:
   - `CONTINUE`: directional recovery remains healthy;
   - `SIDEWAYS`: compression/consolidation without sufficient distribution evidence;
   - `REVERSAL`: evidence that the recovery is failing and downside structure is taking control;
   - `MIXED`: conflicting or weak evidence;
   - `INSUFFICIENT_DATA`: not enough valid observations.
4. Detect abnormal volume, return, range, liquidity and flow behavior.
5. In a later, separate risk module, estimate research TP/SL levels and test them after fees, spread and slippage.

**Important:** the 3% is measured from the rolling 24-hour low, not the exchange's displayed 24-hour percentage change. A sideways label is not automatically bullish. A squeeze alone must not trigger a stop. ARI is a research and decision-support engine, not an execution bot.

## 2. Design principles

- Deterministic core: same input data and configuration produce the same output.
- No look-ahead: a candle may use only information available at its close; rolling 24h low must be computed as-of that timestamp.
- Separate data collection, features, classification, risk and execution.
- Every decision returns evidence, data-quality flags, configuration version and timestamps.
- Missing trade-side flow or order-book data lowers confidence; proxy data must never be silently presented as exchange-native flow.
- Thresholds are configuration, not hidden constants.
- No parameter tuning on the final holdout period.
- Preserve raw input snapshots for reproducibility.
- No live order placement in this repository's research phase.

## 3. Target architecture

```text
Exchange / Historical Files
          |
          v
[Market Data Adapters]
          |
          v
[Validation + Normalization] ----> [Data Quality Report]
          |
          v
[24h Low / Rebound Candidate Gate]
          |
          v
[Liquidity + Spread Eligibility Gate]
          |
          v
[Post-Rebound Event Segmenter]
          |
          v
[Feature Engine]
  |       |        |        |
  |       |        |        +-- volatility / ATR / range / wicks
  |       |        +----------- trade flow / CVD / order-book (optional)
  |       +-------------------- VWAP / volume / relative volume
  +---------------------------- ER / Variance Ratio / structure
          |
          v
[Regime & Anomaly Intelligence]
          |
          +---- CONTINUE
          +---- SIDEWAYS
          +---- REVERSAL
          +---- MIXED
          +---- INSUFFICIENT_DATA
          |
          v
[Research TP/SL & Position-Risk Model]  (later stage; separate module)
          |
          v
[Backtest / Walk-forward Evaluator]
          |
          v
[Reports, Metrics, Reproducible Decision Log]
```

## 4. Proposed repository layout

The current `ari_engine.py` remains the first working prototype until the modular replacement is implemented and tested. Do not delete or replace it in one jump.

```text
Short/
├── ari_engine.py                 # current compatibility prototype
├── ari_config.py                 # validated, versioned parameters
├── ari/
│   ├── __init__.py
│   ├── schemas.py                 # candle, market snapshot, signal contracts
│   ├── data/
│   │   ├── adapters.py            # exchange/file adapters
│   │   ├── normalize.py           # timestamp, symbol, OHLCV normalization
│   │   └── validation.py          # gaps, duplicates, impossible candles
│   ├── candidate/
│   │   ├── rolling_low.py         # rolling 24h low, as-of timestamp
│   │   └── eligibility.py         # rebound, liquidity, spread filters
│   ├── events/
│   │   └── rebound_segment.py     # origin and post-rebound window
│   ├── features/
│   │   ├── trend.py               # ER, structure, returns, VR
│   │   ├── volume.py              # RVOL, robust anomaly scores
│   │   ├── flow.py                # taker flow, CVD, proxy quality
│   │   ├── volatility.py          # ATR, range, wick metrics
│   │   └── liquidity.py           # spread, depth, imbalance (if available)
│   ├── intelligence/
│   │   ├── regime.py              # continuation / sideways / reversal
│   │   ├── anomaly.py             # abnormal event flags
│   │   └── evidence.py            # explainable evidence aggregation
│   ├── risk/
│   │   ├── tp_sl.py               # research-only TP/SL model
│   │   └── position.py            # risk sizing and invalidation rules
│   ├── backtest/
│   │   ├── engine.py              # chronological event simulation
│   │   ├── costs.py               # fees, spread and slippage
│   │   ├── walk_forward.py        # train/validation/test windows
│   │   └── metrics.py             # performance and calibration metrics
│   └── reporting/
│       └── decision_log.py        # reproducible output
├── tests/
│   ├── unit/
│   ├── property/
│   ├── integration/
│   ├── fixtures/
│   └── regression/
├── scripts/
│   ├── validate_data.py
│   └── run_backtest.py
├── README_ARI.md
├── ARI_BLUEPRINT.md
└── TEST_PLAN_ARI.md
```

## 5. Module contracts

### A. Market data and validation
Input normalized candle fields: symbol, timeframe, open_time, close_time, open, high, low, close, base_volume, quote_volume. Optional fields: taker_buy_base_volume, taker_buy_quote_volume, trade_count, best_bid, best_ask, bid/ask depth.

Validation must detect duplicate/out-of-order timestamps, missing intervals, zero/negative prices, high/low violations, negative volume, impossible taker-buy volume, timezone inconsistencies and stale snapshots. Invalid data is rejected or explicitly quarantined; it is not silently repaired.

### B. Candidate gate
Compute `rebound_pct = (current_price / rolling_24h_low_asof - 1) * 100`. Default minimum is 3.0%. The rolling low must use only the prior 288 five-minute bars (or an equivalent time-based window) available at the evaluation timestamp. Optional max rebound is configurable. Liquidity and spread filters are independent gates, not part of the rebound formula.

### C. Rebound event segmenter
Record event id, symbol, qualifying timestamp, low reference, price at trigger, rebound percentage and subsequent candle indices. Define event reset/expiry rules so repeated scans do not create duplicate independent events for every candle.

### D. Feature engine
Calculate features in independent modules with explicit lookback and warm-up requirements. Every feature reports value, source, sample count and validity. Use taker flow/CVD only when genuine exchange trade-side data exists; otherwise report a clearly named candle-pressure proxy.

### E. Intelligence layer
Return state, scores, evidence, anomaly flags, data-quality status and model/config version. Scores are heuristic until calibrated. Do not call them probabilities until reliability calibration is measured on untouched out-of-sample data. Sideways must be split in evaluation into healthy consolidation, distribution risk and unresolved compression.

### F. TP/SL research layer
Separate from regime classification. It may use ATR, recent structure, spread, expected fees, slippage and reward/risk constraints. A squeeze by itself is not a stop condition. Initial risk may not be widened by an adaptive stop; trailing logic may only hold or reduce risk. TP/SL parameters must be evaluated net of costs and with intrabar ambiguity handled conservatively.

### G. Backtest and reporting
Replay data chronologically, never use future bars, and model fees, spread, slippage, funding (for perpetuals) and realistic fill assumptions. Report per-symbol and aggregate results, trade/event counts, expectancy, profit factor, max drawdown, win rate, average win/loss, MAE/MFE, exposure, turnover and regime confusion matrix. Keep raw event records and configuration hashes.

## 6. State and output contract

Every evaluated event should expose:

- `event_id`, `symbol`, `timestamp`, `timeframe`
- `candidate`: rolling low, current price, rebound percentage, pass/fail
- `state`: CONTINUE / SIDEWAYS / REVERSAL / MIXED / INSUFFICIENT_DATA
- `scores`: named heuristic scores, explicitly not probabilities
- `evidence`: feature values and triggered conditions
- `anomalies`: typed flags with severity and observed value
- `data_quality`: missing fields, gaps, proxy usage, stale status
- `config_version`, `engine_version`, `input_hash`

No order instruction or guaranteed outcome is part of this contract.

## 7. Build sequence and gates

| Stage | Deliverable | Exit condition |
|---|---|---|
| 0. Architecture | this blueprint and test plan | contracts and acceptance criteria agreed |
| 1. Core correctness | schemas, validation, rolling-low gate | unit + property tests pass |
| 2. Event pipeline | rebound event segmentation | no duplicate/look-ahead events |
| 3. Features | trend, volume, flow, volatility, liquidity | fixtures and invariants pass |
| 4. Intelligence | anomaly + regime states | labeled scenario tests pass |
| 5. Historical evaluation | chronological backtest | costs and leakage checks pass |
| 6. Walk-forward | rolling train/validation/test | stable out-of-sample evidence |
| 7. TP/SL research | adaptive levels and stop logic | net-of-cost robustness gate |
| 8. Integration | scanner interface and report output | integration + regression suite pass |

Do not skip a gate. Do not merge to `main` merely because the code imports.

## 8. Known prototype issues to fix before trusting results

The current prototype is scaffolding, not validated alpha. At minimum:
- Its robust Z-score currently includes the latest observation in its reference window; anomaly baselines should use prior observations only.
- Its downside-impulse test compares a negative return with the Z-score of absolute returns using a negative threshold; this condition is logically inconsistent and must be corrected.
- Its Variance Ratio is an approximation and must be verified against a reference implementation or clearly renamed/documented.
- The flow output does not yet expose whether it came from taker data or candle-body proxy.
- The 24h candidate helper accepts a supplied low; rolling-low computation and as-of semantics still need their own tested module.
- No exchange data adapter, liquidity gate, event de-duplication, backtest, walk-forward test or TP/SL model exists yet.
- Existing unit tests have been written but have not yet been run in this branch.

## 9. Definition of done

ARI is considered research-complete only when:
1. All unit, property, integration and regression tests pass.
2. Synthetic labeled scenarios correctly distinguish healthy continuation, healthy sideways, distribution, confirmed reversal, data gaps and insufficient data.
3. No-look-ahead tests pass for rolling lows, features, event creation and backtest execution.
4. Historical walk-forward evaluation is reproducible from pinned data and config versions.
5. Results are reported net of realistic transaction costs and compared with simple baselines.
6. Performance is reported by symbol, market regime and time period, including failure cases.
7. TP/SL is tested separately from signal classification and does not widen initial risk.
8. Remaining limitations are documented before any live integration.
