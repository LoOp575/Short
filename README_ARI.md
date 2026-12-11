# Short: ARI-SAI v2 (Rebound -> Sideways -> Anomaly Intelligence)

ARI-SAI v2 is an event-driven crypto market research engine. Its primary job is **not** to issue a generic buy/sell label. It finds a rebound from the rolling 24-hour low, waits for possible sideways consolidation, and then searches inside that consolidation for abnormal market behavior.

## Authoritative strategy flow

1. Detect price at least **3% above its rolling 24-hour low**:
   `rebound_pct = (price / rolling_24h_low_asof - 1) * 100`.
2. Create one event at the first qualifying timestamp.
3. Detect whether the post-rebound price forms a genuine sideways range using Efficiency Ratio (ER), Variance Ratio (VR), range/ATR compression and market structure.
4. Scan the sideways range for abnormal volume, taker pressure, multi-scale CVD, absorption hypotheses, VWAP behavior and sell-spike/reclaim patterns.
5. Interpret evidence as one of:
   `HEALTHY_SIDEWAYS`, `ACCUMULATION`, `DISTRIBUTION`, `ABNORMAL_VOLUME`, `SELL_ABSORPTION`, `BUY_ABSORPTION`, `BREAKOUT_CONFIRMED`, `REVERSAL_CONFIRMED`, or `UNRESOLVED`.
6. Track subsequent outcomes and evaluate chronologically with fees, spread and slippage.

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

## Current files

- `ari_engine.py`: existing pure-Python prototype; not yet the complete ARI-SAI v2 pipeline.
- `test_ari_engine.py`: existing standard-library tests; must be run and expanded.
- `ARI_BLUEPRINT.md`: authoritative strategy, formula mapping, data contract and implementation stages.
- `TEST_PLAN_ARI.md`: test and acceptance plan.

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

The command is a test instruction, **not a statement that tests have passed**. The current prototype still has known correctness gaps listed in `ARI_BLUEPRINT.md`. Implementation and test gates must be completed before merge to `main`, scanner integration or live use.
