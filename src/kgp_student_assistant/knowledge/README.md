# Official IIT KGP website retrieval

The chat agent uses `search_iitkgp_website` through the existing MCP connection.
The tool searches passages stored in the shared Supabase `knowledge_chunks` table
using PostgreSQL full-text search, then returns source links and excerpts. It does
not crawl the live site while a user is chatting and does not use embeddings.
Search with concrete keywords; paraphrase-only matches may be missed.

## Build or refresh the shared index

Apply both migrations to the Supabase project, and set `SUPABASE_URL` and
`SUPABASE_SECRET_KEY` in the backend `.env`:

- `20261215_website_knowledge.sql`
- `20261215120000_knowledge_index_functions.sql`

Then run from the repository root after installing the project dependencies:

```powershell
python -m kgp_student_assistant.knowledge.ingest --max-pages 100 --depth 2
```

The command starts at `https://www.iitkgp.ac.in/`. To index a specific section or
PDF, pass its actual website URL with `--url`; repeat that flag for multiple seeds.
Use `--depth 0` to index only the supplied URLs. After a readable batch, it prints
source and chunk counts, visited URLs, discovered links, pending URLs, skips, and
per-URL failures. If no page can be read, it leaves the existing search chunks
unchanged.

Each successfully extracted page replaces that URL's chunks in Supabase. Pages
that fail or have not yet been visited keep their earlier chunks. Text, title,
source URL, fetch time, PDF page number and a content hash are stored for each
chunk. Postgres builds the English search vector and ranks matching chunks. The
database functions replace one source atomically and perform ranked search.

The Supabase tables and functions are restricted to trusted backend processes.
Keep `SUPABASE_SECRET_KEY` private; do not put it in frontend code. Docker Compose
passes the Supabase URL and secret key to the MCP service. The local ingestion
command reads them from the repository `.env`.

## Crawl behavior and scope

- Fetches public HTML and text-based PDFs on the main domain and its www alias.
  Other subdomains, ERP, authenticated pages and external redirects are excluded.
- Respects robots.txt, with a one-second minimum delay, a 15 MB download limit,
  and bounded depth/page count. Network or robots failures are reported rather
  than bypassed. A missing robots.txt (404) permits crawling.
- Removes common HTML navigation and scripts; splits text into overlapping chunks
  of at most 1,800 characters. PDF results retain page numbers.
- Crawl progress and discovered links are stored centrally in Supabase, so separate
  crawler runs can resume the shared queue. A crawl invocation processes up to
  `--max-pages` pending URLs, then leaves the rest queued for a later run.
- Pages become eligible for re-fetch three hours after their last attempt. The
  three-hour schedule itself is external; this code does not start a scheduler.
- Search returns up to ten passages, with at most two per source. Fetch times do not
  establish when a rule was published or which student batch it applies to.

Coverage depends on supplied seeds and crawl limits. There is no JavaScript
rendering, OCR, automatic refresh schedule or semantic/vector search. Scanned PDFs
and content loaded only by JavaScript need a separate ingestion approach.
