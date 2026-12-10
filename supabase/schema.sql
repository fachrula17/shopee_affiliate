-- MVP schema. For production, enable Supabase Auth and replace permissive
-- development access with owner_id-based RLS policies before exposing data.
create extension if not exists pgcrypto;

create table if not exists public.products (
  id uuid primary key default gen_random_uuid(),
  name text not null,
  affiliate_url text not null,
  price numeric(14,2),
  category text,
  image_url text,
  rating numeric(3,2),
  sold_count bigint,
  commission numeric(14,2),
  source text not null default 'manual',
  created_at timestamptz not null default now()
);

create table if not exists public.generated_contents (
  id uuid primary key default gen_random_uuid(),
  product_id uuid references public.products(id) on delete set null,
  title text not null,
  caption text not null,
  image_path text,
  tone text,
  status text not null default 'draft',
  created_at timestamptz not null default now()
);

create table if not exists public.scheduled_posts (
  id uuid primary key default gen_random_uuid(),
  content_id uuid not null references public.generated_contents(id) on delete cascade,
  platform text not null check (platform in ('facebook','instagram','threads','x')),
  scheduled_at timestamptz not null,
  status text not null default 'queued' check (status in ('queued','processing','published','failed','cancelled')),
  attempts int not null default 0,
  idempotency_key text not null unique default gen_random_uuid()::text,
  last_error text,
  created_at timestamptz not null default now()
);

create table if not exists public.published_posts (
  id uuid primary key default gen_random_uuid(),
  scheduled_post_id uuid references public.scheduled_posts(id) on delete set null,
  platform text not null,
  platform_post_id text,
  permalink text,
  published_at timestamptz,
  created_at timestamptz not null default now()
);

create table if not exists public.post_analytics (
  id uuid primary key default gen_random_uuid(),
  published_post_id uuid not null references public.published_posts(id) on delete cascade,
  captured_at timestamptz not null default now(),
  impressions bigint,
  reach bigint,
  likes bigint,
  comments bigint,
  shares bigint,
  clicks bigint,
  raw_metrics jsonb not null default '{}'::jsonb
);

create table if not exists public.social_accounts (
  id uuid primary key default gen_random_uuid(),
  platform text not null check (platform in ('facebook','instagram','threads','x')),
  account_label text,
  connection_status text not null default 'disconnected',
  -- Store encrypted tokens only; never store passwords.
  encrypted_access_token text,
  token_expires_at timestamptz,
  created_at timestamptz not null default now()
);

create table if not exists public.automation_settings (
  id uuid primary key default gen_random_uuid(),
  timezone text not null default 'Asia/Jakarta',
  posting_times time[] not null default array['09:00'::time,'13:00'::time,'19:00'::time],
  enabled_platforms text[] not null default array['facebook','instagram','threads','x'],
  auto_publish boolean not null default false,
  updated_at timestamptz not null default now()
);

create index if not exists idx_products_created on public.products(created_at desc);
create index if not exists idx_contents_created on public.generated_contents(created_at desc);
create index if not exists idx_scheduled_due on public.scheduled_posts(status, scheduled_at);
create index if not exists idx_analytics_post on public.post_analytics(published_post_id, captured_at desc);

-- IMPORTANT: This starter uses the service-role key only from the backend.
-- Do not expose service-role credentials in the browser.
-- Before production: add owner_id columns, enable RLS on all user data tables,
-- and write policies scoped to auth.uid(). Do not launch multi-user access first.
