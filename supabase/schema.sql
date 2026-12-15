-- Run once: Supabase Dashboard -> SQL Editor -> New query -> paste -> Run
create table if not exists public.cvs (
  id uuid primary key,
  owner text not null,
  data jsonb not null,
  created_at timestamptz not null default now()
);

create table if not exists public.jobs (
  id uuid primary key,
  owner text not null,
  fingerprint text not null,
  cv_id uuid not null references public.cvs(id) on delete cascade,
  status text not null default 'saved'
    check (status in ('saved','applied','interview','offer','rejected','failed_verification','failed')),
  score int not null default 0,
  data jsonb not null,
  updated_at timestamptz not null default now(),
  unique (owner, fingerprint)
);

-- Upgrade existing tables created before 'failed_verification' and 'failed' were added.
alter table public.jobs drop constraint if exists jobs_status_check;
alter table public.jobs add constraint jobs_status_check
  check (status in ('saved','applied','interview','offer','rejected','failed_verification','failed'));

create index if not exists cvs_owner_idx on public.cvs(owner);
create index if not exists jobs_owner_score_idx on public.jobs(owner, score desc);

-- RLS on with NO policies: browsers with the public key can read nothing.
-- Only the backend (secret key) can access these tables.
alter table public.cvs enable row level security;
alter table public.jobs enable row level security;

-- Make sure the backend role has table access.
grant select, insert, update, delete on public.cvs, public.jobs to service_role;
