import os
from pydantic_settings import BaseSettings, SettingsConfigDict


def _read_streamlit_secrets() -> dict[str, str]:
    """Return string key-value pairs from Streamlit secrets when available."""
    try:
        import streamlit as st
        if hasattr(st, "secrets"):
            return {k: v for k, v in st.secrets.items() if isinstance(v, str)}
    except Exception:
        pass
    return {}


# Sync Streamlit secrets into os.environ before instantiating Settings
for _k, _v in _read_streamlit_secrets().items():
    os.environ[_k] = _v


class Settings(BaseSettings):
    OPENROUTER_API_KEY: str = ""
    OPENROUTER_LLM_MODEL: str = "openrouter/free"
    OPENROUTER_EMBEDDING_MODEL: str = "liquid/lfm2.5-embedding-350m"
    OPENROUTER_BASE_URL: str = "https://openrouter.ai/api/v1"

    OLLAMA_API_KEY: str = ""
    OLLAMA_LLM_MODEL: str = "gemma4:31b"
    OLLAMA_BASE_URL: str = "https://ollama.com/v1"

    CHROMA_PERSIST_DIRECTORY: str = "./chroma_db"

    CHUNK_SIZE: int = 800
    CHUNK_OVERLAP: int = 100

    TOP_K: int = 5
    SIMILARITY_THRESHOLD: float = 0.30

    MAX_FILE_SIZE_MB: int = 10

    OCR_ENABLED: bool = True
    OCR_LANGUAGE: str = "eng"

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")


settings = Settings()


def refresh_streamlit_secrets() -> None:
    """Sync latest Streamlit secrets into os.environ and the active settings instance."""
    for k, v in _read_streamlit_secrets().items():
        os.environ[k] = v
        if hasattr(settings, k):
            setattr(settings, k, v)


