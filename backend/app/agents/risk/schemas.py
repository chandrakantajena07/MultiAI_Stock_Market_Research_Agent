from datetime import date, datetime, timezone
from typing import Literal

from pydantic import BaseModel, Field

from app.schemas import (
    FundamentalAnalysisResponse,
    MarketCode,
    NewsSentimentResponse,
    OHLCVBar,
    TechnicalAnalysisResponse,
)


Severity = Literal["low", "medium", "high"]
RiskLevel = Literal["low", "medium", "high"]
RiskStatus = Literal["complete", "partial", "failed"]
ScenarioName = Literal["bull", "base", "bear"]
TextBasis = Literal["calculated", "ai_interpretation"]
Stance = Literal["bullish", "neutral", "bearish", "unavailable"]


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class RiskInput(BaseModel):
    ticker: str
    market: MarketCode | None = None  # defaults to the fundamental agent's market, else US
    ohlcv: list[OHLCVBar] | None = None
    fundamental: FundamentalAnalysisResponse | None = None
    technical: TechnicalAnalysisResponse | None = None
    news: NewsSentimentResponse | None = None
    benchmark_ticker: str | None = None
    benchmark_ohlcv: list[OHLCVBar] | None = None
    as_of: datetime = Field(default_factory=_utcnow)


class RiskItem(BaseModel):
    description: str
    severity: Severity
    evidence: str
    source: str  # agent name, or "agentA vs agentB" for conflicts


class TextBlock(BaseModel):
    text: str
    basis: TextBasis = "calculated"


class VolatilityMetric(BaseModel):
    annualized_percent: float
    window_days: int
    observations: int
    label: str = ""  # e.g. "246 daily returns"


class DrawdownMetric(BaseModel):
    percent: float  # negative, e.g. -35.2
    peak_date: datetime | None = None
    trough_date: datetime | None = None
    current_percent: float | None = None


class ReturnsMetrics(BaseModel):
    annualized_return_percent: float | None = None
    sharpe: float | None = None
    sortino: float | None = None
    calmar: float | None = None
    downside_deviation_percent: float | None = None
    risk_free_rate_percent: float
    observations: int


class TailRisk(BaseModel):
    horizon: str = "1 day"
    var_95_percent: float | None = None
    var_99_percent: float | None = None
    cvar_95_percent: float | None = None
    cvar_99_percent: float | None = None
    parametric_var_95_percent: float | None = None
    parametric_var_99_percent: float | None = None


class DistributionMetrics(BaseModel):
    skewness: float | None = None
    excess_kurtosis: float | None = None
    best_day_percent: float | None = None
    worst_day_percent: float | None = None
    positive_days_percent: float | None = None
    observations: int


class BenchmarkRisk(BaseModel):
    ticker: str
    beta: float | None = None
    correlation: float | None = None
    tracking_error_percent: float | None = None
    observations: int


class DrawdownEpisodeOut(BaseModel):
    peak_date: date | None = None
    trough_date: date | None = None
    recovery_date: date | None = None
    depth_percent: float
    days_to_recover: int | None = None
    duration_days: int
    recovered: bool


class StressTestOut(BaseModel):
    name: str
    shock_percent: float
    price: float


class MonteCarloSummary(BaseModel):
    paths: int
    days: int
    seed: int
    bands: dict[str, float]  # final-day price per percentile, e.g. {"p5": 180.1, ...}
    prob_loss: float  # 0..1, share of paths ending below today's price
    prob_drop_20: float  # 0..1, share of paths ending at least 20% lower


class ScoreComponent(BaseModel):
    name: str
    score: float  # 0..100, higher is riskier
    weight: float
    contribution: float  # weighted points toward the 0..100 total
    explanation: str


class AgentStance(BaseModel):
    agent: str
    stance: Stance
    reasons: list[str] = Field(default_factory=list)


class AgentStances(BaseModel):
    fundamental: AgentStance
    technical: AgentStance
    news: AgentStance


class Histogram(BaseModel):
    bins: list[float] = Field(default_factory=list)  # edges in percent, len(counts) + 1
    counts: list[int] = Field(default_factory=list)


class MonteCarloBands(BaseModel):
    days: list[int] = Field(default_factory=list)
    p5: list[float] = Field(default_factory=list)
    p25: list[float] = Field(default_factory=list)
    p50: list[float] = Field(default_factory=list)
    p75: list[float] = Field(default_factory=list)
    p95: list[float] = Field(default_factory=list)


class ChartData(BaseModel):
    dates: list[str] = Field(default_factory=list)
    drawdown: list[float | None] = Field(default_factory=list)  # percent
    rolling_vol_30: list[float | None] = Field(default_factory=list)  # percent
    rolling_vol_90: list[float | None] = Field(default_factory=list)  # percent
    return_histogram: Histogram = Field(default_factory=Histogram)
    monte_carlo_bands: MonteCarloBands = Field(default_factory=MonteCarloBands)


class Scenario(BaseModel):
    name: ScenarioName
    description: str
    basis: TextBasis = "calculated"
    price: float | None = None
    change_percent: float | None = None


class LLMScenario(BaseModel):
    name: ScenarioName
    description: str


class LLMNarrative(BaseModel):
    """Structured output the LLM must return. Only wording, never new numbers."""

    executive_summary: str = Field(min_length=1)
    key_risks: list[str] = Field(min_length=1, max_length=3)
    metric_explanations: dict[str, str] = Field(default_factory=dict)
    scenarios: list[LLMScenario] = Field(min_length=3, max_length=3)
    limitations_summary: str = Field(min_length=1)


class RiskOutput(BaseModel):
    ticker: str
    market: MarketCode | None = None
    as_of: datetime | None = None
    last_price: float | None = None
    last_price_date: date | None = None
    volatility: VolatilityMetric | None = None
    max_drawdown: DrawdownMetric | None = None
    returns_metrics: ReturnsMetrics | None = None
    tail_risk: TailRisk | None = None
    distribution: DistributionMetrics | None = None
    benchmark: BenchmarkRisk | None = None
    drawdown_episodes: list[DrawdownEpisodeOut] = Field(default_factory=list)
    stress_tests: list[StressTestOut] = Field(default_factory=list)
    monte_carlo: MonteCarloSummary | None = None
    risk_score: float | None = None
    score_breakdown: list[ScoreComponent] = Field(default_factory=list)
    agent_stances: AgentStances | None = None
    sector_assessed: bool = True
    financial_risks: list[RiskItem] = Field(default_factory=list)
    sector_risks: list[RiskItem] = Field(default_factory=list)
    conflicts: list[RiskItem] = Field(default_factory=list)
    missing_or_outdated: list[RiskItem] = Field(default_factory=list)
    scenarios: list[Scenario] = Field(default_factory=list)
    executive_summary: TextBlock | None = None
    key_risks: list[TextBlock] = Field(default_factory=list)
    metric_explanations: dict[str, TextBlock] = Field(default_factory=dict)
    limitations: list[str] = Field(default_factory=list)
    limitation_notes: list[TextBlock] = Field(default_factory=list)
    chart_data: ChartData = Field(default_factory=ChartData)
    risk_level: RiskLevel
    status: RiskStatus
    generated_at: datetime = Field(default_factory=_utcnow)
