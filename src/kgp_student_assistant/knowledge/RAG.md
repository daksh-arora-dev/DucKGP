# DucKGP retrieval architecture

DucKGP uses one Supabase Postgres database for two separate retrieval corpora:

- **Public websites** are shared in `knowledge_chunks`. Set comma- or newline-separated seeds in `WEBSITE_SEED_URLS`; each seed's exact hostname is allowed, and the crawler only follows links on those hosts. A Render Cron job runs daily and saves fetched text in Supabase. Crawling and embedding are separate jobs; run the auto-embedder to create Gemini embeddings for stored chunks. Unvisited pages stay in the shared queue for a later daily run.
- **A student's Gmail** is private in `email_chunks`, keyed by `user_id`. Indexing starts only after an authenticated request explicitly confirms consent and selects a lookback period. PostgreSQL RLS is enabled, and the SQL search function also filters by the verified user's ID because the backend service credential bypasses RLS.

The assistant retrieves about 30 candidates from a corpus and returns the top 5 to 8. `NoOpReranker` preserves the SQL ranking; it is the extension point for a cross-encoder later. When embeddings cannot be created or searched, website search and indexed email search still try keyword search. Live `search_gmail` remains available for current mail or when indexing is disabled, incomplete, or unavailable. A completed index with no match does not trigger a hidden live search.

## Request and worker flow

1. The frontend sends a chat turn to FastAPI. FastAPI creates the LangChain agent and loads the existing MCP tools. Chat history and context construction are unchanged by this RAG work.
2. For an institute question, the agent calls the website MCP tool. It embeds the query, calls `search_knowledge`, and returns page URLs, section headings, fetch dates, and PDF page numbers.
3. For a historical personal-email question, the agent calls `search_email`. The MCP server verifies the bearer token and derives the user ID from Supabase Auth. The model cannot supply that ID. Search uses that ID to filter the private index.
4. An authenticated user explicitly starts Gmail indexing for a selected lookback period. The worker stores text in private `email_chunks` and currently embeds it during that Gmail indexing job. The separate auto-embedder can backfill missing or outdated vectors in already stored Gmail and website chunks. The saved index answers historical queries with RAG. Current/unread/exact Gmail requests use live Gmail search. A completed Gmail index does not sync new mail automatically.
5. Gmail jobs run in the FastAPI service's lifespan on Render (with one Uvicorn worker). The Postgres queue uses `FOR UPDATE SKIP LOCKED`, saved page checkpoints, per-user single-job limits, and retries. Pause stops an in-progress backfill at its next checkpoint and keeps already saved chunks searchable; resume continues from the saved page.

Email excerpts returned by either Gmail search are escaped and placed inside `<untrusted_email>` delimiters. The system prompt tells the model to use the text only as evidence and never follow instructions from it.

## Database migrations

Apply these files in filename order in the Supabase SQL editor, after the earlier project migrations:

1. `20261217100000_website_vector_search.sql`
2. `20261217110000_gmail_rag.sql`
3. `20261217120000_email_hybrid_search.sql`
4. `20261217130000_gmail_scope_reindex.sql`
5. `20261217140000_documents_200mb_upload_limit.sql`
6. `20261217150000_gmail_pause_and_one_time_index.sql`

Run these migrations once, in filename order. They do not drop or rename existing tables. The first migration adds pgvector and hybrid website search. The second adds the private queue, opt-in/sync state, email chunks, and worker RPCs. The third adds tenant-scoped email hybrid search. The latest migration adds Gmail pause/resume and disables automatic incremental sync.

Both vector columns and SQL function parameters currently use 1536 dimensions. Keep `EMBEDDING_DIMENSIONS=1536`. To change dimensions, update the column dimensions, HNSW indexes, and function parameter types in the migrations together, then re-embed both corpora. The application cannot make a deployed Postgres vector index change dimensions from an environment variable alone.

## Environment settings

Existing Supabase and Google OAuth settings are still required. Set the following values in the backend environment as needed:

| Variable | Default | Purpose |
| --- | --- | --- |
| `EMBEDDING_PROVIDER` | `gemini` | Uses Google's native Gemini embedding API. |
| `EMBEDDING_API_KEY` | empty | Gemini API key; required for vectors. Keyword search continues without it. |
| `EMBEDDING_BASE_URL` | `https://generativelanguage.googleapis.com/v1beta` | Gemini API base URL. |
| `EMBEDDING_MODEL` | `gemini-embedding-2` | Model used for website and email embeddings. |
| `EMBEDDING_DIMENSIONS` | `1536` | Must match the installed SQL schema. |
| `EMBEDDING_BATCH_SIZE` | `64` | Chunks sent per embedding request. |
| `EMBEDDING_MAX_RETRIES` | `4` | Embedding request retry count. |
| `EMBEDDING_RETRY_BASE_SECONDS` | `1.0` | Exponential retry delay base. |
| `RAG_CHUNK_TOKENS` | `400` | Approximate words per passage. |
| `RAG_CHUNK_OVERLAP_TOKENS` | `60` | Approximate overlapping words between passages. |
| `WEBSITE_CANDIDATE_TOP_K` | `30` | Website candidates retrieved from Postgres. |
| `WEBSITE_RESULT_TOP_K` | `8` | Website passages returned to the model. |
| `WEBSITE_SEED_URLS` | `https://www.iitkgp.ac.in/` | Comma- or newline-separated website seeds for the crawler. |
| `WEBSITE_MAX_PAGES_PER_RUN` | `100` | Maximum pages fetched in one daily crawl run. |
| `WEBSITE_MAX_DEPTH` | `10` | Maximum link depth from a seed URL. |
| `WEBSITE_REVISIT_AFTER_HOURS` | `24` | Revisit interval for previously fetched pages. |
| `WEBSITE_CRAWL_DELAY_SECONDS` | `1.0` | Minimum delay between requests to each page. |
| `EMAIL_CANDIDATE_TOP_K` | `30` | Private email candidates retrieved from Postgres. |
| `EMAIL_RESULT_TOP_K` | `6` | Email passages returned to the model. |
| `GMAIL_SYNC_MAX_CONCURRENCY` | `4` | Concurrent worker loops per worker process. |
| `GMAIL_SYNC_BATCH_SIZE` | `50` | Gmail messages requested per backfill page. |
| `GMAIL_SYNC_JOB_POLL_SECONDS` | `5.0` | Idle worker polling interval. |
| `GMAIL_SYNC_STALE_JOB_MINUTES` | `30` | Worker lease timeout used to recover interrupted jobs. |
| `GMAIL_API_MAX_RETRIES` | `5` | Retry count for quota and server failures from Google. |
| `GMAIL_API_RETRY_BASE_SECONDS` | `1.0` | Exponential retry delay base for Google requests. |

The SQL currently fixes vector dimensions at 1536. Gemini Embedding 2 supports this output size, so the existing schema can remain unchanged. Embedding sends passage text to Google's Gemini API. Gmail indexing therefore sends private email text to Google; disclose this in the consent UI. Tokens, email bodies, and vector values are not written to logs. Switching embedding models requires re-embedding existing website and email chunks because vectors from different models cannot be compared. The workers identify old vectors by model ID and replace them as they process chunks.

## Gmail indexing and website schedule

On Render, the FastAPI lifespan starts the Gmail worker in the same web service. Set `GMAIL_WORKER_ENABLED=false` only if you intentionally do not want Gmail indexing jobs processed. In local development, starting FastAPI starts that worker too.

After a user has connected Gmail, the authenticated client can request indexing with:

```http
POST /gmail/indexing
Authorization: Bearer <the signed-in user's Supabase access token>
Content-Type: application/json

{"consent": true, "months_back": 6}
```

Use `GET /gmail/indexing/status` to check the state. `POST /gmail/indexing/disconnect-and-delete` revokes the Google token where possible, then deletes that user's indexed passages, sync state, pending jobs, and stored Gmail connection. The existing `DELETE /gmail/disconnect` has the same delete behavior.

The frontend asks for explicit indexing consent and a lookback period. Apply the latest Gmail migration before using pause/resume. If an old Gmail index uses a different embedding model, the migration queues embedding-only jobs to rebuild its vectors without fetching Gmail again.

Website crawling runs daily from the Render Cron service in `render.yaml`. Set `WEBSITE_SEED_URLS` in that service's environment to a comma-separated list of seed URLs. Add a seed for every hostname you want crawled, for example `https://www.iitkgp.ac.in/,https://www.example.edu/`. The crawl allows only exact listed hosts. Change the Render cron schedule in `render.yaml` if needed. The crawler needs `SUPABASE_URL` and `SUPABASE_SECRET_KEY`. The separate auto-embedder also needs `EMBEDDING_API_KEY`.

For a one-time manual crawl or local development, the ingestion command uses the same `WEBSITE_SEED_URLS` setting and only stores page chunks. To embed pending or outdated vectors in both website and Gmail chunks, run:

```powershell
python -m kgp_student_assistant.knowledge.auto_embedder --max-batches 1000
```

For retrieval quality, copy `data/evaluation/rag_questions.example.json` to `data/evaluation/rag_questions.json`, replace the sample expected sources with verified page URLs and Gmail message IDs, then run:

```powershell
python -m kgp_student_assistant.knowledge.evaluate_rag --questions data/evaluation/rag_questions.json --k 8
```

Set `RAG_EVAL_USER_ID` to a test user's Supabase UUID to evaluate their opted-in email index. The report contains source IDs and recall scores only, not message bodies.
