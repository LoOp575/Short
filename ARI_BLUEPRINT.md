# ARI Blueprint: Rebound -> Sideways -> Anomaly Intelligence

**Project:** Short  
**Branch:** `feature/ari-anomaly-reversal`  
**Strategy version:** ARI-SAI v2 (Sideways Anomaly Intelligence)  
**Status:** Research specification; formulas require implementation, tests and out-of-sample validation  
**Primary execution/research timeframe:** 5-minute candles, with genuine lower-timeframe and trade-flow data used only when available

## 1. The strategy being built (authoritative direction)

This replaces the earlier broad idea of treating ARI mainly as a generic `CONTINUE / SIDEWAYS / REVERSAL` classifier.

The actual strategy is an event-driven, staged detector:

1. **Rebound candidate:** identify a coin whose current price is at least 3% above its rolling 24-hour low, calculated as-of the current timestamp.
2. **Sideways gate:** after the rebound event begins, detect whether price enters a genuine consolidation rather than simply pausing for one candle.
3. **Sideways anomaly scan:** inspect that consolidation for unusual volume, aggressive buy/sell pressure, CVD divergence, passive absorption hypotheses, VWAP behavior, range/volatility changes and structural weakness.
4. **Evidence-based interpretation:** distinguish healthy sideways, possible accumulation, possible distribution, abnormal activity, breakout confirmation, reversal confirmation, or unresolved conditions.
5. **Research outcome:** record what happens after the classification and evaluate it chronologically. TP/SL research remains a separate later layer.

The 3% threshold is measured from the rolling 24-hour low, **not** from the exchange's displayed 24-hour percentage change. A 3% rebound is only a candidate trigger. It is not a buy signal.

## 2. Event flow

```text
5m OHLCV + optional exchange trade-side data
                 |
                 v
       Validate and normalize data
                 |
                 v
       Rolling 24h low (as-of T)
                 |
                 v
       Rebound >= 3%? ---- no ---> wait
                 |
                yes
                 v
         Create one rebound event
                 |
                 v
      Is post-rebound price sideways?
            |                 |
           no                yes
            |                 |
     keep monitoring          v
                       Sideways anomaly scan
                              |
          +-------------------+--------------------+
          |                   |                    |
      CYT FP Live        WhaleGlass Flow      CYT FP V2
      ER / VR / CVD      flow outlier         absorption guard
      absorption         GateFlow signature  corroboration
          |                   |                    |
          +-------------------+--------------------+
                              |
                              v
                 Evidence + data-quality gate
                              |
                              v
       HEALTHY_SIDEWAYS / ACCUMULATION / DISTRIBUTION /
       ABNORMAL_VOLUME / SELL_ABSORPTION / BUY_ABSORPTION /
       BREAKOUT_CONFIRMED / REVERSAL_CONFIRMED / UNRESOLVED
                              |
                              v
                   Event outcome tracking
                              |
                              v
                 Backtest + walk-forward
```

## 3. Phase A: rebound event trigger

For each evaluation timestamp (t), calculate the lowest valid traded price in the trailing 24-hour window using only data available at (t):

[
L_{24h,t}=min(Low_{t-287},ldots,Low_t)
]

For a complete 5-minute series, 24 hours corresponds to 288 candles. Production code must use timestamp-aware window boundaries and must not silently treat missing candles as a complete window.

[
ReboundPct_t=100left(rac{Price_t}{L_{24h,t}}-1ight)
]

Candidate condition:

[
ReboundPct_t geq 3.0%
]

Rules:
- The rolling low is recalculated at every timestamp and is strictly as-of that timestamp.
- The first qualifying timestamp creates the event origin. Repeated qualifying candles belong to the same event until the documented reset/expiry condition occurs.
- Liquidity, spread, stale-feed and data-quality checks are separate eligibility gates.
- Store the low reference, price, timestamp, percentage and source candle IDs.
- The rebound event is not classified as accumulation or breakout yet.

## 4. Phase B: sideways detection

The sideways gate must combine independent evidence. Low price movement alone is insufficient.

### 4.1 CYT FP Live: Efficiency Ratio

Source: `LoOp575/cyt/backend/fp_live.py`

[
ER=rac{|sum_{i=1}^{n}r_i|}{sum_{i=1}^{n}|r_i|}
]

Interpretation:
- ER near 1: movement is directionally efficient.
- ER near 0: movement is choppy or has little net progress.

The source uses an existing sideways-like heuristic around (ERleq0.20). This is a **candidate reference threshold**, not a validated universal constant.

### 4.2 CYT FP Live: multi-scale Variance Ratio

Source: `LoOp575/cyt/backend/fp_live.py`

[
VR_{blend}=0.65VR_{5m}+0.35VR_{1m}
]

The source's sideways-like heuristic includes:

[
VR_{blend}leq0.86 quad land quad ERleq0.20
]

Important adaptation:
- Do not fabricate 1-minute candles from 5-minute candles.
- If genuine 1m data is unavailable, mark the multi-scale VR feature unavailable and use a separately named 5m-only path. Do not silently change the blend weights.
- Recheck the source's exact VR implementation and benchmark it against a trusted reference before production use.
- The 0.86 / 0.20 thresholds must be calibrated on event-conditioned 5m samples, not copied blindly.

### 4.3 Short ARI: range compression and structure

Use Short's range, ATR, wick and recent-structure features as supporting evidence:
- rolling high-low width relative to price;
- ATR contraction relative to its prior baseline;
- support integrity and higher-low/lower-low structure;
- candle overlap and wick behavior.

Sideways is eligible only when the consolidation persists for a configured minimum number of closed candles, the range is sufficiently compressed, and no decisive structural break has occurred.

### 4.4 Sideways gate decision

The gate should return:
- `SIDEWAYS_CANDIDATE`
- `SIDEWAYS_CONFIRMED`
- `NOT_SIDEWAYS`
- `INSUFFICIENT_DATA`

It must include each feature, lookback, sample count, source and threshold version. A single combined score must not conceal missing inputs.

## 5. Phase C: anomaly scan inside sideways

This phase is the central intelligence of the revised strategy.

### 5.1 CYT FP Live: multi-scale CVD / taker-flow imbalance

Source: `LoOp575/cyt/backend/fp_live.py`

The source combines taker flow over multiple horizons with age decay:

[
CVD_{imbalance}=
rac{sum_i w_i(2TB_i-V_i)}{sum_i w_iV_i},
qquad w_i=e^{-lambda age_i}
]

Where:
- (TB_i) is taker-buy volume;
- (V_i) is total volume;
- (age_i) is the observation age;
- (lambda) controls decay.

Use the source's multi-horizon structure (5m, 15m, 30m, 2h) as a reference. The implementation must pin exact candle/trade aggregation and decay units.

Data rule: genuine exchange taker-buy data is preferred. Candle-body pressure is only a proxy and must be labelled as such. Never report proxy flow as exchange-native CVD.

### 5.2 CYT FP Live: passive absorption hypothesis

Source: `LoOp575/cyt/backend/fp_live.py`

The source estimates expected directional movement from flow strength and volatility:

[
ExpectedMove=|CVD_{15m}|	imes1.15	imessigma_{15m}
]

[
Progress=Clampleft(
rac{Direction	imes Return_{15m}}{ExpectedMove},0,1
ight)
]

[
Absorption=Strength	imes(1-Progress)
]

Interpretation:
- Strong aggressive buying with poor upward price progress can indicate possible passive sell absorption / distribution.
- Strong aggressive selling with poor downward price progress can indicate possible passive buy absorption / accumulation.

This is an **absorption hypothesis**, not proof of hidden orders or institutional activity. Require persistence and independent price/volume confirmation. Guard zero expected movement and invalid volatility explicitly.

### 5.3 WhaleGlass Flow: abnormal aggressive pressure

Source: `LoOp575/whaleglass/src/lib/market/flow.ts`

Taker delta:

[
Delta=2TB-V
]

Dominance:

[
Dominance=rac{|Delta|}{V}
]

The source's flow-outlier signature uses:

[
Dominancegeq0.25
]

and:

[
|Delta|	imes Pricegeq2.5	imes Median(|Delta|USD)
]

Use this as an abnormal aggressive-flow detector. The median baseline must be prior-only, time-aligned and sufficiently populated. Revalidate the thresholds for 5m sideways event windows and each exchange/universe.

### 5.4 WhaleGlass GateFlow: sell-spike then reclaim signature

Source: `LoOp575/whaleglass/src/lib/market/gateflow.ts`

The source contains a specialized washout/reclaim pattern:

[
GrossSell_jgeq3	imes Median(GrossSell_{96})
]

with an oversold context such as:

[
MFI(14)<30
]

and a later reclaim condition:

[
GrossBuy_kgeq0.6	imes GrossSell_j
]

plus close above the spike close.

Use this only as a **special event signature** for seller exhaustion / possible buy absorption during consolidation. It is not the general sideways detector. Confirm the source timeframe and exact 96-sample semantics before porting thresholds.

### 5.5 CYT Fokker-Planck V2: corroboration guard

Source: `LoOp575/cyt/backend/fokker_planck_v2.py`

Use its taker-flow and absorption-guard logic as a corroborating layer after the primary sideways and anomaly features. Before porting, audit exact functions, input units, thresholds and tests. Do not invent a formula or claim implementation parity until that audit is complete.

### 5.6 CYT Screening V2: rebound context

Source: `LoOp575/cyt/backend/screening_v2.py`

Useful contextual features include:
- organic volume growth;
- volume acceleration;
- taker-buy share;
- flow stability;
- relative volume;
- VWAP distance;
- instability.

The source's 30-candle / up-to-90-candle design is not automatically equivalent to an intraday 5m event window. Adapt lookbacks and thresholds explicitly. Its LONG/AVOID verdict must not be transplanted as the sideways classifier.

## 6. Phase D: final state interpretation

The engine should produce one primary state plus independent anomaly flags. A flag can coexist with a state.

| Primary state | Meaning | Minimum evidence direction |
|---|---|---|
| `HEALTHY_SIDEWAYS` | Tight consolidation with stable structure and no persistent adverse flow | ER/VR + compression + support intact |
| `ACCUMULATION` | Possible passive buying while sell pressure makes limited downside progress | sell CVD + weak downside progress + reclaim/support |
| `DISTRIBUTION` | Possible passive selling while buy pressure makes limited upside progress | buy CVD + weak upside progress + rejection/weakening structure |
| `ABNORMAL_VOLUME` | Volume or aggressive flow is statistically unusual | prior-only volume/flow baseline |
| `SELL_ABSORPTION` | Possible passive sell absorption | strong aggressive buying + poor upside progress |
| `BUY_ABSORPTION` | Possible passive buy absorption | strong aggressive selling + poor downside progress |
| `BREAKOUT_CONFIRMED` | Price exits the consolidation with independent confirmation | close outside range + volume/flow/structure confirmation |
| `REVERSAL_CONFIRMED` | Post-rebound structure has materially failed | support/VWAP loss + lower structure + downside confirmation |
| `UNRESOLVED` | Conflicting, weak or incomplete evidence | insufficient agreement or data |

Do not force mutually incompatible interpretations into one summed score. Keep:
- primary state;
- anomaly flags and severity;
- bullish and bearish evidence separately;
- raw feature values;
- data source and quality;
- reason codes;
- model/config version.

Anomaly is not automatically reversal. Abnormal volume can occur in accumulation, distribution, breakout or liquidation. Absorption is a hypothesis, not a certainty.

## 7. Formula ownership and repository mapping

| Source repository/file | Formula role in ARI-SAI v2 | Use |
|---|---|---|
| Short `ari_engine.py` | Existing ER/range/ATR/VWAP/wick prototype | Compatibility baseline; audit and fix known defects before trusting |
| CYT `backend/fp_live.py` | ER, multi-scale VR, multi-scale CVD, absorption estimate | Primary sideways gate and primary flow/absorption analysis |
| WhaleGlass `src/lib/market/flow.ts` | Taker delta, dominance, flow outlier | Abnormal aggressive-flow detection |
| WhaleGlass `src/lib/market/gateflow.ts` | Sell-spike/reclaim signature | Special seller-exhaustion / reclaim confirmation |
| CYT `backend/fokker_planck_v2.py` | Flow / absorption guard | Secondary corroboration after exact source audit |
| CYT `backend/screening_v2.py` | Organic volume, acceleration, taker share, RVOL, VWAP distance | Rebound-quality context, adapted to 5m |
| GT README formulas | Liquidity pressure, liquidation magnet, adjusted drift / GBM, EV | Optional later liquidity-risk overlay only if OI/liquidation inputs and source implementation are verified |
| Quant | Engine comparison, evaluation, walk-forward orchestration | Evaluator/orchestrator, not another duplicate signal |

Do not add all repository scores together. Their units, windows and meanings differ. Preserve each formula's native output and combine evidence only through a documented, tested decision policy.

## 8. Data contract and no-look-ahead rules

Required candle fields: symbol, timeframe, open_time, close_time, open, high, low, close, base_volume. Optional fields: quote_volume, taker_buy_base_volume, taker_buy_quote_volume, trade_count, bid/ask, depth, funding, open interest and liquidation data.

Every feature must expose:
- value and units;
- source repository / source field;
- timeframe and lookback;
- sample count and warm-up status;
- native vs proxy data flag;
- validity / missing-data reason;
- calculation timestamp.

No-look-ahead requirements:
- rolling low at (t) uses only candles available at (t);
- anomaly baselines exclude the current observation;
- only closed candles are used unless the feature explicitly supports streaming partial candles;
- no synthetic 1m candles from 5m data;
- event state at (t) cannot change when future candles are appended;
- backtest fills occur only after the signal becomes available.

## 9. Output contract

Each event record should contain:
- `event_id`, `symbol`, `timestamp`, `timeframe`;
- rebound low, trigger price and rebound percentage;
- sideways gate state and evidence;
- primary anomaly state and independent flags;
- ER, VR, range compression, ATR, VWAP distance, volume anomaly, taker delta, CVD and absorption fields when available;
- bullish / bearish evidence and reason codes;
- data quality, proxy usage and missing inputs;
- config, formula-source and engine versions;
- input hash and event outcome tracking.

No order placement is included in this research phase.

## 10. Implementation order

| Stage | Work | Acceptance gate |
|---|---|---|
| 0 | Replace strategy docs with this ARI-SAI v2 direction and source map | docs agree on one event flow |
| 1 | Audit exact source functions and tests in CYT / WhaleGlass | formula provenance and timeframe semantics recorded |
| 2 | Fix Short prototype correctness issues; add strict schemas and validation | unit + invariant tests pass |
| 3 | Implement rolling 24h low and rebound event de-duplication | boundary and no-look-ahead tests pass |
| 4 | Implement sideways gate using ER/VR + compression + structure | labelled sideways/non-sideways fixtures pass |
| 5 | Implement anomaly features: volume, taker flow, CVD, absorption, GateFlow signature | formula-level tests and data-source tests pass |
| 6 | Implement explainable state policy | scenario matrix passes without forced labels |
| 7 | Historical backtest with fees, spread, slippage and baselines | reproducible chronological results |
| 8 | Walk-forward and holdout evaluation | frozen parameters; out-of-sample report |
| 9 | Optional GT liquidity overlay and Quant evaluation integration | inputs verified and incremental value measured |
| 10 | Only after research gates: separate TP/SL study and scanner integration | independent risk and regression gates pass |

## 11. Known implementation caveats carried forward

The existing `ari_engine.py` is a prototype, not validated alpha. Known issues remain until fixed and tested:
- robust Z-score currently includes the current observation in its reference window;
- downside-impulse logic compares a negative return with the Z-score of absolute returns inconsistently;
- Variance Ratio is an approximation and needs reference verification or explicit renaming;
- flow output does not yet clearly distinguish native taker data from candle proxy;
- rolling 24h low is supplied externally rather than calculated by a tested as-of module;
- ATR is a simple average rather than Wilder ATR;
- strict OHLCV validation, adapters, liquidity/spread gate, event de-duplication, backtest and walk-forward are incomplete;
- tests must be executed before any claim that they pass.

## 12. Definition of done

Research completion requires:
1. All formula-level, unit, property, scenario, integration, regression and no-look-ahead tests pass.
2. Healthy sideways, accumulation hypothesis, distribution hypothesis, abnormal volume, breakout and reversal fixtures are distinguishable and explainable.
3. Native trade-side data and proxy paths are tested separately.
4. Thresholds are evaluated on chronological, event-conditioned data and not tuned on final holdout.
5. Backtests include fees, spread, slippage and funding where relevant.
6. Walk-forward results include per-symbol dispersion, failure cases and adequate sample counts.
7. Absorption and state labels are not presented as certainty or calibrated probability without calibration evidence.
8. TP/SL and live execution remain separate, later approval gates.

**Do not merge to `main` or enable live trading merely because the engine runs.**


## Stage 2 implementation note: explainable behavior classifier

Implemented in `ari_classifier.py` as `ari_behavior_rules_v1`. The classifier is a conservative rule layer over the existing rebound/sideways, CYT anomaly and WhaleGlass GateFlow outputs. It keeps raw bullish, bearish and contextual evidence separate and emits reason codes and data-quality checks. It does not calculate probabilities or trade instructions.

- `POSSIBLE_ACCUMULATION` requires multi-horizon sell CVD plus a buy-absorption hypothesis.
- `POSSIBLE_DISTRIBUTION` requires multi-horizon buy CVD plus a sell-absorption hypothesis.
- `ABNORMAL_VOLUME_OR_FLOW` is reserved for abnormal volume/aggressive-flow evidence without the paired absorption response.
- `HEALTHY_SIDEWAYS` requires confirmed sideways, mixed multi-horizon CVD, no absorption, no GateFlow event and no detected activity anomaly.
- Conflicts and incomplete baselines remain `MIXED_UNCERTAIN` or `UNRESOLVED`. The prior 96-bar taker-flow baseline is mandatory for a final label.
- GateFlow is corroboration only. It cannot independently create an accumulation label.
- `BREAKOUT_CONFIRMED` and `REVERSAL_CONFIRMED` remain deferred until a separate post-sideways monitor exists.

Thresholds are provisional and no probability calibration is claimed. Passing scenario tests is not proof of predictive performance; historical event-conditioned backtesting, walk-forward and holdout remain required.


## Stage 3 implementation note: post-sideways monitoring

Implemented in `ari_monitor.py` as `ari_post_sideways_rules_v1`.

The monitor reconstructs the first qualifying post-rebound 12-bar sideways anchor from closed native 5m history, freezes its high/low, and evaluates only later closed bars. The rebound event timestamp is retained even if the current rolling-24h rebound percentage later falls below 3%, allowing the monitor to follow retracement and subsequent range behavior.

- Two consecutive closes outside the frozen range plus directional taker-buy share and prior-only robust volume expansion are required for a confirmed range break.
- Provisional thresholds: upside taker-buy share >= 0.55; downside <= 0.45; volume robust z >= 1.5 on both bars; minimum 30 prior volume samples. If MAD is zero, a 5%-of-median scale floor is applied to avoid sparse prior spikes inflating the baseline scale.
- A close back inside within three subsequent closed bars is recorded as a failed range excursion.
- A confirmed opposite-direction range break after an earlier confirmed break is labelled `REVERSAL_CONFIRMED`.
- Price-only breaks without activity confirmation remain pending; missing history remains an explicit waiting state.
- Dashboard/API output includes anchor range, monitor state, direction, activity checks and reason codes.

No event persistence, historical outcome tracking, profitability claim, or trade execution is added. The anchor-selection and activity rules are provisional and must be calibrated using event-conditioned backtest, walk-forward and holdout data.
