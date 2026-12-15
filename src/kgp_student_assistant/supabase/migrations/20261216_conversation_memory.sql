-- Private, backend-managed conversation and user memory for the assistant.
create table public.conversation_contexts (
  conversation_id uuid primary key references public.conversations(id) on delete cascade,
  user_id uuid not null references auth.users(id) on delete cascade,
  short_context jsonb not null default '{"session_summary":"","active_task":"","open_threads":[],"recent_facts":[],"user_corrections":[],"last_exchange":{"user_message":"","assistant_reply_gist":""}}'::jsonb,
  updated_at timestamptz not null default now()
);

create index conversation_contexts_user_idx
  on public.conversation_contexts (user_id, updated_at desc);

create table public.user_contexts (
  user_id uuid primary key references auth.users(id) on delete cascade,
  version integer not null default 0 check (version >= 0),
  profile jsonb not null default '{"identity":[],"goals":[],"preferences":[],"skills_and_background":[],"constraints":[],"recurring_topics":[],"other_facts":[]}'::jsonb,
  archive jsonb not null default '[]'::jsonb check (jsonb_typeof(archive) = 'array'),
  updated_at timestamptz not null default now()
);

alter table public.conversation_contexts enable row level security;
alter table public.user_contexts enable row level security;

revoke all on public.conversation_contexts, public.user_contexts from anon, authenticated;
grant all on public.conversation_contexts, public.user_contexts to service_role;
