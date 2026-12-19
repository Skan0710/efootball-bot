-- Supabase Postgres schema for eFootball Co-op Stats Web App
-- Run this once in your Supabase project's SQL Editor.

create table if not exists public.matches (
  match_id text primary key,
  played_at text not null,
  result text not null check (result in ('Home Win', 'Away Win', 'Draw', 'Win', 'Loss')),
  submitted_by text not null default 'Web',
  screenshot_ref text not null default '',
  notes text not null default '',
  player_stats jsonb not null default '[]'::jsonb,
  created_at timestamptz not null default now()
);

-- Fast descending sort for match history
create index if not exists idx_matches_played_at
  on public.matches (played_at desc);

-- Fast duplicate screenshot hash lookup
create index if not exists idx_matches_screenshot_ref
  on public.matches (screenshot_ref)
  where screenshot_ref <> '';

-- Enable Row Level Security; server-side Next.js API routes use SUPABASE_SERVICE_ROLE_KEY.
alter table public.matches enable row level security;

-- Allow public read-only access if needed by client components; writes stay server-only.
drop policy if exists "Allow public read access to matches" on public.matches;
create policy "Allow public read access to matches"
  on public.matches
  for select
  to anon, authenticated
  using (true);
