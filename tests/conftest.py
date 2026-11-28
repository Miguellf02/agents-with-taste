from __future__ import annotations

import pytest

from taste.config import load_settings
from taste.contracts import ProductContext, ProductInput

_ENV = (
    "USE_MOCK_TOOLS", "ANTHROPIC_API_KEY", "TAVILY_API_KEY", "GITHUB_TOKEN", "USE_CACHE", "CACHE_DIR",
    "JUDGE_MODEL", "JUDGE_RETRY_MODEL", "MINI_MODEL", "MAX_CONCURRENCY", "SOFT_BUDGET_S",
    "TAVILY_CONCURRENCY", "COLLECTOR_TIMEOUT_S", "SESSION_JUDGE_DIR",
)


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    """Los tests no usan claves ni dependen del .env local."""
    for name in _ENV:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr("taste.config.load_dotenv", lambda *a, **k: False)


@pytest.fixture
def settings(tmp_path):
    return load_settings(
        use_mock_tools=True,
        cache_dir=tmp_path / ".cache",
        eval_data_dir=tmp_path / "eval_data",
        today_override="2026-11-27",
        min_delay_per_host_s=0.0,
    )


@pytest.fixture
def live_settings(tmp_path):
    """Settings «live» (sin mock) para probar colectores con transporte falso. Sin claves."""
    return load_settings(
        use_mock_tools=False,
        cache_dir=tmp_path / ".cache",
        eval_data_dir=tmp_path / "eval_data",
        today_override="2026-11-27",
        min_delay_per_host_s=0.0,
    )


@pytest.fixture
def product_input():
    return ProductInput(id="1", position=0, url="https://ledgerly.example/")


@pytest.fixture
def ctx(product_input):
    return ProductContext(
        input=product_input,
        final_url="https://ledgerly.example/",
        domain="ledgerly.example",
        registrable_domain="ledgerly.example",
        product_name="Ledgerly",
        product_description="bookkeeping SaaS for small businesses",
        vendor_name="Ledgerly GmbH",
        category="accounting",
        sensitivity="high",
        audience="smb",
        identity_confidence="high",
    )
