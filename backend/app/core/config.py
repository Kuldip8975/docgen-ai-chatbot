"""Application settings, read from environment variables / backend/.env."""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import List

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=str(BACKEND_DIR / ".env"), env_file_encoding="utf-8", extra="ignore")

    app_name: str = "DocGen AI Chatbot"
    environment: str = Field(default="development", alias="ENVIRONMENT")
    cors_origins: str = Field(default="http://localhost:5173,http://127.0.0.1:5173", alias="CORS_ORIGINS")

    # storage
    database_url: str = Field(default=f"sqlite:///{(BACKEND_DIR / 'data' / 'app.db').as_posix()}", alias="DATABASE_URL")
    file_storage_dir: Path = Field(default=BACKEND_DIR / "data" / "files", alias="FILE_STORAGE_DIR")
    max_upload_mb: int = Field(default=2048, alias="MAX_UPLOAD_MB")            # per file (chunked uploads)
    max_direct_upload_mb: int = Field(default=50, alias="MAX_DIRECT_UPLOAD_MB")  # single-request multipart uploads
    upload_chunk_mb: int = Field(default=8, alias="UPLOAD_CHUNK_MB")
    max_files_per_message: int = Field(default=10, alias="MAX_FILES_PER_MESSAGE")
    # office files bigger than this are treated as data (no full formatting analysis)
    max_template_analysis_mb: int = Field(default=60, alias="MAX_TEMPLATE_ANALYSIS_MB")

    # background processing
    worker_mode: str = Field(default="embedded", alias="WORKER_MODE")  # embedded | external | off
    worker_threads: int = Field(default=2, alias="WORKER_THREADS")
    job_lease_minutes: int = Field(default=30, alias="JOB_LEASE_MINUTES")

    # big data (DuckDB)
    duckdb_memory_limit: str = Field(default="1GB", alias="DUCKDB_MEMORY_LIMIT")
    duckdb_threads: int = Field(default=4, alias="DUCKDB_THREADS")
    query_timeout_seconds: int = Field(default=60, alias="QUERY_TIMEOUT_SECONDS")
    query_max_rows: int = Field(default=200, alias="QUERY_MAX_ROWS")

    # auth
    auth_required: bool = Field(default=True, alias="AUTH_REQUIRED")
    jwt_secret: str = Field(default="change-me-in-production-please-32+chars", alias="JWT_SECRET")
    jwt_hours: int = Field(default=72, alias="JWT_HOURS")
    google_client_id: str | None = Field(default=None, alias="GOOGLE_CLIENT_ID")  # "Sign in with Google" (OAuth web client)
    # set when the API sits behind the Cloudflare Pages proxy: only requests carrying this secret are served
    # (the backend URL cannot be used directly) and the proxy's X-Forwarded-For gives the real visitor IP
    proxy_secret: str | None = Field(default=None, alias="PROXY_SECRET")

    # LLM (Groq, OpenAI-compatible)
    groq_api_key: str | None = Field(default=None, alias="GROQ_API_KEY")
    llm_model: str = Field(default="openai/gpt-oss-120b", alias="LLM_MODEL")
    llm_fast_model: str = Field(default="openai/gpt-oss-20b", alias="LLM_FAST_MODEL")
    llm_temperature: float = Field(default=0.2, alias="LLM_TEMPERATURE")
    llm_timeout_seconds: int = Field(default=90, alias="LLM_TIMEOUT_SECONDS")
    llm_max_retries: int = Field(default=2, alias="LLM_MAX_RETRIES")

    # long-context model for whole-document summaries (Gemini, 1M-token context)
    long_context_model: str = Field(default="gemini-flash-lite-latest", alias="LONG_CONTEXT_MODEL")
    long_context_fallback: str = Field(default="gemini-3.5-flash-lite", alias="LONG_CONTEXT_FALLBACK")
    max_summary_input_chars: int = Field(default=800_000, alias="MAX_SUMMARY_INPUT_CHARS")

    # embeddings (Google Gemini)
    google_api_key: str | None = Field(default=None, alias="GOOGLE_API_KEY")
    embedding_model: str = Field(default="gemini-embedding-001", alias="EMBEDDING_MODEL")
    embedding_dimension: int = Field(default=768, alias="EMBEDDING_DIMENSION")

    # vector store (Pinecone; a local store is used when no key is set)
    pinecone_api_key: str | None = Field(default=None, alias="PINECONE_API_KEY")
    pinecone_index: str = Field(default="docgen-chatbot", alias="PINECONE_INDEX")
    pinecone_cloud: str = Field(default="aws", alias="PINECONE_CLOUD")
    pinecone_region: str = Field(default="us-east-1", alias="PINECONE_REGION")
    chunk_size: int = Field(default=1000, alias="CHUNK_SIZE")
    chunk_overlap: int = Field(default=150, alias="CHUNK_OVERLAP")
    retrieval_k: int = Field(default=6, alias="RETRIEVAL_K")

    # web research
    tavily_api_key: str | None = Field(default=None, alias="TAVILY_API_KEY")
    web_results: int = Field(default=5, alias="WEB_RESULTS")

    # agents
    max_revisions: int = Field(default=2, alias="MAX_REVISIONS")
    history_messages: int = Field(default=8, alias="HISTORY_MESSAGES")

    @field_validator("*", mode="before")
    @classmethod
    def _clean_pasted_value(cls, v):
        """Values pasted into hosting dashboards often carry a trailing newline/space or wrapping quotes."""
        if isinstance(v, str):
            v = v.strip()
            if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
                v = v[1:-1].strip()
        return v

    @field_validator("database_url", mode="after")
    @classmethod
    def _use_psycopg3(cls, v: str) -> str:
        """Supabase/Render show postgres:// or postgresql:// URLs; the app ships the psycopg (v3) driver."""
        import re

        return re.sub(r"^postgres(?:ql)?(?:\+psycopg2)?://", "postgresql+psycopg://", v)

    @property
    def cors_origin_list(self) -> List[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
