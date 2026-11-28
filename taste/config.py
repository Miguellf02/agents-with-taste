"""Configuración desde el entorno (y `.env` en la raíz si existe). Nunca se loguean las claves."""

from __future__ import annotations

import os
from datetime import UTC, date, datetime
from pathlib import Path

from dotenv import load_dotenv
from pydantic import BaseModel, ConfigDict, Field, SecretStr

ROOT = Path(__file__).resolve().parents[1]

_TRUE = {"1", "true", "yes", "on"}

USER_AGENT = "TasteAgent/1.0 (+hackathon research bot; polite)"


def _flag(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    return default if raw is None or not raw.strip() else raw.strip().lower() in _TRUE


def _secret(name: str) -> SecretStr | None:
    raw = os.getenv(name, "").strip()
    return SecretStr(raw) if raw else None


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    use_mock_tools: bool = False
    use_cache: bool = True

    anthropic_api_key: SecretStr | None = None
    tavily_api_key: SecretStr | None = None
    github_token: SecretStr | None = None

    judge_model: str = "claude-opus-5-5"
    judge_retry_model: str = "claude-sonnet-5-5"
    mini_model: str = "claude-haiku-5-5"

    max_concurrency: int = Field(default=4, ge=1)
    soft_budget_s: float = Field(default=180.0, gt=0)
    hard_extra_s: float = Field(default=120.0, ge=0)  # tope duro = soft + extra

    # Semáforos globales
    tavily_concurrency: int = 6
    anthropic_concurrency: int = 6
    api_concurrency: int = 8

    # Cortesía
    max_pages_per_vendor: int = 10
    max_pages_per_external_host: int = 2
    min_delay_per_host_s: float = 0.5
    vendor_timeout_s: float = 10.0
    api_timeout_s: float = 20.0
    collector_timeout_s: float = 90.0
    user_agent: str = USER_AGENT

    cache_dir: Path = ROOT / ".cache"
    eval_data_dir: Path = ROOT / "eval" / "data"
    today_override: str | None = None  # ISO; solo tests
    # Juez en sesión: sin API, el juez lee `<id>.judge.json` de este directorio (o deja `<id>.request.json`).
    session_judge_dir: Path | None = None
    # Leave-one-out en calibración: solo en `eval` (en corrida ciega evita colisiones por id y conserva caché del system).
    leave_one_out: bool = False

    @property
    def hard_cap_s(self) -> float:
        return self.soft_budget_s + self.hard_extra_s

    def today(self) -> date:
        if self.today_override:
            return date.fromisoformat(self.today_override)
        return datetime.now(UTC).date()

    def today_iso(self) -> str:
        return self.today().isoformat()


def load_settings(**overrides: object) -> Settings:
    """Lee el entorno en cada llamada (los tests cambian variables con monkeypatch)."""
    load_dotenv(ROOT / ".env", override=False)
    values: dict[str, object] = {
        "use_mock_tools": _flag("USE_MOCK_TOOLS", False),
        "use_cache": _flag("USE_CACHE", True),
        "anthropic_api_key": _secret("ANTHROPIC_API_KEY"),
        "tavily_api_key": _secret("TAVILY_API_KEY"),
        "github_token": _secret("GITHUB_TOKEN"),
    }
    plain = {
        "judge_model": "JUDGE_MODEL",
        "judge_retry_model": "JUDGE_RETRY_MODEL",
        "mini_model": "MINI_MODEL",
        "max_concurrency": "MAX_CONCURRENCY",
        "soft_budget_s": "SOFT_BUDGET_S",
        "tavily_concurrency": "TAVILY_CONCURRENCY",
        "collector_timeout_s": "COLLECTOR_TIMEOUT_S",
        "cache_dir": "CACHE_DIR",
        "session_judge_dir": "SESSION_JUDGE_DIR",
    }
    for field, env in plain.items():
        raw = os.getenv(env, "").strip()
        if raw:
            values[field] = raw
    values.update({k: v for k, v in overrides.items() if v is not None})
    return Settings.model_validate(values)


def now_iso() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
