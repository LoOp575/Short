# Short: ARI (Anomaly & Reversal Intelligence)

ARI is a standalone, deterministic research tool for the strategy:

1. Identify a coin whose current price has rebounded at least 3% from its rolling 24-hour low.
2. Analyze its subsequent 5-minute candles.
3. Classify the current regime as `CONTINUE`, `SIDEWAYS`, `REVERSAL`, or `MIXED`.
4. Surface abnormal volume/return/range events and the evidence behind the classification.

## Files

- `ari_engine.py`: pure Python engine; no network calls, API keys, database, or order execution.
- `test_ari_engine.py`: standard-library unit tests.

## Input

Candles must be chronological (oldest first). Each candle is a mapping with:

- Required: `open`, `high`, `low`, `close`, `volume`
- Optional: `taker_buy_volume` (base-asset quantity bought by takers)

Use real exchange candles. Do not synthesize 1m candles from 5m candles for live reversal confirmation. If taker-buy volume is absent, ARI uses candle-body pressure as a weaker proxy and labels the same output field; callers should track data quality.

## Example

```python
from ari_engine import candidate_from_24h_low, analyze_ari

gate = candidate_from_24h_low(price=1.03, low_24h=1.00, min_rebound_pct=3.0)
if gate["passed"]:
    result = analyze_ari(candles_5m)
    print(gate)
    print(result)
```

## Metrics

- Robust Z-score (median/MAD): abnormal volume and absolute return.
- Kaufman Efficiency Ratio: directional efficiency vs. choppy movement.
- Variance Ratio (q=4): persistence vs. mean-reverting/choppy behavior.
- VWAP distance and ATR: location and volatility context.
- Taker-flow imbalance: buying/selling pressure when exchange-side volume exists.
- Recent structure and wick rejection: reversal evidence.

The component scores are heuristic rankings, **not calibrated probabilities**. Thresholds are initial research defaults and must be walk-forward tested per venue, asset universe, fees, spread, and slippage before being used for decisions. ARI does not generate or execute TP/SL orders.

## Run tests

```bash
python -m unittest -v
```
