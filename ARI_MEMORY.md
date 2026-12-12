# ARI Event Memory & Outcome Tracker

## Runtime configuration

Set these server-only Vercel environment variables for Production and Preview:

- `SUPABASE_URL=https://ijftfnxutkefittmclgx.supabase.co`
- `SUPABASE_SECRET_KEY=sb_secret_...` (recommended) or the legacy `SUPABASE_SERVICE_ROLE_KEY`.

Never use a secret/service-role key in a `NEXT_PUBLIC_` variable, dashboard HTML, or source control. The scanner uses the Supabase REST API from Python's server runtime and does not require a client-side database connection.

## Event persistence

A confirmed rebound event is keyed by the stable lifecycle ID `ARI-{SYMBOL}-{event_timestamp_ms}`. The scanner upserts the current event projection, appends an immutable evidence snapshot, and idempotently creates one pending outcome row for each horizon (5, 15, 30, 60 minutes).

The event reference price is the close of the native closed 5m rebound-trigger candle. Evaluation clocks start just after that candle closes. Duplicate event scans do not duplicate event rows or horizon rows. Snapshot content is hashed so identical evidence does not create duplicate snapshots.

## Outcome calculations

For each horizon, only closed native Binance 5m candles after the rebound-trigger candle are used:

- Return % = (horizon close / reference price - 1) x 100
- MFE % = (maximum high / reference price - 1) x 100
- MAE % = (minimum low / reference price - 1) x 100

The horizon row stays PENDING until its target time and a suitable closed candle are available. The tracker then writes the measured values and marks it COMPLETE. These are research/evaluation horizons, not trade intervals or instructions.

## Failure isolation

If credentials are missing or Supabase is unavailable, the scanner returns its ordinary market analysis and reports `memory.status` as `disabled` or `error`. Database persistence must never break market scanning.

## Deployment note

The Vercel project needs the server-side secret key configured before live persistence can be verified. The publishable key is intentionally insufficient because the tables deny public-role writes.
