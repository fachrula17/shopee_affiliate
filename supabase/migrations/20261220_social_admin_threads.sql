-- Migration: Social Admin (Threads Community Manager) logs & viral post targets
-- Jalankan di Supabase SQL Editor.

create table if not exists public.social_admin_logs (
  id uuid primary key default gen_random_uuid(),
  platform text not null default 'threads',
  action_type text not null, -- 'viral_comment' | 'auto_reply' | 'cycle_skip' | 'safety_block'
  status text not null default 'posted', -- 'posted' | 'blocked_safety' | 'skipped' | 'failed'
  target_post_id text,
  target_comment_id text,
  target_username text,
  target_permalink text,
  topic_keyword text,
  source_excerpt text,
  comment_text text,
  published_reply_id text,
  published_permalink text,
  product_id uuid references public.products(id) on delete set null,
  affiliate_url text,
  safety_reason text,
  error_message text,
  created_at timestamptz not null default now()
);

create index if not exists idx_social_admin_logs_created
  on public.social_admin_logs(created_at desc);

create index if not exists idx_social_admin_logs_target_comment
  on public.social_admin_logs(target_comment_id)
  where target_comment_id is not null;

create index if not exists idx_social_admin_logs_target_post
  on public.social_admin_logs(target_post_id)
  where target_post_id is not null;

create table if not exists public.social_admin_targets (
  id uuid primary key default gen_random_uuid(),
  platform text not null default 'threads',
  target_post_id text,
  target_url text,
  topic_keyword text,
  source_text text,
  status text not null default 'pending', -- 'pending' | 'commented' | 'skipped' | 'failed'
  error_message text,
  created_at timestamptz not null default now(),
  processed_at timestamptz
);

create index if not exists idx_social_admin_targets_status
  on public.social_admin_targets(status, created_at asc);

grant select, insert, update, delete on table public.social_admin_logs to service_role;
grant select, insert, update, delete on table public.social_admin_targets to service_role;
