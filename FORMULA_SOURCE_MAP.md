# ARI-SAI v2: Formula Source Map

This file is the short, authoritative index of which of our repositories supplies each part of the strategy. The full mathematical and implementation contract is in `ARI_BLUEPRINT.md`.

## The one strategy

**Rebound >= 3% from rolling 24h low -> detect sideways -> scan sideways for anomalies -> interpret evidence -> track outcome.**

Do not revert to the earlier generic-only regime classifier as the product strategy. Generic continuation/reversal features may support confirmation, but the central task is anomaly analysis inside post-rebound sideways consolidation.

## Formula ownership

| Stage | Selected source | Formula / feature | Purpose | Status |
|---|---|---|---|---|
| Rebound trigger | Short ARI | (100(Price/L_{24h,asof}-1)) | Candidate event at >= 3% | Existing helper; rolling as-of module still required |
| Sideways gate | CYT `backend/fp_live.py` | ER = (|\sum r|/\sum|r|) | Directional efficiency vs chop | Source formula audited; 5m event adaptation required |
| Sideways gate | CYT `backend/fp_live.py` | (VR_{blend}=0.65VR_{5m}+0.35VR_{1m}) | Multi-scale regime context | Source reference; verify exact VR and genuine 1m availability |
| Sideways confirmation | Short ARI | range compression, ATR, support/structure, VWAP | Avoid false sideways labels | Prototype features exist; correctness work required |
| Flow anomaly | WhaleGlass `src/lib/market/flow.ts` | (Δ=2TB-V), dominance (=|\Delta|/V) | Abnormal aggressive buy/sell pressure | Source audited; adapt baseline/window |
| Absorption | CYT `backend/fp_live.py` | expected move, progress, absorption | Detect flow with weak price progress | Source audited; guard and validate |
| Special reclaim | WhaleGlass `src/lib/market/gateflow.ts` | sell spike + MFI context + later reclaim | Possible seller exhaustion / buy absorption | Specialized pattern only; confirm timeframe semantics |
| Corroboration | CYT `backend/fokker_planck_v2.py` | flow / absorption guard | Secondary evidence | Exact function-level audit still required |
| Rebound context | CYT `backend/screening_v2.py` | organic volume growth, acceleration, taker share, flow stability, RVOL, VWAP distance | Contextual rebound quality | Daily-oriented windows need 5m adaptation |
| Later risk overlay | GT | liquidity pressure, liquidation magnet, adjusted drift / GBM, EV | Liquidity/liquidation context | README formulas only; source implementation and inputs not verified |
| Evaluation | Quant | engine comparison and walk-forward | Test incremental value and robustness | Evaluator role, not another signal |

## Interpretation rules

- High aggressive buying + poor upside progress: possible **sell absorption / distribution**.
- High aggressive selling + poor downside progress: possible **buy absorption / accumulation**.
- High volume alone: **abnormal volume**, not automatic reversal.
- Absorption is a statistical hypothesis, not proof of hidden orders.
- Do not add raw scores across repos. Preserve native values and combine through a separately tested evidence policy.
- If native taker flow is missing, label any candle-derived approximation as proxy.
- If genuine 1m data is missing, do not fabricate the 1m leg of multi-scale VR.
- Thresholds from source repositories are reference defaults until validated on Short's 5m event dataset.

## Work still required before implementation is trusted

1. Audit exact functions and tests in CYT FP V2 and CYT Screening V2.
2. Pin source commit hashes and record formula parity fixtures.
3. Fix Short prototype defects and implement timestamp-aware rolling low.
4. Build the sideways gate and anomaly features as separate tested modules.
5. Run scenario, no-look-ahead, historical and walk-forward evaluations.
