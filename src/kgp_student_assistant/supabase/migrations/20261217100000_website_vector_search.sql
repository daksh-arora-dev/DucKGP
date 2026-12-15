-- Hybrid website retrieval. Existing keyword search remains available as fallback.
create extension if not exists vector with schema extensions;

alter table public.knowledge_chunks
  add column if not exists section text not null default '';
alter table public.knowledge_chunks
  add column if not exists embedding extensions.vector(1536);
alter table public.knowledge_chunks
  add column if not exists embedding_model text;
alter table public.knowledge_chunks
  add column if not exists embedding_content_hash text;

-- Include section headings in the existing full-text index.
drop index if exists public.knowledge_chunks_search_idx;
alter table public.knowledge_chunks drop column if exists search_vector;
alter table public.knowledge_chunks
  add column search_vector tsvector generated always as (
    setweight(to_tsvector('english'::regconfig, coalesce(title, '')), 'A') ||
    setweight(to_tsvector('english'::regconfig, coalesce(section, '')), 'A') ||
    setweight(to_tsvector('english'::regconfig, coalesce(content, '')), 'B')
  ) stored;
create index if not exists knowledge_chunks_search_idx
  on public.knowledge_chunks using gin (search_vector);
create index if not exists knowledge_chunks_embedding_hnsw_idx
  on public.knowledge_chunks using hnsw (embedding extensions.vector_cosine_ops)
  where embedding is not null;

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
  if jsonb_array_length(p_chunks) = 0 then
    return 0;
  end if;
  delete from public.knowledge_chunks where source_url = p_source_url;
  insert into public.knowledge_chunks (
    source_url, chunk_number, title, section, content, fetched_at, pdf_page, content_hash
  )
  select p_source_url,
         (chunk->>'chunk_number')::integer,
         coalesce(chunk->>'title', ''),
         coalesce(chunk->>'section', ''),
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

revoke all on function public.replace_knowledge_source_chunks(text, jsonb)
  from public, anon, authenticated;
grant execute on function public.replace_knowledge_source_chunks(text, jsonb)
  to service_role;

-- Used by both the crawl worker and the one-off backfill. A changed chunk hash
-- or model is re-embedded even if an older embedding is present.
create or replace function public.get_knowledge_chunks_to_embed(
  p_limit integer default 64,
  p_embedding_model text default null
)
returns table (
  chunk_id uuid,
  content_hash text,
  title text,
  section text,
  content text
)
language sql
stable
security invoker
set search_path = public
as $$
  select k.chunk_id, k.content_hash, k.title, k.section, k.content
  from public.knowledge_chunks k
  where k.content_hash is not null
    and (
      k.embedding is null
      or k.embedding_content_hash is distinct from k.content_hash
      or k.embedding_model is distinct from p_embedding_model
    )
  order by k.fetched_at desc, k.source_url, k.chunk_number
  limit least(greatest(coalesce(p_limit, 64), 1), 500);
$$;

create or replace function public.save_knowledge_chunk_embeddings(p_items jsonb)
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
  if jsonb_typeof(p_items) is distinct from 'array' then
    raise exception 'embedding items must be a JSON array';
  end if;
  for item in select value from jsonb_array_elements(p_items)
  loop
    update public.knowledge_chunks k
    set embedding = (item->>'embedding')::extensions.vector(1536),
        embedding_model = item->>'embedding_model',
        embedding_content_hash = item->>'content_hash'
    where k.chunk_id = (item->>'chunk_id')::uuid
      and k.content_hash = item->>'content_hash';
    get diagnostics item_changed = row_count;
    changed := changed + item_changed;
  end loop;
  return changed;
end;
$$;

create or replace function public.search_knowledge(
  p_query_text text,
  p_query_embedding extensions.vector(1536),
  p_match_count integer default 8,
  p_embedding_model text default null
)
returns table (
  chunk_id uuid,
  title text,
  section text,
  content text,
  source_url text,
  fetched_at timestamptz,
  pdf_page integer,
  score real
)
language sql
stable
security invoker
set search_path = public, extensions
as $$
  with params as (
    select websearch_to_tsquery('english', coalesce(p_query_text, '')) as terms,
           least(greatest(coalesce(p_match_count, 8), 1), 100) as wanted
  ),
  keyword_hits as (
    select k.chunk_id,
           row_number() over (
             order by ts_rank_cd(k.search_vector, p.terms) desc, k.fetched_at desc
           ) as position
    from public.knowledge_chunks k cross join params p
    where numnode(p.terms) > 0 and k.search_vector @@ p.terms
    order by ts_rank_cd(k.search_vector, p.terms) desc, k.fetched_at desc
    limit 100
  ),
  vector_hits as (
    select k.chunk_id,
           row_number() over (order by k.embedding <=> p_query_embedding) as position
    from public.knowledge_chunks k
    where p_query_embedding is not null
      and k.embedding is not null
      and (p_embedding_model is null or k.embedding_model = p_embedding_model)
    order by k.embedding <=> p_query_embedding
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
  select k.chunk_id, k.title, k.section, k.content, k.source_url,
         k.fetched_at, k.pdf_page, fused.rrf_score
  from fused join public.knowledge_chunks k using (chunk_id)
  order by fused.rrf_score desc, k.fetched_at desc
  limit (select wanted from params);
$$;

revoke all on function public.get_knowledge_chunks_to_embed(integer, text)
  from public, anon, authenticated;
revoke all on function public.save_knowledge_chunk_embeddings(jsonb)
  from public, anon, authenticated;
revoke all on function public.search_knowledge(text, extensions.vector, integer, text)
  from public, anon, authenticated;
grant execute on function public.get_knowledge_chunks_to_embed(integer, text) to service_role;
grant execute on function public.save_knowledge_chunk_embeddings(jsonb) to service_role;
grant execute on function public.search_knowledge(text, extensions.vector, integer, text)
  to service_role;
