# ARI Stage 3 — GT Probability Engine

## Scope

Stage 3 accepts only coins with `stage2.forward_to_stage3 == true`. Its job is to estimate a seven-day distribution of possible prices and classify terminal outcomes into Pump, Sideway, and Dump. It does not calculate adaptive TP/SL.

## Source lineage

The mathematical source is the formula section in `LoOp575/GT` README. The GT repository currently documents the formulas but does not provide an executable Monte Carlo implementation that ARI can import.

## Implemented formulas

### 1. Liquidation Magnet

```text
M = (ShortLiqAbove - LongLiqBelow) /
    (ShortLiqAbove + LongLiqBelow)
```

Both inputs must be non-negative liquidation notionals in the same quote currency and from a genuine liquidation-level map. A zero denominator is rejected.

### 2. Liquidity Pressure

```text
L = 0.4 * SpotFlow + 0.3 * OIFlow + 0.3 * M
```

SpotFlow, OIFlow, and M must be normalized to [-1, 1]. The live adapters now define:
- SpotFlow = (2 × taker-buy quote volume − total quote volume) / total quote volume, quote-volume weighted over the last seven fully closed Binance Spot 1D candles.
- OIFlow = robust z-score of the latest daily percentage change in Binance USD-M sumOpenInterestValue, centered/scaled by the prior history median and 1.4826 × MAD, then bounded as z/(1+|z|).
- M is calculated only from non-negative ShortLiqAbove and LongLiqBelow notionals in the same USDT unit.

### 3. Adjusted Drift

```text
muAdjusted = mu + lambda * L
```

Daily historical drift and volatility are estimated from closed 1D log returns. The log-return mean is converted to the arithmetic GBM drift parameter by adding half the daily variance. `lambda_flow` is an explicit required parameter because GT README does not publish its calibration. The engine accepts a signed finite value; a negative coefficient is not rejected without evidence. `ari_stage3_calibration.py` fits a candidate from at least 200 chronological samples and tests it on a later holdout segment. A candidate is never promoted automatically.

### 4. Monte Carlo GBM

```text
S(t+1) = S(t) * exp(
  (muAdjusted - 0.5 * sigma^2) + sigma * Z
)
```

The primary forecast horizon is seven daily steps. Each simulation path is retained for scenario statistics and future chart rendering.

### 5. Pump / Sideway / Dump probabilities

The terminal return of each path is classified using a required, configurable absolute scenario band:
- Pump: terminal return >= +band.
- Sideway: terminal return is strictly between -band and +band.
- Dump: terminal return <= -band.

The three buckets are mutually exclusive and exhaustive, so their empirical probabilities sum to 100%. GT README does not specify the band. If `ARI_STAGE3_SCENARIO_BAND_PCT` is not set, ARI derives a descriptive one-standard-deviation band from historical overlapping seven-day simple returns. This is labelled as a derived, non-production parameter, not as a GT-published constant.

### 6. Expected Value

```text
EV = P(TP) * Gain - P(SL) * Loss
```

The function is implemented. Actual EV is deferred until Stage 4 defines TP/SL outcomes and supplies the four required inputs. Stage 3 does not invent TP/SL levels.

## Live-data limitations

- Binance SpotFlow and USD-M OIFlow adapters are connected for Stage 2 PASS candidates.
- A liquidation-map provider must be configured with `ARI_STAGE3_LIQUIDATION_MAP_URL`. It must return actual same-unit USDT notionals, a current `as_of_ms`, and the fields documented in `ari_stage3_data.py`.
- A heatmap intensity is not a liquidation notional. CoinGlass documentation explicitly describes map values as model-calculated intensity, not USD/USDT amounts; those values are therefore not silently summed and passed into this formula.
- `ARI_STAGE3_LAMBDA_FLOW` remains required until a walk-forward candidate is reviewed and explicitly configured.
- Without a valid liquidation-map provider and lambda, a Stage 2 PASS remains in `WAITING_FOR_REQUIRED_INPUTS`; no fake probability is displayed.

## Runtime configuration

Required:
- CoinBoss is the default liquidation-map provider: `GET https://www.coinboss.com/api/liq-map?symbol={BASE_ASSET}&range=1d`. The adapter validates the returned `symbol`, `updatedAt`, `currentPrice`, and price bins, sums bins below current price as `long_liq_below`, and sums bins at/above current price as `short_liq_above`. Values are USD model estimates, explicitly tagged `MODEL_ESTIMATED`, not exchange-reported positions. Symbols not covered by CoinBoss or invalid/stale maps remain waiting.
- Optional override `ARI_STAGE3_LIQUIDATION_MAP_URL`: URL template with a literal `{symbol}` placeholder. The JSON response must contain `short_liq_above`, `long_liq_below`, `quote_asset: "USD" | "USDT"`, and `as_of_ms`. Optional `data` wrapper is accepted.
- `ARI_STAGE3_LAMBDA_FLOW`: signed finite coefficient, in daily-return units per unit liquidity pressure.

Optional:
- `ARI_STAGE3_LIQUIDATION_MAP_API_KEY`
- `ARI_STAGE3_LIQUIDATION_MAP_KEY_HEADER` (defaults to `X-API-KEY`)
- `ARI_STAGE3_LIQUIDATION_MAP_MAX_AGE_MS` (defaults to 1800000, allowing CoinBoss's staggered refresh window)
- `ARI_STAGE3_SCENARIO_BAND_PCT` (otherwise derived from the historical one-sigma seven-day return band)

The scanner sends 90 closed daily candles to Stage 3 and the chart. Stage 3 requires at least 31 closed daily candles. Only Stage 2 PASS candidates are eligible.

## Lambda calibration sample collection

The migration `supabase/migrations/20261212_ari_stage3_daily_inputs.sql` creates a private table for one sample per symbol and UTC date. When Supabase server-side credentials and a valid liquidation-map adapter are configured, the scanner:
1. Stores SpotFlow, OIFlow, liquidation notionals, M, L, snapshot price, and the baseline seven-day log-return estimate.
2. Completes the realized seven-day forward log return only after the matching daily target candle has closed.
3. Keeps samples chronological and avoids duplicate symbol/date rows.

The migration has been applied to the existing ARI-Short-Memory Supabase project and verified: the table exists with RLS enabled and no public policies. It currently contains zero rows; collection begins only after a valid liquidation-map provider is configured. The read-only endpoint `GET /api/stage3/calibration` reports sample count and, after at least 200 matured samples spanning at least 30 distinct dates, a chronological 70/30 lambda candidate. It reports the holdout MSE comparison and never promotes the candidate automatically. Review the result, then set `ARI_STAGE3_LAMBDA_FLOW` explicitly.

The scanner does not deploy the migration or change Supabase schema automatically.

## Safety / research constraints

- Only closed daily candles are accepted when close timestamps are provided.
- No order execution.
- No TP/SL decision in Stage 3.
- GBM assumes constant drift and volatility over the selected horizon; output is a model distribution, not a guaranteed price forecast.
- GitHub Actions run #125 completed successfully before CoinBoss integration: 90 unit tests passed. CoinBoss adapter tests are added in the current branch and must pass in the next workflow run before this integration is considered validated.
- Stage 3 has not been merged or deployed to production.
