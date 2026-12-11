# ARI-SAI v2: Formula Source Map

This file is the short, authoritative index of which of our repositories supplies each part of the strategy. The full mathematical and implementation contract is in `ARI_BLUEPRINT.md`.

## The one strategy

**Rebound >= 3% from rolling 24h low -> detect sideways -> scan sideways for anomalies -> interpret evidence -> track outcome.**

Do not revert to the earlier generic-only regime classifier as the product strategy. Generic continuation/reversal features may support confirmation, but the central task is anomaly analysis inside post-rebound sideways consolidation.

## Formula ownership

| Stage | Selected source | Formula / feature | Purpose | Status |
|---|---|---|---|---|
| Rebound trigger | Short ARI | (100(Price/L_{24h,asof}-1)) | Candidate event at >= 3% | Implemented; timestamp-aware 24h coverage and no-lookahead checks |
| Sideways gate | CYT `backend/fp_live.py` | ER = (|\sum r|/\sum|r|) | Directional efficiency vs chop | Source formula audited; 5m event adaptation required |
| Sideways gate | CYT `backend/fp_live.py` | (VR_{blend}=0.65VR_{5m}+0.35VR_{1m}) | Multi-scale regime context | Source reference; verify exact VR and genuine 1m availability |
| Sideways confirmation | Short ARI | range compression, ATR, support/structure, VWAP | Avoid false sideways labels | Prototype features exist; correctness work required |
| Flow anomaly | WhaleGlass `src/lib/market/flow.ts` | (Δ=2TB-V), dominance (=|\Delta|/V) | Abnormal aggressive buy/sell pressure | Source audited; adapt baseline/window |
| Absorption | CYT `backend/fp_live.py` | expected move, progress, absorption | Detect flow with weak price progress | Implemented as 5m-only adaptation of CYT 15m guard; statistical hypothesis, not proof |
| Special reclaim | WhaleGlass `src/lib/market/gateflow.ts` | sell spike + MFI(14) + later reclaim | Possible seller exhaustion / buy absorption | Implemented in `ari_gateflow.py` on native contiguous 15m candles; no 5m resampling |
| Corroboration | CYT `backend/fokker_planck_v2.py` | flow / absorption guard | Secondary evidence | Exact function-level audit still required |
| Rebound context | CYT `backend/screening_v2.py` | RVOL, VWAP distance | Contextual rebound quality | VWAP-20 and quote-RVOL-20 context implemented; daily QDR/SDR/P_ACC deliberately not copied to 5m |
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

## Current implementation snapshot\n\n- `ari_anomaly.py` implements CYT FP Live 5m-only CVD windows (5m/15m/30m/2h), CYT passive-absorption logic adapted to 5m, WhaleGlass taker delta/dominance outlier, and CYT Screening VWAP/RVOL context.\n- `POST /api/anomaly` exposes the deterministic anomaly engine.\n- Formula source SHAs are embedded in the API response and recorded in the engine.\n- GateFlow sell-spike/reclaim remains pending because its source is explicitly 15m with 96 prior candles and MFI14; it must not be silently run on 5m candles.\n\n## Work still required before implementation is trusted

1. Audit exact functions and tests in CYT FP V2 and CYT Screening V2.
2. Pin source commit hashes and record formula parity fixtures.
3. Fix Short prototype defects and implement timestamp-aware rolling low.
4. Build the sideways gate and anomaly features as separate tested modules.
5. Run scenario, no-look-ahead, historical and walk-forward evaluations.\n6. Validate GateFlow precision/recall on genuine 15m exchange history; source simulation metrics are not assumed to transfer to Short.
