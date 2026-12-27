# DucKGP

DucKGP is a campus assistant for IIT Kharagpur. It combines a React chat interface with a Python agent that can look up campus information, search indexed websites and search a connected Gmail account.

## What it does

- Chat with an agent powered by LangChain and a model hosted on Groq.
- Search public website pages and text PDFs indexed in Supabase, with source links.
- Find previous question papers through IQPS and look up classroom and professor schedules through MetaKGP data.
- Connect Gmail for live search or explicitly start indexing a chosen period for historical search.
- Save conversations and maintain short and long term conversation memory.

## Architecture

```mermaid
flowchart LR
    UI[React frontend] --> API[FastAPI]
    UI <--> SB[(Supabase)]
    API <--> SB
    API --> AG[LangChain agent / Groq]
    AG <--> MCP[FastMCP tools]
    MCP <--> SB
    MCP --> EXT[IQPS / MetaKGP / Gmail]
    CRAWL[Website crawler] --> SB
    EMB[Separate embedding job] <--> SB
    EMB <--> GEM[Gemini embeddings]
    API --> GW[Gmail indexing worker]
    GW <--> SB
    GW --> GMAIL[Google Gmail API]
    GW --> GEM
```

The browser uses Supabase for sign-in and saved app data. FastAPI coordinates chat and Gmail operations. The agent calls MCP tools when it needs external or indexed information. Supabase stores the public website index and user-specific email chunks separately.

Website crawling saves text first. The separate auto-embedder creates vectors for saved chunks. Gmail indexing currently embeds mail as part of the opted-in indexing job. See [retrieval architecture](src/kgp_student_assistant/knowledge/RAG.md) for details.

## Local setup

Requirements: Python 3.11–3.13, Node.js with npm, a Supabase project and a Groq API key.

From the repository root in PowerShell:

```powershell
git clone https://github.com/daksh-arora-dev/DucKGP.git
cd DucKGP
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -e ".[dev]"
Copy-Item .env.example .env
Copy-Item frontend\.env.example frontend\.env
```

If you already have the repository, start at `python -m venv .venv`.

Fill in the values in the two environment files:

| File | Values |
| --- | --- |
| `.env` | `LLM_API_KEY`, `SUPABASE_URL`, `SUPABASE_PUBLISHABLE_KEY`, `SUPABASE_SECRET_KEY` |
| `frontend/.env` | `VITE_SUPABASE_URL`, `VITE_SUPABASE_PUBLISHABLE_KEY`, `VITE_API_BASE_URL` |
| `.env` (Gmail) | `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, `GOOGLE_REDIRECT_URI`, `GMAIL_ENCRYPTION_KEY`, `GMAIL_FRONTEND_URL` |
| `.env` (embeddings) | `EMBEDDING_API_KEY`; the example includes the default Gemini model and dimensions |

For local development, `VITE_API_BASE_URL` is `http://127.0.0.1:8000`. Configure the Google OAuth redirect URI to match `GOOGLE_REDIRECT_URI` if you use Gmail. Keep real environment files out of Git.

### Database

For a new Supabase project, apply the SQL files in [the migrations folder](src/kgp_student_assistant/supabase/migrations) in filename order using the Supabase SQL editor. If you already applied migrations, check your migration history and apply only the ones still needed.

### Start the app

Open three terminals from the repository root.

**1. MCP server**

```powershell
.\.venv\Scripts\python.exe -m kgp_student_assistant.mcp.server
```

**2. FastAPI**

```powershell
.\.venv\Scripts\python.exe -m uvicorn kgp_student_assistant.api.app:app --reload --port 8000
```

**3. Frontend**

```powershell
cd frontend
npm install
npm run dev
```

Open [http://localhost:5173](http://localhost:5173). The API health endpoint is [http://127.0.0.1:8000/health](http://127.0.0.1:8000/health).

Alternatively, `docker compose up --build` starts the API and MCP services using the root environment file. Start the frontend separately.

## Website crawling and embeddings

Set `WEBSITE_SEED_URLS` in `.env` to a comma-separated list of public seed URLs. The crawler follows links only on the listed hostnames. Page and depth limits are configured with `WEBSITE_MAX_PAGES_PER_RUN` and `WEBSITE_MAX_DEPTH`.

Run one crawl batch:

```powershell
.\.venv\Scripts\python.exe -m kgp_student_assistant.knowledge.ingest
```

Run successive crawl batches until the queue is empty or the safety limit is reached:

```powershell
.\.venv\Scripts\python.exe -m kgp_student_assistant.knowledge.auto_ingestor
```

The crawler saves chunks without calling Gemini. Run the separate embedding job for missing or outdated vectors in website and eligible Gmail chunks:

```powershell
.\.venv\Scripts\python.exe -m kgp_student_assistant.knowledge.auto_embedder
```

Use `--batch-size 8` to send smaller batches if needed. Google API quotas still apply. The job skips paused Gmail accounts and accounts with a running Gmail job. Crawl reports are saved in `data/knowledge/ingest_batch_reports.jsonl`.

## Deployment

- **Vercel:** deploy the `frontend` directory and set its Vite environment variables. Point `VITE_API_BASE_URL` to the public API URL.
- **Render:** the [Dockerfile](Dockerfile) starts MCP and FastAPI in one container. Configure backend environment variables in the service. The FastAPI process also runs the Gmail worker when enabled.
- **Render Cron:** [render.yaml](render.yaml) defines a daily website crawl. Schedule the auto-embedder separately if you want a recurring embedding sweep.
- **Supabase:** hosts the database and sign-in service. Apply the migrations before using the app.

## Project layout

| Path | Purpose |
| --- | --- |
| `frontend/` | React and Vite interface |
| `src/kgp_student_assistant/api/` | FastAPI routes, chat and Gmail coordination |
| `src/kgp_student_assistant/agent/` | Agent setup and MCP client |
| `src/kgp_student_assistant/mcp/` | Tools exposed to the agent |
| `src/kgp_student_assistant/knowledge/` | Crawling, chunks, embeddings and Gmail indexing |
| `src/kgp_student_assistant/supabase/migrations/` | Database changes in application order |

See [knowledge setup](src/kgp_student_assistant/knowledge/README.md) for crawl options and [RAG.md](src/kgp_student_assistant/knowledge/RAG.md) for retrieval and worker details.
