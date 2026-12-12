-- Migration: Shopee Affiliate product catalog + Telegram product approval workflow
-- Run this in Supabase SQL Editor.

create extension if not exists pgcrypto;

create table if not exists public.affiliate_product_catalog (
  id uuid primary key default gen_random_uuid(),
  name text not null,
  affiliate_url text not null unique,
  external_item_id text,
  shop_name text,
  price numeric(14,2),
  category text,
  image_url text,
  rating numeric(3,2),
  sold_count bigint,
  commission numeric(14,2),
  commission_rate numeric(6,2),
  extra_commission boolean not null default false,
  status text not null default 'available'
    check (status in ('available', 'pending_approval', 'approved', 'rejected', 'imported')),
  batch_date date,
  batch_slot text,
  imported_product_id uuid references public.products(id) on delete set null,
  approved_at timestamptz,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);

create index if not exists idx_affiliate_catalog_status_created
  on public.affiliate_product_catalog(status, created_at desc);

create index if not exists idx_affiliate_catalog_batch
  on public.affiliate_product_catalog(batch_date, batch_slot, status);

-- Optional: enable Realtime for live catalog status updates
-- alter publication supabase_realtime add table public.affiliate_product_catalog;
