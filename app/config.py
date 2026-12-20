from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application settings, loaded from the project-root `.env`."""

    model_config = SettingsConfigDict(
        env_file=(".env", "../.env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # ── App ───────────────────────────────────────────────────────────
    app_name: str = "Tragent"
    database_url: str = "sqlite:///./tragent.db"

    # ── LLM ───────────────────────────────────────────────────────────
    anthropic_api_key: str = ""
    anthropic_model: str = "claude-opus-5"
    agent_effort: str = "high"
    agent_max_iterations: int = 24

    # ── Optional data-source keys ─────────────────────────────────────
    fred_api_key: str = ""
    eia_api_key: str = ""

    # ── HTTP ──────────────────────────────────────────────────────────
    http_timeout: float = 20.0
    http_max_retries: int = 3
    http_user_agent: str = (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/125.0 Safari/537.36 Tragent/0.1"
    )

    # ── Collection windows ────────────────────────────────────────────
    news_lookback_days: int = 7
    series_lookback_days: int = 400

    # ── Live watcher cadence (seconds) ────────────────────────────────
    # 10 min matches how fast RSS feeds actually publish. Conditional GET means
    # an unchanged feed costs a few hundred bytes, so this is polite, not greedy.
    # Going below ~120s gains no news and risks being rate-limited off sources.
    news_interval_seconds: int = 600
    series_interval_seconds: int = 3600
    macro_interval_seconds: int = 86400
    calendar_interval_seconds: int = 86400

    # ── Algotra integration (Phase 2 — off by default) ────────────────
    algotra_enabled: bool = False
    algotra_base_url: str = "http://localhost:8000"

    @property
    def llm_configured(self) -> bool:
        return bool(self.anthropic_api_key)


@lru_cache
def get_settings() -> Settings:
    return Settings()
