-- Tenant-scoped hybrid email retrieval. The explicit p_user_id predicate is
-- required because the server uses service_role, which bypasses RLS.
create or replace function public.search_email(
  p_user_id uuid,
  p_query_text text,
  p_query_embedding extensions.vector(1536),
  p_match_count integer default 30,
  p_embedding_model text default null,
  p_sender text default null,
  p_date_from timestamptz default null,
  p_date_to timestamptz default null
)
returns table (
  chunk_id uuid,
  message_id text,
  thread_id text,
  subject text,
  sender text,
  sent_at timestamptz,
  labels text[],
  content text,
  score real
)
language sql
stable
security invoker
set search_path = public, extensions
as $$
  with params as (
    select websearch_to_tsquery('english', coalesce(p_query_text, '')) as terms,
           least(greatest(coalesce(p_match_count, 30), 1), 100) as wanted
  ),
  scoped_chunks as not materialized (
    select e.*
    from public.email_chunks e
    join public.gmail_sync_state s on s.user_id = e.user_id
    where e.user_id = p_user_id
      and s.status <> 'disabled'
      and (p_sender is null or e.sender ilike '%' || p_sender || '%')
      and (p_date_from is null or e.sent_at >= p_date_from)
      and (p_date_to is null or e.sent_at <= p_date_to)
  ),
  keyword_hits as (
    select e.id as chunk_id,
           row_number() over (
             order by ts_rank_cd(e.search_vector, p.terms) desc, e.sent_at desc nulls last
           ) as position
    from scoped_chunks e cross join params p
    where numnode(p.terms) > 0 and e.search_vector @@ p.terms
    order by ts_rank_cd(e.search_vector, p.terms) desc, e.sent_at desc nulls last
    limit 100
  ),
  vector_hits as (
    select e.id as chunk_id,
           row_number() over (order by e.embedding <=> p_query_embedding) as position
    from scoped_chunks e
    where p_query_embedding is not null
      and e.embedding is not null
      and (p_embedding_model is null or e.embedding_model = p_embedding_model)
    order by e.embedding <=> p_query_embedding
    limit 100
  ),
  fused as (
    select hits.chunk_id, sum(1.0 / (60 + hits.position))::real as rrf_score
    from (
      select chunk_id, position from keyword_hits
      union all
      select chunk_id, position from vector_hits
    ) hits
    group by hits.chunk_id
  )
  select e.id, e.message_id, e.thread_id, e.subject, e.sender,
         e.sent_at, e.labels, e.content, fused.rrf_score
  from fused join scoped_chunks e on e.id = fused.chunk_id
  order by fused.rrf_score desc, e.sent_at desc nulls last
  limit (select wanted from params);
$$;

revoke all on function public.search_email(
  uuid, text, extensions.vector, integer, text, text, timestamptz, timestamptz
) from public, anon, authenticated;
grant execute on function public.search_email(
  uuid, text, extensions.vector, integer, text, text, timestamptz, timestamptz
) to service_role;
