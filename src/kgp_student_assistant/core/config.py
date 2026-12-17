from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):

    model_config = SettingsConfigDict(
        env_file=".env",
        extra="ignore"
    )

    # LLM Configuration
    llm_api_key: SecretStr | None = None
    llm_model: str = "openai/gpt-oss-120b"
    context_updater_model: str | None = None

    # Conversation memory limits
    short_max_chars: int = 2000
    profile_max_chars: int = 1500
    archive_inject_max_chars: int = 2000
    archive_store_max_chars: int = 12000
    entry_max_chars: int = 300
    max_ops_per_turn: int = 4

    # MCP Configuration
    mcp_url: str = "http://127.0.0.1:8001/mcp"
    mcp_host: str = "127.0.0.1"
    mcp_port: int = 8001

    # IQPS Configuration
    iqps_base_url: str = ""

    # Supabase Configuration
    supabase_url: str = ""
    supabase_publishable_key: str = ""

    # Google OAuth
    google_client_id: str = ""
    google_client_secret: str = ""

    google_redirect_uri: str = (
        "http://localhost:8000/gmail/callback"
    )

    gmail_frontend_url: str = "http://localhost:5173"

    # Encryption
    gmail_encryption_key: str = ""

    # Supabase elevated backend access
    supabase_secret_key: str = ""

    # Gemini embeddings use Google's native Gemini API.
    embedding_provider: str = "gemini"
    embedding_api_key: SecretStr | None = None
    embedding_base_url: str = "https://generativelanguage.googleapis.com/v1beta"
    embedding_model: str = "gemini-embedding-2"
    embedding_dimensions: int = 1536
    embedding_batch_size: int = 64
    embedding_max_retries: int = 4
    embedding_retry_base_seconds: float = 1.0

    # Website and Gmail retrieval/chunking defaults. The current pgvector
    # migration is dimensioned for 1536; change it with this setting if needed.
    website_candidate_top_k: int = 30
    website_result_top_k: int = 8
    website_seed_urls: str = (
                "https://www.iitkgp.ac.in/,https://www.iitb.ac.in/,https://www.iitm.ac.in/,https://www.iitk.ac.in/,"
        "https://home.iitd.ac.in/,https://www.iitg.ac.in/,https://www.iitr.ac.in/,https://www.iitrpr.ac.in/,"
        "https://www.iitbbs.ac.in/,https://www.iitgn.ac.in/,https://www.iith.ac.in/,https://www.iitj.ac.in/,"
        "https://www.iitp.ac.in/,https://www.iiti.ac.in/,https://www.iitmandi.ac.in/,https://www.iitbhu.ac.in/,"
        "https://www.iitpkd.ac.in/,https://www.iittp.ac.in/,https://www.iitism.ac.in/,https://www.iitbhilai.ac.in/,"
        "https://www.iitdh.ac.in/,https://www.iitjammu.ac.in/,https://www.iitgoa.ac.in/,https://www.nitj.ac.in/,"
        "https://www.mnit.ac.in/,https://www.manit.ac.in/,https://www.mnnit.ac.in/,https://www.nita.ac.in/,"
        "https://www.nitc.ac.in/,https://nitdelhi.ac.in/,https://nitdgp.ac.in/,https://www.nitgoa.ac.in/,"
        "https://www.nith.ac.in/,https://www.nitjsr.ac.in/,https://www.nitkkr.ac.in/,https://www.nitk.ac.in/,"
        "https://www.nitp.ac.in/,https://www.nitrr.ac.in/,https://www.nitrkl.ac.in/,https://www.nits.ac.in/,"
        "https://www.nitsikkim.ac.in/,https://nitsri.ac.in/,https://www.svnit.ac.in/,https://www.vnit.ac.in/,"
        "https://www.nitandhra.ac.in/,https://www.nitt.edu/,https://www.nitw.ac.in/,https://www.nitap.ac.in/,"
        "https://www.nituk.ac.in/,https://www.nitm.ac.in/,https://www.nitmz.ac.in/,https://www.nitnagaland.ac.in/,"
        "https://nitmanipur.ac.in/,https://nitpy.ac.in/,https://www.iiests.ac.in/,https://www.iitsystem.ac.in/,"
        "https://www.nitcouncil.org.in/,https://josaa.admissions.nic.in/,https://student.iitkgp.ac.in/,https://schoolconnect.iitkgp.ac.in/,"
        "https://online.iitkgp.ac.in/,https://gate.iitkgp.ac.in/,https://hpc.iitkgp.ac.in/,https://kriti.iitkgp.ac.in/,"
        "https://inductionprogram.iitkgp.ac.in/,https://nptel.iitkgp.ac.in/,https://pages.elearn.iitkgp.ac.in/,https://www1.iitkgp.ac.in/,"
        "https://www.iitkgp.ac.in/sitemap,https://www.iitkgp.ac.in/navpage/academics,https://www.iitkgp.ac.in/department/PK,https://www.iitkgp.ac.in/academics-library,"
        "https://www.iitkgp.ac.in/department/AE,https://www.iitkgp.ac.in/department/AG,https://www.iitkgp.ac.in/department/AR,https://www.iitkgp.ac.in/department/AI,"
        "https://www.iitkgp.ac.in/department/BT,https://www.iitkgp.ac.in/department/CH,https://www.iitkgp.ac.in/department/CY,https://www.iitkgp.ac.in/department/CE,"
        "https://www.iitkgp.ac.in/department/CS,https://www.iitkgp.ac.in/department/EE,https://www.iitkgp.ac.in/department/EC,https://www.iitkgp.ac.in/department/GG,"
        "https://www.iitkgp.ac.in/department/HS,https://www.iitkgp.ac.in/department/IM,https://www.iitkgp.ac.in/department/MA,https://www.iitkgp.ac.in/department/ME,"
        "https://www.iitkgp.ac.in/department/MT,https://www.iitkgp.ac.in/department/MI,https://www.iitkgp.ac.in/department/NA,https://www.iitkgp.ac.in/department/PH,"
        "https://www.iitkgp.ac.in/department/SD,https://www.iitkgp.ac.in/department/AT,https://www.iitkgp.ac.in/department/CL,https://www.iitkgp.ac.in/department/CD,"
        "https://www.iitkgp.ac.in/department/RD,https://www.iitkgp.ac.in/department/CR,https://www.iitkgp.ac.in/department/DH,https://www.iitkgp.ac.in/department/EX,"
        "https://www.iitkgp.ac.in/department/KS,https://www.iitkgp.ac.in/department/FH,https://www.iitkgp.ac.in/department/FN,https://www.iitkgp.ac.in/department/CP,"
        "https://www.iitkgp.ac.in/department/DE,https://www.iitkgp.ac.in/department/MS,https://www.iitkgp.ac.in/department/RT,https://www.iitkgp.ac.in/department/RX,"
        "https://www.iitkgp.ac.in/department/SH,https://www.iitkgp.ac.in/department/BE,https://www.iitkgp.ac.in/department/SE,https://www.iitkgp.ac.in/department/SL,"
        "https://www.iitkgp.ac.in/department/ES,https://www.iitkgp.ac.in/department/EF,https://www.iitkgp.ac.in/department/GS,https://www.iitkgp.ac.in/department/NT,"
        "https://www.iitkgp.ac.in/department/RJ,https://www.iitkgp.ac.in/department/IP,https://www.iitkgp.ac.in/department/ID,https://www.iitkgp.ac.in/department/MM,"
        "https://www.iitkgp.ac.in/department/WM,https://www.iitkgp.ac.in/department/RE,https://www.iitkgp.ac.in/department/BM,https://cdc.iitkgp.ac.in/,"
        "https://library.iitkgp.ac.in/,https://cic.iitkgp.ac.in/,https://setuatcc.iitkgp.ac.in/,https://gymkhana.iitkgp.ac.in/,"
        "https://sric.iitkgp.ac.in/,https://international.iitkgp.ac.in/,https://ircell.iitkgp.ac.in/,https://sbrc.iitkgp.ac.in/,"
        "https://ocn.iitkgp.ac.in/,https://gateoffice.iitkgp.ac.in/,https://tas.iitkgp.ac.in/,https://tech-notice.iitkgp.ac.in/,"
        "https://oldish.iitkgp.ac.in/,https://www.counsellingcentre.iitkgp.ac.in/"
    )
    website_max_pages_per_run: int = 100
    website_max_depth: int = 10
    website_revisit_after_hours: int = 24
    website_crawl_delay_seconds: float = 1.0
    gmail_worker_enabled: bool = True
    email_candidate_top_k: int = 30
    email_result_top_k: int = 6
    rag_chunk_tokens: int = 400
    rag_chunk_overlap_tokens: int = 60
    gmail_sync_max_concurrency: int = 4
    gmail_sync_batch_size: int = 50
    gmail_sync_job_poll_seconds: float = 5.0
    gmail_sync_stale_job_minutes: int = 30
    gmail_api_max_retries: int = 5
    gmail_api_retry_base_seconds: float = 1.0


settings = Settings()
