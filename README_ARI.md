# Short: ARI-SAI v2 (Rebound -> Sideways -> Anomaly Intelligence)

ARI-SAI v2 is an event-driven crypto market research engine. Its primary job is **not** to issue a generic buy/sell label. It finds a rebound from the rolling 24-hour low, waits for possible sideways consolidation, and then searches inside that consolidation for abnormal market behavior.

## Authoritative strategy flow

1. Detect price at least **3% above its rolling 24-hour low**:
   `rebound_pct = (price / rolling_24h_low_asof - 1) * 100`.
2. Create one event at the first qualifying timestamp.
3. Detect whether the post-rebound price forms a genuine sideways range using Efficiency Ratio (ER), Variance Ratio (VR), range/ATR compression and market structure.
4. Scan the sideways range for abnormal volume, taker pressure, multi-scale CVD, absorption hypotheses, VWAP behavior and sell-spike/reclaim patterns.
5. Freeze the first confirmed post-rebound sideways range and monitor only later closed candles for range breaks, failed breaks and structural reversals.
6. Interpret evidence as one of:
   `HEALTHY_SIDEWAYS`, `POSSIBLE_ACCUMULATION`, `POSSIBLE_DISTRIBUTION`, `ABNORMAL_VOLUME_OR_FLOW`, `MIXED_UNCERTAIN`, or `UNRESOLVED`; post-sideways states are emitted by the separate monitor.
7. Track subsequent outcomes and evaluate chronologically with fees, spread and slippage.

A +3% rebound is a **candidate event**, not an entry signal. Absorption is a hypothesis, not proof of hidden orders. No live order execution is part of this research stage.

## Formula sources from our repositories

| Repository / file | Role |
|---|---|
| [CYT fp_live.py](https://github.com/LoOp575/cyt/blob/HEAD/backend/fp_live.py) | ER, multi-scale VR, multi-scale CVD and passive-absorption estimate |
| [CYT fokker_planck_v2.py](https://github.com/LoOp575/cyt/blob/HEAD/backend/fokker_planck_v2.py) | Secondary flow/absorption corroboration, pending exact function audit |
| [CYT screening_v2.py](https://github.com/LoOp575/cyt/blob/HEAD/backend/screening_v2.py) | Organic volume growth, acceleration, taker-buy share, flow stability, RVOL and VWAP context |
| [WhaleGlass flow.ts](https://github.com/LoOp575/whaleglass/blob/HEAD/src/lib/market/flow.ts) | Taker delta, dominance and abnormal aggressive-flow signature |
| [WhaleGlass gateflow.ts](https://github.com/LoOp575/whaleglass/blob/HEAD/src/lib/market/gateflow.ts) | Specialized sell-spike/reclaim signature |
| [GT](https://github.com/LoOp575/gt) | Optional later liquidity / liquidation-risk overlay; README formulas are not treated as verified implementation |
| [Quant](https://github.com/LoOp575/Quant) | Backtest comparison, evaluation and walk-forward orchestration, not a duplicate signal source |

Original formula semantics and timeframe assumptions must be retained in the implementation notes. Thresholds from other repos are starting references, not automatically validated 5m thresholds. Do not sum raw scores from different engines.

## Implemented foundation (incremental)

- `ari_engine.py`: pure-Python engine with timestamp-aware 24h rebound gate, full-window coverage checks, prior-only robust baselines and rebound-conditioned 5m sideways detector.
- `ari_anomaly.py`: CYT/WhaleGlass-sourced 5m anomaly engine for CVD, taker-flow outliers, possible absorption, VWAP and RVOL.
- `index.py`: FastAPI entrypoint for Vercel.
- `test_ari_engine.py` and `test_api.py`: engine and HTTP integration tests.
- `.github/workflows/ari-tests.yml`: runs the test suite on pushes and pull requests to `main`.
- `requirements.txt`, `.python-version`, `vercel.json`: Vercel Python deployment configuration.
- `ARI_BLUEPRINT.md`: authoritative strategy, formula mapping, data contract and implementation stages.
- `TEST_PLAN_ARI.md`: staged test and acceptance plan.

### API endpoints

| Method | Endpoint | Purpose |
|---|---|---|
| GET | `/api/health` | Service and engine health |
| GET | `/api/market/scan?limit=20` | Automatic Binance Spot USDT market scanner with post-sideways monitoring (1-30 candidates) |
| POST | `/api/rebound` | Rolling 24h low rebound gate |
| POST | `/api/sideways` | Rebound gate followed by 5m sideways confirmation |
| POST | `/api/anomaly` | 5m CVD, taker-flow anomaly, absorption hypothesis, VWAP and RVOL (feature endpoint) |
| POST | `/api/scan` | Rebound -> sideways -> anomaly -> behavior plus post-sideways monitor |
| POST | `/api/analyze` | Legacy supporting classifier |

POST endpoints accept JSON with a `candles` array. The rebound and sideways endpoints require timestamped 5m candles in Unix milliseconds, strictly chronological, with full 24h coverage and no missing 5m interval. `/api/sideways` returns `WAITING_FOR_REBOUND`, `REBOUND_ACTIVE`, or `SIDEWAYS_CONFIRMED`.

### Sideways reference thresholds

- ER(12) <= 0.20.
- 5m-only VR(q=4) <= 0.86, provisional reference.
- Latest 12-bar range / median prior 12-bar range <= 0.80.
- The 1m leg of CYT multi-scale VR is not fabricated or used in this stage. These thresholds still require event-conditioned historical calibration.

The anomaly endpoint requires at least 30 chronologically ordered closed 5m OHLCV candles with genuine `taker_buy_volume` (or `takerBuyBase`). Optional `quote_volume` (or `quoteVolume`) is used for quote-volume context; if absent, quote volume is estimated as base volume × close and marked by the engine's input convention. It does not infer native CVD from candle bodies.

The research endpoints remain stateless and accept caller-supplied candles. The automatic dashboard scanner fetches public Binance Spot 24h tickers and native closed 5m/15m klines server-side. It ranks the eligible USDT spot universe by proximity to the 3% rebound threshold using ticker low-price data as a discovery hint, then recalculates the actual rolling low and event from native 5m candles. Ticker low-price is not accepted as the final rebound proof. It requires no API key and does not execute trades. The browser dashboard starts a scan on load and can refresh every 60 seconds.

## Important data rules

- Use timestamp-aware rolling 24h low, with no future data.
- For a complete 5m series, 24h is 288 candles, but missing intervals must be detected rather than silently ignored.
- Prefer genuine exchange taker-buy volume and trade-side data.
- If using candle-body pressure, label it as a proxy, never native CVD.
- Do not fabricate 1m candles from 5m candles.
- Anomaly baselines must exclude the current observation.
- Only closed candles are used for confirmed event states unless a feature explicitly supports partial-candle streaming.

## Run the current tests

```bash
python -m unittest -v
```

The CI suite now includes engine and HTTP integration tests for rebound, sideways and anomaly features. The latest CI run must be checked against the newest `main` commit before claiming a passing count. These tests validate deterministic behavior, not live market-data quality, strategy profitability, or calibrated signal accuracy. External HTTP smoke checks and historical/walk-forward validation remain separate acceptance gates.


## GateFlow 15m confirmation

The WhaleGlass GateFlow port is implemented separately in `ari_gateflow.py`.
It accepts **native, contiguous, closed 15m candles** and requires genuine
taker-buy base volume. It does not resample the 5m ARI stream or infer taker
flow from candle direction.

- `POST /api/gateflow`: standalone deterministic GateFlow evaluation.
- `POST /api/scan`: after the 5m rebound/sideways gate passes, optionally
  evaluates GateFlow when a separate `candles_15m` array is supplied.
- Optional `onboard_ts_ms` activates the 10-day listing-age guard.
- Optional `vol24_usd` supplies authoritative 24h quote volume; otherwise
  the engine uses the source-compatible sum of the latest 96 15m quote volumes
  through the sell-spike candle.
- No signal is emitted when history, taker data, or required conditions are
  missing. This is research output only; no market-data fetching or trading.

Source snapshot: WhaleGlass `src/lib/market/gateflow.ts`,
commit `0a247bbceb27921bc81423185e3c056edcc78b84`.


## Automatic market scanner

The dashboard at `/` is an automatic scanner, not a manual candle-entry form.

- `GET /api/market/scan?limit=20` retrieves the eligible Binance Spot USDT ticker universe, ranks symbols by proximity to a 3% rebound from the exchange 24h low, and downloads 576 closed native 5m candles per selected symbol (48h history).
- The rebound/sideways engine identifies the latest closed rebound crossing in the most recent 24h. The sideways window and compression baseline are event-conditioned: post-rebound candles are tested, while the pre-event range is used only as the volatility baseline. Only confirmed sideways pairs advance to CYT/WhaleGlass anomaly analysis and a separate native 15m GateFlow request.
- The dashboard displays market change, quote volume, rebound distance, sideways state, anomaly classification, GateFlow tier and raw per-symbol evidence.
- The UI performs a scan immediately on load and refreshes every 60 seconds while Auto refresh is enabled.
- The default scan limit is 20 symbols; the dashboard can request 10 or 30. Symbols are selected from the eligible USDT spot ticker universe by distance to the 3% rebound threshold, with 24h quote volume as a tie-breaker. The scan remains bounded and does not download candles for every listed pair.
- Market data is public Binance Spot REST data. API availability, rate limits, network latency and Vercel function duration can affect scan completion. No API key, account connection, user data storage or order execution is used.
- Only completed candles are analyzed. The current open candle is discarded; GateFlow is requested only after 5m sideways confirmation.


## Event anchoring update

The 5m candle interval is a **measurement resolution**, not a 5-minute trading horizon. A closed candle must first confirm the 3% rebound crossing. Only candles after that event are eligible for the sideways measurements. The scanner requests 48h of closed 5m history so it can reconstruct the rolling 24h low and locate a rebound event that began earlier than the most recent hour. The range-compression baseline is taken from the pre-event window so the post-rebound consolidation cannot contaminate its own reference distribution.

This update does not add persistent event storage, future outcome tracking, a calibrated behavior classifier, backtesting, or TP/SL execution. Those remain separate implementation stages.


## Event-conditioned anomaly windows (implementation update)

- The rebound candle itself is excluded from post-rebound 5m anomaly analysis. Only candles closing strictly after the confirmed rebound close are eligible.
- Anomaly analysis waits for at least 30 post-event closed 5m candles. It never fills a short event window with pre-rebound candles.
- GateFlow uses native 15m candles whose open time is at or after the rebound event close. Its 96-bar historical sell-flow baseline must also be post-event; otherwise the result remains waiting for history.
- The automatic scanner requests 300 native 15m candles so an older event can accumulate enough post-event baseline history without borrowing pre-event observations.
- Variance Ratio now uses demeaned overlapping sample variances on log returns. It is an estimator, not the Lo-MacKinlay heteroskedasticity-robust significance test. The existing 0.86 threshold remains provisional and must be recalibrated on event-conditioned historical samples.

## Behavior classifier (Stage 2)

The scanner now returns a separate `behavior` object alongside the raw anomaly features. The classifier is deterministic and rule-based, versioned as `ari_behavior_rules_v1`; it does not output calibrated probabilities or trade instructions.

Current interpretation states:
- `HEALTHY_SIDEWAYS`: sideways confirmed, multi-horizon CVD mixed, no detected absorption or abnormal volume/flow.
- `POSSIBLE_ACCUMULATION`: aligned multi-horizon sell pressure plus a buy-absorption hypothesis.
- `POSSIBLE_DISTRIBUTION`: aligned multi-horizon buy pressure plus a sell-absorption hypothesis.
- `ABNORMAL_VOLUME_OR_FLOW`: unusual volume or taker activity without the paired absorption evidence needed for accumulation/distribution.
- `MIXED_UNCERTAIN`: conflicting or non-consensus evidence.
- `UNRESOLVED`: sideways is not confirmed or required baselines/features are unavailable.

Rules:
- A single CVD, volume, absorption or GateFlow observation cannot independently produce an accumulation/distribution label.
- Accumulation/distribution require directional CVD corroboration and the matching absorption response. GateFlow is supporting evidence, not a standalone classifier.
- The prior 96-bar taker-flow baseline must be ready before classification; otherwise the result remains unresolved.
- Bullish and bearish evidence, context, reason codes, data-quality flags and classifier version are returned separately.
- `probability` is always null and `is_trade_signal` is always false.
- `BREAKOUT_CONFIRMED`, `BEARISH_BREAKDOWN_CONFIRMED`, failed range excursions and `REVERSAL_CONFIRMED` are emitted separately by the Stage 3 post-sideways monitor. The behavior classifier remains focused on consolidation/anomaly evidence.
- All behavior rules and inherited thresholds are provisional until event-conditioned historical backtest, walk-forward and holdout validation.

The dashboard adds a Behavior interpretation column and expands Coin Review with the classifier's interpretation and supporting evidence. This is a research explanation, not a buy/sell recommendation.


## Post-sideways monitoring (Stage 3)

The monitor is a stateless projection over the available closed native 5m history. It does not require the current price to remain at least 3% above the rolling 24h low: once a closed rebound-cross event is found in the available history, its event timestamp remains available for monitoring after a retracement.

- The monitor selects the first post-rebound 12-candle sideways window that passes the existing ER(12), 5m VR(q=4), and pre-event range-compression checks. It freezes that window's high/low as the event's reference range.
- Only candles closing after the frozen range end are evaluated. The range is not moved forward during the event.
- A structural upside breakout or downside breakdown requires two consecutive closed 5m closes outside the frozen range, plus directional taker-buy share and robust volume expansion on both bars.
- Provisional activity gates: taker-buy share >= 0.55 for upside, <= 0.45 for downside; prior-only volume robust z-score >= 1.5 on both bars, with at least 30 prior bars for the volume baseline. When MAD is zero, the monitor uses a 5%-of-median scale floor so a few earlier spikes do not dominate a flat baseline.
- A one-sided range excursion that closes back inside within the next three closed bars is labelled a failed breakout/breakdown.
- A confirmed break in the opposite direction after an earlier confirmed break is labelled `REVERSAL_CONFIRMED`.
- If price is outside the range but activity confirmation is incomplete, the state remains `BREAKOUT_PENDING_ACTIVITY`. Missing or insufficient history remains a waiting state, not a neutral conclusion.
- The monitor returns the anchor range, timestamps, range position, reason codes and activity diagnostics. It never outputs probabilities or trading instructions.

The monitor's first-anchor selection and all activity thresholds are provisional. They require event-conditioned historical backtests, walk-forward and holdout evaluation. The current implementation is stateless: a new scan reconstructs the anchor from the retained 48h candles; it does not preserve events beyond the available candle window. Persistent event memory and outcome tracking remain separate stages.
