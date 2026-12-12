create table if not exists public.ari_stage3_daily_inputs (
    id uuid primary key default gen_random_uuid(),
    symbol text not null,
    snapshot_date date not null,
    snapshot_at timestamptz not null,
    close_price numeric not null check (close_price > 0),
    spot_flow numeric not null check (spot_flow between -1 and 1),
    oi_flow numeric not null check (oi_flow between -1 and 1),
    short_liq_above numeric not null check (short_liq_above >= 0),
    long_liq_below numeric not null check (long_liq_below >= 0),
    liquidation_magnet numeric not null check (liquidation_magnet between -1 and 1),
    liquidity_pressure numeric not null check (liquidity_pressure between -1 and 1),
    baseline_log_return_7d numeric not null,
    forward_log_return_7d numeric,
    outcome_close_price numeric,
    outcome_observed_at timestamptz,
    source_meta jsonb not null default '{}'::jsonb,
    created_at timestamptz not null default now(),
    constraint ari_stage3_daily_inputs_symbol_date_unique unique (symbol, snapshot_date)
);

create index if not exists ari_stage3_daily_inputs_calibration_idx
    on public.ari_stage3_daily_inputs (snapshot_date asc)
    where forward_log_return_7d is not null;

alter table public.ari_stage3_daily_inputs enable row level security;

comment on table public.ari_stage3_daily_inputs is
    'One daily Stage 3 liquidity/flow snapshot per symbol, with matured seven-day forward return labels for chronological lambda calibration. No browser access; server-side service role only.';
