"""Contratos compartidos. Única fuente de verdad de los datos que cruzan fronteras en el pipeline.

Todo modelo hereda de `ContractModel` (``extra="forbid"``): un campo inesperado es un error, no un dato
que se pierde en silencio. Los esquemas que se usan como salida estructurada del LLM (`JudgeOutput`, `Flag`)
no llevan restricciones min/max: los rangos se validan en Python (`taste.validate`).
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

Label = Literal["Green", "Yellow", "Red"]
# De mejor a peor: `taste.combine` usa este orden para elegir «el peor de los dos».
LABEL_ORDER: tuple[str, ...] = ("Green", "Yellow", "Red")
Status = Literal["found", "not_found", "error"]
Polarity = Literal["+", "-", "neutral"]
Severity = Literal["info", "yellow", "red"]
Method = Literal["deterministic", "mini_model", "vision"]
Category = Literal["identity", "liveness", "claims", "risk", "ownership", "trust", "looks", "commercial"]
Subject = Literal["product", "company"]
Mode = Literal["live", "mock"]


class ContractModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ProductInput(ContractModel):
    id: str
    position: int
    url: str
    hint_product: str | None = None
    hint_vendor: str | None = None


class Evidence(ContractModel):
    """Un hecho encontrado. Nunca sin `url` que un humano pueda abrir y `quote` que esa url diga."""

    id: str  # "<collector>-<n>", único por producto
    collector: str
    category: Category
    subject: Subject
    signal: str
    value: str | int | float | bool | None = None
    polarity: Polarity
    severity_hint: Severity
    url: str
    quote: str  # literal (<= 300 caracteres); para registros de API, "campo=valor"
    as_of: str | None = None
    retrieved_at: str
    method: Method
    verified: bool
    note: str | None = None


class Check(ContractModel):
    """Lo que se miró, incluidas ausencias (not_found) y fallos (error). Nunca citable como evidencia."""

    collector: str
    signal: str
    subject: Subject
    status: Status
    scope: str
    note: str | None = None
    evidence_ids: list[str] = Field(default_factory=list)


class CollectorResult(ContractModel):
    evidence: list[Evidence] = Field(default_factory=list)
    checks: list[Check] = Field(default_factory=list)


class ProductContext(ContractModel):
    input: ProductInput
    final_url: str
    domain: str
    registrable_domain: str
    redirect_chain: list[str] = Field(default_factory=list)
    extra_domains: list[str] = Field(default_factory=list)
    product_name: str
    product_description: str = ""
    vendor_name: str
    parent_company: str | None = None
    category: str = ""
    sensitivity: Literal["high", "normal"] = "normal"
    audience: Literal["enterprise", "smb", "consumer", "developer", "mixed"] = "mixed"
    is_open_source: bool = False
    is_portfolio_or_corporate_page: bool = False
    identity_confidence: Literal["high", "medium", "low"] = "low"

    def vendor_domains(self) -> list[str]:
        """Dominios del vendor (registrable + extra), sin duplicados y en orden."""
        seen: list[str] = []
        for d in [self.registrable_domain, self.domain, *self.extra_domains]:
            d = d.lower().removeprefix("www.")
            if d and d not in seen:
                seen.append(d)
        return seen


class Flag(ContractModel):
    text: str
    severity: Literal["green", "yellow", "red"]
    evidence_ids: list[str]
    axis: Subject | None = None
    decisive: bool | None = None
    claim_kind: Literal["liveness", "accountability", "risk", "caveat", "other"] | None = None


class JudgeOutput(ContractModel):
    product: str
    vendor: str
    product_label: Label
    company_label: Label
    flags: list[Flag]
    reasoning: str
    confidence: Literal["high", "medium", "low"]


class Verdict(ContractModel):
    id: str
    position: int
    url: str
    mode: Mode
    hint_product: str | None = None
    hint_vendor: str | None = None
    context: ProductContext | None = None
    judge: JudgeOutput | None = None
    product: str
    vendor: str
    overall: Label  # lo fija taste.combine y nadie más
    flags_green: list[str] = Field(default_factory=list)  # "frase [URL]"
    flags_yellow: list[str] = Field(default_factory=list)
    flags_red: list[str] = Field(default_factory=list)
    reasoning: str = ""
    evidence: list[Evidence] = Field(default_factory=list)
    checks: list[Check] = Field(default_factory=list)
    guardrails_applied: list[str] = Field(default_factory=list)
    trace: list[str] = Field(default_factory=list)
    runtime_s: float = 0.0
    failed: bool = False
