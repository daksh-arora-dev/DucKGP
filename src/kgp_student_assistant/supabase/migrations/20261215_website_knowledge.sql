-- Shared crawl state and searchable chunks for the official IIT KGP website.
-- These tables are server-only. Do not expose crawl state or raw chunks to browser clients.

create table public.crawl_runs (
  run_id uuid primary key default gen_random_uuid(),
  status text not null default 'running'
    check (status in ('queued', 'running', 'succeeded', 'partial', 'failed')),
  started_by text not null default 'manual'
    check (started_by in ('manual', 'schedule')),
  started_at timestamptz not null default now(),
  finished_at timestamptz,
  seed_urls jsonb not null default '[]'::jsonb
    check (jsonb_typeof(seed_urls) = 'array'),
  max_pages integer not null default 100 check (max_pages between 1 and 1000),
  max_depth integer not null default 2 check (max_depth between 0 and 10),
  visited_count integer not null default 0 check (visited_count >= 0),
  skipped_count integer not null default 0 check (skipped_count >= 0),
  pending_count integer not null default 0 check (pending_count >= 0),
  error_count integer not null default 0 check (error_count >= 0),
  details jsonb not null default '{}'::jsonb
    check (jsonb_typeof(details) = 'object'),
  error_summary text,
  constraint crawl_runs_finished_after_start
    check (finished_at is null or finished_at >= started_at)
);

-- Prevent two scheduler/worker instances from claiming a crawl at the same time.
create unique index crawl_runs_only_one_active_idx
  on public.crawl_runs ((true))
  where status = 'running';

create index crawl_runs_recent_idx
  on public.crawl_runs (started_at desc);

create table public.knowledge_pages (
  url text primary key check (length(btrim(url)) > 0),
  status text not null default 'pending'
    check (status in ('pending', 'fetching', 'visited', 'failed', 'skipped')),
  depth smallint not null default 0 check (depth between 0 and 10),
  first_seen_at timestamptz not null default now(),
  last_seen_at timestamptz not null default now(),
  last_attempt_at timestamptz,
  last_fetched_at timestamptz,
  attempts integer not null default 0 check (attempts >= 0),
  final_url text,
  content_type text,
  http_status integer,
  content_hash text,
  last_error text,
  last_run_id uuid references public.crawl_runs(run_id) on delete set null,
  updated_at timestamptz not null default now()
);

create index knowledge_pages_pending_idx
  on public.knowledge_pages (first_seen_at, depth)
  where status = 'pending';

create index knowledge_pages_status_fetched_idx
  on public.knowledge_pages (status, last_fetched_at nulls first);

create index knowledge_pages_last_seen_idx
  on public.knowledge_pages (last_seen_at desc);

create table public.knowledge_links (
  source_url text not null check (length(btrim(source_url)) > 0),
  target_url text not null check (length(btrim(target_url)) > 0),
  first_seen_at timestamptz not null default now(),
  last_seen_at timestamptz not null default now(),
  discovered_in_run_id uuid references public.crawl_runs(run_id) on delete set null,
  primary key (source_url, target_url),
  check (source_url <> target_url)
);

create index knowledge_links_target_idx
  on public.knowledge_links (target_url);

create table public.knowledge_chunks (
  chunk_id uuid primary key default gen_random_uuid(),
  source_url text not null check (length(btrim(source_url)) > 0),
  chunk_number integer not null check (chunk_number >= 0),
  title text not null default '',
  content text not null check (length(btrim(content)) > 0),
  fetched_at timestamptz not null,
  pdf_page integer check (pdf_page is null or pdf_page > 0),
  content_hash text,
  search_vector tsvector generated always as (
    setweight(to_tsvector('english'::regconfig, coalesce(title, '')), 'A') ||
    setweight(to_tsvector('english'::regconfig, coalesce(content, '')), 'B')
  ) stored,
  created_at timestamptz not null default now(),
  unique (source_url, chunk_number)
);

create index knowledge_chunks_search_idx
  on public.knowledge_chunks using gin (search_vector);

create index knowledge_chunks_source_idx
  on public.knowledge_chunks (source_url, chunk_number);

create index knowledge_chunks_fetched_idx
  on public.knowledge_chunks (fetched_at desc);

comment on table public.crawl_runs is
  'History and summary for each scheduled or manually started website crawl.';
comment on table public.knowledge_pages is
  'Shared URL queue and latest fetch status for public IIT KGP pages and PDFs.';
comment on table public.knowledge_links is
  'Observed links between pages, including links that are not currently queued.';
comment on table public.knowledge_chunks is
  'Extracted page/PDF text split into searchable chunks with source citations.';

-- Only trusted backend processes should read or modify the shared knowledge index.
alter table public.crawl_runs enable row level security;
alter table public.knowledge_pages enable row level security;
alter table public.knowledge_links enable row level security;
alter table public.knowledge_chunks enable row level security;

revoke all on public.crawl_runs, public.knowledge_pages,
  public.knowledge_links, public.knowledge_chunks from anon, authenticated;

grant select, insert, update, delete on public.crawl_runs,
  public.knowledge_pages, public.knowledge_links, public.knowledge_chunks
  to service_role;
