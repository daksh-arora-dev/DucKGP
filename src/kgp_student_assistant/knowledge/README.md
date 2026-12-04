# Official IIT KGP website retrieval

The chat agent uses `search_iitkgp_website` through the existing MCP connection.
It retrieves passages from a local SQLite FTS5 index, then writes an answer with
source links. Ranking uses BM25 with English stemming and extra weight for titles.
This is keyword retrieval: it needs no embedding model, model download, extra API
key or database server. Paraphrase-only matches may be missed; try concrete keywords.

## Build or refresh the index

From the repository root, after installing the project dependencies:

```powershell
python -m kgp_student_assistant.knowledge.ingest --max-pages 100 --depth 2
```

The command starts at `https://www.iitkgp.ac.in/`. To index a specific section or
PDF, pass its actual website URL with `--url`; repeat that flag for multiple seeds.
Use `--depth 0` to index only the supplied URLs. The command prints source and chunk
counts, skips and per-URL failures. If nothing can be read it exits unsuccessfully
and leaves the existing index untouched.

`RAG_INDEX_PATH` defaults to `data/knowledge/iitkgp.sqlite3`. Run ingestion and the
MCP server from the same directory, or set an absolute path for both processes.
The index is ignored by git. Searches do not crawl or call an LLM. No chat API or
frontend change is required; answers and Markdown source links use the existing flow.
Docker Compose mounts the host's `data/knowledge` directory into the MCP service
read-only. Build the index on the host before starting Compose.

## Refresh behavior and scope

- Fetches public HTML and text-based PDFs on the main domain and its www alias.
  Other subdomains, ERP, authenticated pages and external redirects are excluded.
- Respects robots.txt, with a one-second minimum delay, a 15 MB download limit,
  and bounded depth/page count. Network or robots failures are reported rather
  than bypassed. A missing robots.txt (404) permits crawling.
- Removes common HTML navigation and scripts; splits text into overlapping chunks
  of at most 1,800 characters. PDF results retain page numbers.
- Updates successfully read URLs transactionally. Failed or unvisited URLs keep
  their previous passages and original fetch timestamps. Repeated refreshes do
  not duplicate a source. Deleted pages are **not** automatically purged; delete
  the index and rebuild if a clean snapshot is needed.
- Returns up to ten passages, with at most two per source, including fetch times.
  Fetch times do not establish when a rule was published or which batch it covers.

Coverage depends on supplied seeds and crawl limits. There is no JavaScript
rendering, OCR, automatic refresh schedule or semantic/vector search. Scanned PDFs
and content loaded only by JavaScript need a separate ingestion approach.

Keep extraction, crawling, storage and the MCP wrapper separate when extending this
layer. `WebsiteIndex.search` is the boundary for adding semantic retrieval later.
