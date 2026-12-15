-- Keep a newly selected Gmail lookback scope accurate. A fresh backfill replaces
-- the previous indexed window, while duplicate active requests remain no-ops.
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
  perform 1 from public.gmail_connections c
    where c.user_id = p_user_id
    for update;
  if not found then
    raise exception 'Gmail must be connected before indexing';
  end if;

  select * into active_job from public.jobs
  where user_id = p_user_id and job_type = 'gmail_sync'
    and status in ('queued', 'running')
  order by created_at desc limit 1;
  if found then
    return query select active_job.id, active_job.status;
    return;
  end if;

  delete from public.email_chunks where user_id = p_user_id;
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

revoke all on function public.start_gmail_indexing(uuid, integer) from public, anon, authenticated;
grant execute on function public.start_gmail_indexing(uuid, integer) to service_role;
