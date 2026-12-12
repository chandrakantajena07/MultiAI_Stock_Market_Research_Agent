from datetime import datetime, timezone
from typing import Literal

from pydantic import BaseModel, Field

from app.schemas import (
    FundamentalAnalysisResponse,
    NewsSentimentResponse,
    OHLCVBar,
    TechnicalAnalysisResponse,
)


Severity = Literal["low", "medium", "high"]
RiskLevel = Literal["low", "medium", "high"]
RiskStatus = Literal["complete", "partial", "failed"]
ScenarioName = Literal["bull", "base", "bear"]


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class RiskInput(BaseModel):
    ticker: str
    ohlcv: list[OHLCVBar] | None = None
    fundamental: FundamentalAnalysisResponse | None = None
    technical: TechnicalAnalysisResponse | None = None
    news: NewsSentimentResponse | None = None
    as_of: datetime = Field(default_factory=_utcnow)


class RiskItem(BaseModel):
    description: str
    severity: Severity
    evidence: str
    source: str  # agent name, or "agentA vs agentB" for conflicts


class VolatilityMetric(BaseModel):
    annualized_percent: float
    window_days: int
    observations: int


class DrawdownMetric(BaseModel):
    percent: float  # negative, e.g. -35.2
    peak_date: datetime | None = None
    trough_date: datetime | None = None


class Scenario(BaseModel):
    name: ScenarioName
    description: str
    basis: Literal["rule", "llm"] = "rule"


class LLMNarrative(BaseModel):
    """Structured output the LLM must return. Only wording, never new numbers."""

    scenarios: list[Scenario] = Field(min_length=3, max_length=3)
    limitations_summary: str = Field(min_length=1)


class RiskOutput(BaseModel):
    ticker: str
    volatility: VolatilityMetric | None = None
    max_drawdown: DrawdownMetric | None = None
    financial_risks: list[RiskItem] = Field(default_factory=list)
    sector_risks: list[RiskItem] = Field(default_factory=list)
    conflicts: list[RiskItem] = Field(default_factory=list)
    missing_or_outdated: list[RiskItem] = Field(default_factory=list)
    scenarios: list[Scenario] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)
    risk_level: RiskLevel
    status: RiskStatus
    generated_at: datetime = Field(default_factory=_utcnow)
