-- Gmail backfills are opt-in, one-time jobs. Pause preserves indexed rows.
alter table public.jobs drop constraint if exists jobs_status_check;
alter table public.jobs add constraint jobs_status_check
  check (status in ('queued', 'running', 'succeeded', 'failed', 'cancelled'));

alter table public.gmail_sync_state drop constraint if exists gmail_sync_state_status_check;
alter table public.gmail_sync_state add constraint gmail_sync_state_status_check
  check (status in ('queued', 'backfilling', 'syncing', 'active', 'indexed', 'paused', 'failed', 'disabled'));

update public.gmail_sync_state set status = 'indexed', updated_at = now()
where status = 'active';

update public.jobs set status = 'cancelled', finished_at = now(), updated_at = now(),
  last_error = 'Automatic incremental Gmail sync has been disabled.'
where job_type = 'gmail_sync' and status = 'queued'
  and payload->>'mode' = 'incremental';

-- Existing indexed mail may predate the selected embedding model. Re-embed its
-- saved passages without fetching messages from Gmail again.
insert into public.jobs (job_type, user_id, payload, status)
select 'gmail_sync', s.user_id, '{"mode":"embed_only"}'::jsonb, 'queued'
from public.gmail_sync_state s
where s.status = 'indexed'
  and exists (
    select 1 from public.email_chunks e where e.user_id = s.user_id
      and (e.embedding is null or e.embedding_content_hash is distinct from e.content_hash
        or e.embedding_model is distinct from 'gemini:gemini-embedding-2:1536')
  )
  and not exists (
    select 1 from public.jobs j where j.user_id = s.user_id and j.job_type = 'gmail_sync'
      and j.status in ('queued', 'running')
  );

-- A stale worker must not mark a deliberately paused or completed index as failed.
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
    and j.status = 'failed' and s.status not in ('active', 'indexed', 'paused', 'disabled');

  return query
    with candidate as (
      select j.id from public.jobs j
      where j.status = 'queued' and j.run_after <= now()
        and j.attempts < j.max_attempts
        and not exists (
          select 1 from public.jobs running
          where running.user_id = j.user_id and running.status = 'running'
        )
        and (
          j.payload->>'mode' = 'embed_only'
          or exists (
            select 1 from public.gmail_sync_state s
            where s.user_id = j.user_id
              and s.status not in ('paused', 'disabled', 'indexed', 'active')
          )
        )
      order by j.run_after, j.created_at
      for update skip locked limit 1
    )
    update public.jobs j set status = 'running', attempts = j.attempts + 1,
      locked_at = now(), started_at = coalesce(j.started_at, now()), updated_at = now()
    from candidate c where j.id = c.id returning j.*;
end;
$$;

create or replace function public.pause_gmail_indexing(p_user_id uuid)
returns text
language plpgsql
security definer
set search_path = public
as $$
declare
  current_status text;
begin
  select status into current_status from public.gmail_sync_state
    where user_id = p_user_id for update;
  if not found then return 'not_enabled'; end if;
  if current_status <> 'disabled' then
    update public.gmail_sync_state set status = 'paused', updated_at = now()
      where user_id = p_user_id;
    update public.jobs set status = 'cancelled', finished_at = now(), locked_at = null,
      updated_at = now(), last_error = null
      where user_id = p_user_id and job_type = 'gmail_sync' and status = 'queued';
  end if;
  return 'paused';
end;
$$;

create or replace function public.resume_gmail_indexing(p_user_id uuid)
returns table (job_id uuid, job_status text)
language plpgsql
security definer
set search_path = public
as $$
declare
  state_row public.gmail_sync_state%rowtype;
  new_job_id uuid;
begin
  select * into state_row from public.gmail_sync_state
    where user_id = p_user_id for update;
  if not found then raise exception 'Gmail indexing has not been started'; end if;
  if state_row.status <> 'paused' then raise exception 'Gmail indexing is not paused'; end if;
  if exists (select 1 from public.jobs where user_id = p_user_id
      and job_type = 'gmail_sync' and status = 'running') then
    raise exception using errcode = '55000', message = 'Gmail worker is still stopping';
  end if;
  update public.jobs set status = 'cancelled', finished_at = now(), locked_at = null,
    updated_at = now(), last_error = null
    where user_id = p_user_id and job_type = 'gmail_sync' and status = 'queued';
  update public.gmail_sync_state set status = 'queued', last_error = null, updated_at = now()
    where user_id = p_user_id;
  insert into public.jobs (job_type, user_id, payload, status)
    values ('gmail_sync', p_user_id, '{"mode":"backfill"}'::jsonb, 'queued')
    returning id into new_job_id;
  return query select new_job_id, 'queued'::text;
end;
$$;

-- Keep old callers from accidentally re-enabling a periodic sync loop.
create or replace function public.queue_next_gmail_sync(p_user_id uuid, p_run_after timestamptz)
returns uuid
language sql
security definer
set search_path = public
as $$ select null::uuid; $$;

create or replace function public.upsert_gmail_email_chunks(p_user_id uuid, p_items jsonb)
returns integer
language plpgsql
security invoker
set search_path = public
as $$
declare upserted_count integer;
begin
  if jsonb_typeof(p_items) is distinct from 'array' then
    raise exception 'email chunks must be a JSON array';
  end if;
  perform 1 from public.gmail_sync_state s
    where s.user_id = p_user_id and s.status not in ('disabled', 'paused') for key share;
  if not found then return 0; end if;
  insert into public.email_chunks as existing (
    user_id, message_id, thread_id, chunk_index, subject, sender, recipients,
    sent_at, labels, content, content_hash
  )
  select p_user_id, item->>'message_id', coalesce(item->>'thread_id', ''),
    (item->>'chunk_index')::integer, coalesce(item->>'subject', ''), coalesce(item->>'sender', ''),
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
  p_user_id uuid, p_limit integer default 50, p_embedding_model text default null
)
returns table (chunk_id uuid, content_hash text, subject text, sender text, content text)
language sql stable security invoker set search_path = public
as $$
  select e.id, e.content_hash, e.subject, e.sender, e.content
  from public.email_chunks e join public.gmail_sync_state s on s.user_id = e.user_id
  where e.user_id = p_user_id and s.status not in ('disabled', 'paused')
    and (e.embedding is null or e.embedding_content_hash is distinct from e.content_hash
      or e.embedding_model is distinct from p_embedding_model)
  order by e.sent_at desc nulls last, e.id
  limit least(greatest(coalesce(p_limit, 50), 1), 500);
$$;

create or replace function public.save_email_chunk_embeddings(p_user_id uuid, p_items jsonb)
returns integer
language plpgsql security invoker set search_path = public
as $$
declare item jsonb; changed integer := 0; item_changed integer;
begin
  perform 1 from public.gmail_sync_state s
    where s.user_id = p_user_id and s.status not in ('disabled', 'paused') for key share;
  if not found then return 0; end if;
  if jsonb_typeof(p_items) is distinct from 'array' then
    raise exception 'email embeddings must be a JSON array';
  end if;
  for item in select value from jsonb_array_elements(p_items) loop
    update public.email_chunks e set
      embedding = (item->>'embedding')::extensions.vector(1536),
      embedding_model = item->>'embedding_model',
      embedding_content_hash = item->>'content_hash'
    where e.id = (item->>'chunk_id')::uuid and e.user_id = p_user_id
      and e.content_hash = item->>'content_hash';
    get diagnostics item_changed = row_count;
    changed := changed + item_changed;
  end loop;
  return changed;
end;
$$;

revoke all on function public.pause_gmail_indexing(uuid) from public, anon, authenticated;
revoke all on function public.resume_gmail_indexing(uuid) from public, anon, authenticated;
grant execute on function public.pause_gmail_indexing(uuid) to service_role;
grant execute on function public.resume_gmail_indexing(uuid) to service_role;
