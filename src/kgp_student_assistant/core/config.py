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

    # Embeddings. The default endpoint is OpenAI-compatible and expects an API
    # key; set the base URL and key for another compatible provider.
    embedding_provider: str = "openai_compatible"
    embedding_api_key: SecretStr | None = None
    embedding_base_url: str = "https://api.openai.com/v1"
    embedding_model: str = "text-embedding-3-small"
    embedding_dimensions: int = 1536
    embedding_batch_size: int = 64
    embedding_max_retries: int = 4
    embedding_retry_base_seconds: float = 1.0

    # Website and Gmail retrieval/chunking defaults. The current pgvector
    # migration is dimensioned for 1536; change it with this setting if needed.
    website_candidate_top_k: int = 30
    website_result_top_k: int = 8
    email_candidate_top_k: int = 30
    email_result_top_k: int = 6
    rag_chunk_tokens: int = 400
    rag_chunk_overlap_tokens: int = 60
    gmail_sync_max_concurrency: int = 4
    gmail_sync_batch_size: int = 50
    gmail_sync_job_poll_seconds: float = 5.0
    gmail_sync_interval_minutes: int = 15
    gmail_sync_stale_job_minutes: int = 30
    gmail_api_max_retries: int = 5
    gmail_api_retry_base_seconds: float = 1.0


settings = Settings()
