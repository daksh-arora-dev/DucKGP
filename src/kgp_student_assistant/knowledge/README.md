# Website and Gmail retrieval

The website and Gmail corpora are stored as separate tables in Supabase:

- Website text is shared in `knowledge_chunks` and searched with PostgreSQL full-text and vector search.
- Gmail text is stored in `email_chunks` per `user_id`. The Gmail search tool uses that user's indexed passages for historical questions.

See [RAG.md](RAG.md) for the full request flow, migration order, and deployment setup.

## Website ingestion

Set one comma-separated environment variable, `WEBSITE_SEED_URLS`, for the websites to crawl. For example:

```text
WEBSITE_SEED_URLS=https://www.iitkgp.ac.in/,https://www.example.edu/
```

The crawler only follows links on the exact hostnames in the seed list. Add a separate seed for each hostname. It follows `robots.txt`, waits between requests, rejects IP-literal/local hostnames and limits each run to the configured page count and depth. Newly found pages stay in the shared Supabase queue for later runs.

In production, `render.yaml` defines a daily Render Cron job that crawls configured seeds and stores page chunks in Supabase. Crawling does not call Gemini. `WEBSITE_MAX_PAGES_PER_RUN`, `WEBSITE_MAX_DEPTH`, `WEBSITE_REVISIT_AFTER_HOURS`, and `WEBSITE_CRAWL_DELAY_SECONDS` tune the job.

## Embed already-saved chunks

To backfill missing or outdated Gemini embeddings for both `knowledge_chunks` and Gmail `email_chunks`, run this from the repository root:

```powershell
python -m kgp_student_assistant.knowledge.auto_embedder
```

It uses `EMBEDDING_API_KEY`, `SUPABASE_URL`, and `SUPABASE_SECRET_KEY`. Gmail chunks are processed only for users whose Gmail indexing state is `indexed` or `active`; paused or disabled accounts remain untouched. Users with an active Gmail job are skipped to avoid competing with that worker. The command does not fetch new mail or crawl websites. It embeds text already stored in Supabase. The default safety limit is 1,000 batches per corpus or account; if a report says `limit_reached: true`, run the command again to continue.

For a manual run from the repository root:

```powershell
python -m kgp_student_assistant.knowledge.ingest
```

Use `--url https://host.example/path` to override a seed for one run, repeat `--url` to provide more than one, and use `--max-pages` or `--depth` to override that run's limits.
