-- Migration: Add status column to public.products for automatic Copywriter worker trigger
-- Run this in Supabase SQL Editor.

alter table public.products
  add column if not exists status text not null default 'waiting';

do $$
begin
  if not exists (
    select 1
    from pg_constraint
    where conname = 'products_status_check'
  ) then
    alter table public.products
      add constraint products_status_check
      check (status in ('waiting', 'processing', 'done', 'failed'));
  end if;
end $$;

create index if not exists idx_products_status_created
  on public.products(status, created_at asc);
