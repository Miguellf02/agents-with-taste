"""Fixtures para ejecuciones sin claves (`--mock`, CI, plan B de la demo).

Producto inventado: "Ledgerly", SaaS de contabilidad en ledgerly.example (TLD reservado; los links no abren nada).
Enseña: un homónimo descartado (tavily-3, verified=False) cuyo flag rojo cae en la comprobación de integridad,
un check de robots que no penaliza y un incidente revelado solo en la status page (Yellow).
"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any

from taste.contracts import Check, CollectorResult, Evidence, JudgeOutput, ProductContext, ProductInput
from taste.http import host_of, registrable_domain

FIXTURES = Path(__file__).resolve().parent / "fixtures"


@lru_cache(maxsize=1)
def _raw() -> dict[str, Any]:
    return json.loads((FIXTURES / "mock_product.json").read_text(encoding="utf-8"))


def context(product: ProductInput) -> ProductContext:
    host = host_of(product.url) or "ledgerly.example"
    return ProductContext(
        input=product, final_url=product.url, domain=host, registrable_domain=registrable_domain(host),
        **_raw()["context"],
    )


def collector_result() -> CollectorResult:
    raw = _raw()
    return CollectorResult(
        evidence=[Evidence.model_validate(e) for e in raw["evidence"]],
        checks=[Check.model_validate(c) for c in raw["checks"]],
    )


def judge_output() -> JudgeOutput:
    return JudgeOutput.model_validate(_raw()["judge"])
