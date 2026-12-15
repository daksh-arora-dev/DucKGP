-- Private Gmail indexing state. All user ids come from verified server auth.
create table if not exists public.jobs (
  id uuid primary key default gen_random_uuid(),
  job_type text not null,
  user_id uuid not null references auth.users(id) on delete cascade,
  payload jsonb not null default '{}'::jsonb check (jsonb_typeof(payload) = 'object'),
  status text not null default 'queued'
    check (status in ('queued', 'running', 'succeeded', 'failed')),
  attempts integer not null default 0 check (attempts >= 0),
  max_attempts integer not null default 8 check (max_attempts between 1 and 20),
  run_after timestamptz not null default now(),
  locked_at timestamptz,
  started_at timestamptz,
  finished_at timestamptz,
  last_error text,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);

create index if not exists jobs_ready_idx
  on public.jobs (run_after, created_at) where status = 'queued';
create unique index if not exists jobs_one_active_gmail_sync_per_user_idx
  on public.jobs (user_id, job_type) where status in ('queued', 'running');

create table if not exists public.gmail_sync_state (
  user_id uuid primary key references auth.users(id) on delete cascade,
  opted_in_at timestamptz not null default now(),
  scope_months integer not null check (scope_months between 1 and 120),
  status text not null default 'queued'
    check (status in ('queued', 'backfilling', 'syncing', 'active', 'failed', 'disabled')),
  history_id text,
  backfill_page_token text,
  last_synced_at timestamptz,
  last_error text,
  updated_at timestamptz not null default now()
);

create table if not exists public.email_chunks (
  id uuid primary key default gen_random_uuid(),
  user_id uuid not null references auth.users(id) on delete cascade,
  message_id text not null,
  thread_id text not null default '',
  chunk_index integer not null check (chunk_index >= 0),
  subject text not null default '',
  sender text not null default '',
  recipients text[] not null default '{}',
  sent_at timestamptz,
  labels text[] not null default '{}',
  content text not null check (length(btrim(content)) > 0),
  content_hash text not null,
  embedding extensions.vector(1536),
  embedding_model text,
  embedding_content_hash text,
  search_vector tsvector generated always as (
    setweight(to_tsvector('english'::regconfig, coalesce(subject, '')), 'A') ||
    setweight(to_tsvector('english'::regconfig, coalesce(sender, '')), 'A') ||
    setweight(to_tsvector('english'::regconfig, coalesce(content, '')), 'B')
  ) stored,
  created_at timestamptz not null default now(),
  unique (user_id, message_id, chunk_index)
);

create index if not exists email_chunks_user_sent_idx
  on public.email_chunks (user_id, sent_at desc);
create index if not exists email_chunks_sender_idx
  on public.email_chunks (user_id, lower(sender));
create index if not exists email_chunks_search_idx
  on public.email_chunks using gin (search_vector);
create index if not exists email_chunks_embedding_hnsw_idx
  on public.email_chunks using hnsw (embedding extensions.vector_cosine_ops)
  where embedding is not null;
create index if not exists email_chunks_pending_embedding_idx
  on public.email_chunks (user_id, created_at)
  where embedding is null;

alter table public.jobs enable row level security;
alter table public.gmail_sync_state enable row level security;
alter table public.email_chunks enable row level security;
revoke all on public.jobs, public.gmail_sync_state, public.email_chunks
  from anon, authenticated;
grant select, insert, update, delete on public.jobs,
  public.gmail_sync_state, public.email_chunks to service_role;

drop policy if exists "user owns gmail jobs" on public.jobs;
create policy "user owns gmail jobs" on public.jobs for all to authenticated
  using (auth.uid() = user_id) with check (auth.uid() = user_id);
drop policy if exists "user owns gmail sync state" on public.gmail_sync_state;
create policy "user owns gmail sync state" on public.gmail_sync_state for all to authenticated
  using (auth.uid() = user_id) with check (auth.uid() = user_id);
drop policy if exists "user owns email chunks" on public.email_chunks;
create policy "user owns email chunks" on public.email_chunks for all to authenticated
  using (auth.uid() = user_id) with check (auth.uid() = user_id);

-- Atomically enqueue a user-requested full backfill. The API passes only the
-- user id returned by require_user_id, never one supplied by the browser body.
create or replace function public.start_gmail_indexing(p_user_id uuid, p_scope_months integer)
returns table (job_id uuid, job_status text)
language plpgsql
security definer
set search_path = public
as $$
declare
  active_job public.jobs%rowtype;
  new_job_id uuid;
begin
  if p_scope_months < 1 or p_scope_months > 120 then
    raise exception 'scope months must be between 1 and 120';
  end if;
  select * into active_job from public.jobs
  where user_id = p_user_id and job_type = 'gmail_sync'
    and status in ('queued', 'running')
  order by created_at desc limit 1;
  if found then
    return query select active_job.id, active_job.status;
    return;
  end if;
  insert into public.gmail_sync_state (user_id, scope_months, status, history_id,
    backfill_page_token, last_error, opted_in_at, updated_at)
  values (p_user_id, p_scope_months, 'queued', null, null, null, now(), now())
  on conflict (user_id) do update set
    scope_months = excluded.scope_months,
    status = 'queued', history_id = null,
    backfill_page_token = null, last_error = null,
    opted_in_at = now(), updated_at = now();
  insert into public.jobs (job_type, user_id, payload, status)
  values ('gmail_sync', p_user_id, '{"mode":"backfill"}'::jsonb, 'queued')
  returning id into new_job_id;
  return query select new_job_id, 'queued'::text;
end;
$$;

-- Claim exactly one ready job per call. Row locking prevents competing worker
-- processes from claiming the same job; the predicate enforces one active job
-- for a user. Stale locks are returned to the queue after a worker crash.
create or replace function public.claim_next_gmail_job(p_stale_minutes integer default 30)
returns setof public.jobs
language plpgsql
security definer
set search_path = public
as $$
begin
  update public.jobs set
    status = case when attempts >= max_attempts then 'failed' else 'queued' end,
    locked_at = null,
    finished_at = case when attempts >= max_attempts then now() else null end,
    run_after = now(),
    last_error = coalesce(last_error, 'Worker lease expired; job returned to queue.'),
    updated_at = now()
  where status = 'running'
    and locked_at < now() - make_interval(mins => greatest(p_stale_minutes, 1));

  update public.gmail_sync_state s set
    status = 'failed',
    last_error = coalesce(s.last_error, 'Gmail indexing stopped after the worker lease expired.'),
    updated_at = now()
  from public.jobs j
  where j.user_id = s.user_id and j.job_type = 'gmail_sync'
    and j.status = 'failed' and s.status not in ('active', 'disabled');

  return query
    with candidate as (
      select j.id
      from public.jobs j
      where j.status = 'queued' and j.run_after <= now()
        and j.attempts < j.max_attempts
        and not exists (
          select 1 from public.jobs running
          where running.user_id = j.user_id and running.status = 'running'
        )
      order by j.run_after, j.created_at
      for update skip locked
      limit 1
    )
    update public.jobs j set status = 'running', attempts = j.attempts + 1,
      locked_at = now(), started_at = coalesce(j.started_at, now()), updated_at = now()
    from candidate c where j.id = c.id
    returning j.*;
end;
$$;

create or replace function public.queue_next_gmail_sync(p_user_id uuid, p_run_after timestamptz)
returns uuid
language plpgsql
security definer
set search_path = public
as $$
declare
  new_job_id uuid;
begin
  if not exists (
    select 1 from public.gmail_sync_state s
    where s.user_id = p_user_id and s.status = 'active'
  ) then
    return null;
  end if;
  if exists (
    select 1 from public.jobs j
    where j.user_id = p_user_id and j.job_type = 'gmail_sync'
      and j.status in ('queued', 'running')
  ) then
    return null;
  end if;
  insert into public.jobs (job_type, user_id, payload, status, run_after)
  values ('gmail_sync', p_user_id, '{"mode":"incremental"}'::jsonb, 'queued', p_run_after)
  returning id into new_job_id;
  return new_job_id;
end;
$$;

-- Guard every index write with a lock on the opt-in row. If a disconnect is in
-- progress, it either waits for this transaction and deletes its results, or
-- removes the consent row first and this function writes nothing.
create or replace function public.upsert_gmail_email_chunks(p_user_id uuid, p_items jsonb)
returns integer
language plpgsql
security invoker
set search_path = public
as $$
declare
  upserted_count integer;
begin
  if jsonb_typeof(p_items) is distinct from 'array' then
    raise exception 'email chunks must be a JSON array';
  end if;
  perform 1 from public.gmail_sync_state s
    where s.user_id = p_user_id and s.status <> 'disabled'
    for key share;
  if not found then
    return 0;
  end if;
  insert into public.email_chunks as existing (
    user_id, message_id, thread_id, chunk_index, subject, sender, recipients,
    sent_at, labels, content, content_hash
  )
  select p_user_id,
    item->>'message_id', coalesce(item->>'thread_id', ''),
    (item->>'chunk_index')::integer, coalesce(item->>'subject', ''),
    coalesce(item->>'sender', ''),
    coalesce(array(select jsonb_array_elements_text(item->'recipients')), '{}'::text[]),
    nullif(item->>'sent_at', '')::timestamptz,
    coalesce(array(select jsonb_array_elements_text(item->'labels')), '{}'::text[]),
    item->>'content', item->>'content_hash'
  from jsonb_array_elements(p_items) as chunk(item)
  where length(btrim(coalesce(item->>'content', ''))) > 0
  on conflict (user_id, message_id, chunk_index) do update set
    thread_id = excluded.thread_id, subject = excluded.subject, sender = excluded.sender,
    recipients = excluded.recipients, sent_at = excluded.sent_at, labels = excluded.labels,
    content = excluded.content, content_hash = excluded.content_hash,
    embedding = null, embedding_model = null, embedding_content_hash = null
  where existing.content_hash is distinct from excluded.content_hash;
  get diagnostics upserted_count = row_count;
  return upserted_count;
end;
$$;

create or replace function public.get_email_chunks_to_embed(
  p_user_id uuid,
  p_limit integer default 50,
  p_embedding_model text default null
)
returns table (
  chunk_id uuid,
  content_hash text,
  subject text,
  sender text,
  content text
)
language sql
stable
security invoker
set search_path = public
as $$
  select e.id, e.content_hash, e.subject, e.sender, e.content
  from public.email_chunks e
  join public.gmail_sync_state s on s.user_id = e.user_id
  where e.user_id = p_user_id
    and s.status <> 'disabled'
    and (e.embedding is null or e.embedding_content_hash is distinct from e.content_hash
      or e.embedding_model is distinct from p_embedding_model)
  order by e.sent_at desc nulls last, e.id
  limit least(greatest(coalesce(p_limit, 50), 1), 500);
$$;

create or replace function public.save_email_chunk_embeddings(
  p_user_id uuid,
  p_items jsonb
)
returns integer
language plpgsql
security invoker
set search_path = public
as $$
declare
  item jsonb;
  changed integer := 0;
  item_changed integer;
begin
  perform 1 from public.gmail_sync_state s
    where s.user_id = p_user_id and s.status <> 'disabled'
    for key share;
  if not found then
    return 0;
  end if;
  if jsonb_typeof(p_items) is distinct from 'array' then
    raise exception 'email embeddings must be a JSON array';
  end if;
  for item in select value from jsonb_array_elements(p_items)
  loop
    update public.email_chunks e set
      embedding = (item->>'embedding')::extensions.vector(1536),
      embedding_model = item->>'embedding_model',
      embedding_content_hash = item->>'content_hash'
    where e.id = (item->>'chunk_id')::uuid
      and e.user_id = p_user_id
      and e.content_hash = item->>'content_hash';
    get diagnostics item_changed = row_count;
    changed := changed + item_changed;
  end loop;
  return changed;
end;
$$;

revoke all on function public.start_gmail_indexing(uuid, integer) from public, anon, authenticated;
revoke all on function public.claim_next_gmail_job(integer) from public, anon, authenticated;
revoke all on function public.queue_next_gmail_sync(uuid, timestamptz) from public, anon, authenticated;
revoke all on function public.upsert_gmail_email_chunks(uuid, jsonb) from public, anon, authenticated;
revoke all on function public.get_email_chunks_to_embed(uuid, integer, text) from public, anon, authenticated;
revoke all on function public.save_email_chunk_embeddings(uuid, jsonb) from public, anon, authenticated;
grant execute on function public.start_gmail_indexing(uuid, integer) to service_role;
grant execute on function public.claim_next_gmail_job(integer) to service_role;
grant execute on function public.queue_next_gmail_sync(uuid, timestamptz) to service_role;
grant execute on function public.upsert_gmail_email_chunks(uuid, jsonb) to service_role;
grant execute on function public.get_email_chunks_to_embed(uuid, integer, text) to service_role;
grant execute on function public.save_email_chunk_embeddings(uuid, jsonb) to service_role;

comment on table public.jobs is 'Backend-only resumable job queue for per-user Gmail indexing.';
comment on table public.gmail_sync_state is 'Consent, scope, and resumable Gmail history checkpoints per user.';
comment on table public.email_chunks is 'Private Gmail text passages, searchable only for their owning user.';
