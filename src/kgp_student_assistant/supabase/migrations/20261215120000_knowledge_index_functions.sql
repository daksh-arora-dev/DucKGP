-- Atomic source replacement and ranked full-text search for website chunks.

create or replace function public.replace_knowledge_source_chunks(
  p_source_url text,
  p_chunks jsonb
)
returns integer
language plpgsql
security invoker
set search_path = public
as $$
declare
  inserted_count integer;
begin
  if p_source_url is null or length(btrim(p_source_url)) = 0 then
    raise exception 'source URL must not be blank';
  end if;
  if jsonb_typeof(p_chunks) is distinct from 'array' then
    raise exception 'chunks must be a JSON array';
  end if;
  -- Do not erase a previously indexed source if extraction produced no chunks.
  if jsonb_array_length(p_chunks) = 0 then
    return 0;
  end if;

  delete from public.knowledge_chunks where source_url = p_source_url;

  insert into public.knowledge_chunks (
    source_url, chunk_number, title, content, fetched_at, pdf_page, content_hash
  )
  select
    p_source_url,
    (chunk->>'chunk_number')::integer,
    coalesce(chunk->>'title', ''),
    chunk->>'content',
    (chunk->>'fetched_at')::timestamptz,
    nullif(chunk->>'pdf_page', '')::integer,
    nullif(chunk->>'content_hash', '')
  from jsonb_array_elements(p_chunks) as item(chunk)
  where length(btrim(coalesce(chunk->>'content', ''))) > 0;

  get diagnostics inserted_count = row_count;
  return inserted_count;
end;
$$;

create or replace function public.search_knowledge_chunks(
  p_query text,
  p_limit integer default 50
)
returns table (
  chunk_id uuid,
  title text,
  content text,
  source_url text,
  fetched_at timestamptz,
  pdf_page integer,
  rank real
)
language sql
stable
security invoker
set search_path = public
as $$
  with query as (
    select websearch_to_tsquery('english', coalesce(p_query, '')) as terms
  )
  select
    chunks.chunk_id,
    chunks.title,
    chunks.content,
    chunks.source_url,
    chunks.fetched_at,
    chunks.pdf_page,
    ts_rank_cd(chunks.search_vector, query.terms) as rank
  from public.knowledge_chunks as chunks
  cross join query
  where numnode(query.terms) > 0
    and chunks.search_vector @@ query.terms
  order by rank desc, chunks.fetched_at desc
  limit least(greatest(coalesce(p_limit, 50), 1), 100);
$$;

revoke all on function public.replace_knowledge_source_chunks(text, jsonb)
  from public, anon, authenticated;
revoke all on function public.search_knowledge_chunks(text, integer)
  from public, anon, authenticated;

grant execute on function public.replace_knowledge_source_chunks(text, jsonb)
  to service_role;
grant execute on function public.search_knowledge_chunks(text, integer)
  to service_role;
