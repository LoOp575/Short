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

SpotFlow, OIFlow, and M must be normalized to [-1, 1]. The formula engine rejects raw or out-of-range values. The source README does not define normalization procedures for SpotFlow or OIFlow, so the adapter must document them before live calculation.

### 3. Adjusted Drift

```text
muAdjusted = mu + lambda * L
```

Daily historical drift and volatility are estimated from closed 1D log returns. The log-return mean is converted to the arithmetic GBM drift parameter by adding half the daily variance. `lambda_flow` is an explicit required parameter because GT README does not publish its calibration.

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

The three buckets are mutually exclusive and exhaustive, so their empirical probabilities sum to 100%. GT README does not specify the band; it must be calibrated/approved rather than silently hardcoded.

### 6. Expected Value

```text
EV = P(TP) * Gain - P(SL) * Loss
```

The function is implemented. Actual EV is deferred until Stage 4 defines TP/SL outcomes and supplies the four required inputs. Stage 3 does not invent TP/SL levels.

## Live-data limitations

- Binance historical force orders are realized liquidations, not a forward liquidation-level map. They cannot be substituted for ShortLiqAbove / LongLiqBelow.
- SpotFlow and OIFlow normalization must be defined by a data adapter.
- GT README does not publish calibrated lambda or scenario-band values.
- Until those inputs are supplied, a Stage 2 PASS is marked `WAITING_FOR_LIQUIDITY_INPUT_ADAPTER`; no fake probability is displayed.

## Safety / research constraints

- Only closed daily candles are accepted when close timestamps are provided.
- No order execution.
- No TP/SL decision in Stage 3.
- GBM assumes constant drift and volatility over the selected horizon; output is a model distribution, not a guaranteed price forecast.
- Unit tests are added but have not been executed in this implementation step.
