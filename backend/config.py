"""All settings come from environment variables (.env locally, dashboard on Vercel)."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

try:
    from dotenv import load_dotenv

    load_dotenv(ROOT / ".env")
except ImportError:  # python-dotenv is only a local convenience
    pass


def _env(name: str, default: str = "") -> str:
    return (os.getenv(name) or default).strip()


def _env_int(name: str, default: int, low: int, high: int) -> int:
    try:
        value = int(_env(name, str(default)))
    except ValueError:
        value = default
    return max(low, min(high, value))


@dataclass(frozen=True)
class Settings:
    gemini_api_key: str
    gemini_models: tuple[str, ...]
    embedding_model: str
    serpapi_key: str
    jsearch_key: str
    supabase_url: str
    supabase_key: str
    access_code: str
    letters_per_hunt: int
    max_jobs: int
    on_vercel: bool
    sqlite_path: str


def load_settings() -> Settings:
    on_vercel = bool(_env("VERCEL"))
    models = _env("GEMINI_MODELS", "gemini-3.8-flash,gemini-3.5-flash-lite,gemini-3.1-flash-lite")
    default_db = "/tmp/jobhunter.db" if on_vercel else str(ROOT / "data" / "jobhunter.db")
    return Settings(
        gemini_api_key=_env("GEMINI_API_KEY"),
        gemini_models=tuple(m.strip() for m in models.split(",") if m.strip()),
        embedding_model=_env("EMBEDDING_MODEL", "gemini-embedding-001"),
        serpapi_key=_env("SERPAPI_KEY"),
        jsearch_key=_env("JSEARCH_API_KEY"),
        supabase_url=_env("SUPABASE_URL").rstrip("/"),
        supabase_key=_env("SUPABASE_SECRET_KEY") or _env("SUPABASE_SERVICE_ROLE_KEY"),
        access_code=_env("APP_ACCESS_CODE"),
        letters_per_hunt=_env_int("LETTERS_PER_HUNT", 5, 1, 10),
        max_jobs=_env_int("MAX_JOBS", 15, 5, 30),
        on_vercel=on_vercel,
        sqlite_path=_env("SQLITE_PATH", default_db),
    )


settings = load_settings()
