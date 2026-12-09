from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    litellm_base_url: str = "http://localhost:4000"
    litellm_api_key: str = "sk-docucheck"
    docling_base_url: str = "http://localhost:5001"
    database_url: str = "postgresql://docucheck:docucheck@localhost:5432/docucheck"

    llm_model: str = "ollama/qwen3.5:2b"
    confidence_threshold: float = 0.80

    # Stockage local (dossiers traités + piste d'audit) — SQLite en J1
    data_dir: str = "data"
    store_path: str = "data/docucheck.db"

    # Garde-fous de l'API
    max_upload_mb: int = 20
    max_files_per_dossier: int = 10

    # Contrôle des logs
    log_level: str = "INFO"


settings = Settings()
