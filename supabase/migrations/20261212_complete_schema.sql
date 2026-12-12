-- Complete supplementary schema for Agentic AI Worker, Telegram Approval,
-- Image/Content Studio, and Threads OAuth.
-- Safe to run multiple times (idempotent).

create extension if not exists pgcrypto;

create table if not exists public.content_assets (
  id uuid primary key default gen_random_uuid(),
  product_id uuid references public.products(id) on delete set null,
  content_type text not null,
  title text not null,
  body text not null,
  status text not null default 'draft',
  generation_source text not null default 'template',
  created_at timestamptz not null default now()
);

create table if not exists public.content_schedules (
  id uuid primary key default gen_random_uuid(),
  asset_id uuid references public.content_assets(id) on delete set null,
  product_id uuid references public.products(id) on delete cascade,
  scheduled_date date not null,
  platform text not null,
  notes text,
  status text not null default 'planned',
  created_at timestamptz not null default now()
);

create table if not exists public.agent_runs (
  id uuid primary key default gen_random_uuid(),
  product_id uuid references public.products(id) on delete set null,
  status text not null default 'queued',
  current_agent text,
  final_output jsonb not null default '{}'::jsonb,
  created_at timestamptz not null default now(),
  completed_at timestamptz
);

create table if not exists public.agent_tasks (
  id uuid primary key default gen_random_uuid(),
  run_id uuid not null references public.agent_runs(id) on delete cascade,
  agent_name text not null,
  sequence int not null,
  status text not null default 'queued',
  input_data jsonb not null default '{}'::jsonb,
  output_data jsonb not null default '{}'::jsonb,
  error_message text,
  started_at timestamptz,
  completed_at timestamptz,
  created_at timestamptz not null default now()
);

create table if not exists public.image_assets (
  id uuid primary key default gen_random_uuid(),
  run_id uuid references public.agent_runs(id) on delete set null,
  product_id uuid references public.products(id) on delete set null,
  platform text not null,
  aspect_ratio text not null default '1:1',
  title text,
  ai_prompt text,
  design_data jsonb not null default '{}'::jsonb,
  image_path text,
  status text not null default 'draft',
  created_at timestamptz not null default now()
);

create table if not exists public.publishing_jobs (
  id uuid primary key default gen_random_uuid(),
  run_id uuid references public.agent_runs(id) on delete cascade,
  platform text not null,
  media_type text not null default 'image',
  media_path text,
  caption text not null,
  status text not null default 'pending_approval',
  platform_post_id text,
  error_message text,
  approved_at timestamptz,
  published_at timestamptz,
  created_at timestamptz not null default now()
);

create table if not exists public.threads_oauth_states (
  state_hash text primary key,
  expires_at timestamptz not null,
  created_at timestamptz not null default now()
);

create index if not exists idx_agent_runs_created on public.agent_runs(created_at desc);
create index if not exists idx_agent_tasks_run_seq on public.agent_tasks(run_id, sequence);
create index if not exists idx_publishing_jobs_status on public.publishing_jobs(status, created_at desc);

-- Atomic approval RPC for Telegram callbacks
create or replace function public.process_telegram_approval(
  p_job_id uuid,
  p_decision text,
  p_user_id text,
  p_username text default null
)
returns jsonb
language plpgsql
security definer
as $$
declare
  v_updated public.publishing_jobs%rowtype;
begin
  if p_decision not in ('approved', 'rejected') then
    return jsonb_build_object('success', false, 'message', 'Keputusan tidak valid.');
  end if;

  update public.publishing_jobs
  set
    status = p_decision,
    approved_at = case when p_decision = 'approved' then now() else approved_at end
  where id = p_job_id
    and status = 'pending_approval'
  returning * into v_updated;

  if not found then
    return jsonb_build_object('success', false, 'message', 'Job tidak ditemukan atau sudah diproses.');
  end if;

  return jsonb_build_object(
    'success', true,
    'job_id', v_updated.id,
    'decision', v_updated.status,
    'approved_by', coalesce(p_username, p_user_id)
  );
end;
$$;

-- Optional: Enable Supabase Realtime for Virtual Office 3D live updates
-- Run in Supabase Dashboard SQL Editor if not yet added to supabase_realtime:
-- alter publication supabase_realtime add table public.agent_runs;
-- alter publication supabase_realtime add table public.agent_tasks;
-- alter publication supabase_realtime add table public.publishing_jobs;
