from datetime import date, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field, model_validator


AnalysisPeriod = Literal["1mo", "3mo", "6mo", "1y", "2y", "5y", "10y", "ytd", "max"]
MarketCode = Literal["US", "NSE", "BSE"]
TechnicalPeriod = Literal["1d", "5d", "1mo", "3mo", "6mo", "1y", "2y", "5y", "10y", "ytd", "max"]
MarketInterval = Literal["1m", "2m", "5m", "15m", "30m", "60m", "90m", "1h", "1d", "5d", "1wk", "1mo", "3mo"]
TechnicalInterval = MarketInterval


class UserPreferenceUpdate(BaseModel):
    market: MarketCode = "US"
    analysis_period: AnalysisPeriod = "1y"


class UserPreferenceResponse(UserPreferenceUpdate):
    model_config = ConfigDict(from_attributes=True)

    updated_at: datetime


class StockSearchResult(BaseModel):
    ticker: str
    name: str
    exchange: str | None = None
    quote_type: str | None = None


class StockSearchResponse(BaseModel):
    results: list[StockSearchResult]
    market: MarketCode
    source: str
    retrieved_at: datetime


class DataSourceInfo(BaseModel):
    provider: str
    url: str
    retrieved_at: datetime


class OHLCVBar(BaseModel):
    date: date
    timestamp: datetime | None = None
    open: float
    high: float
    low: float
    close: float
    volume: int | None = None


class MarketDataResponse(BaseModel):
    ticker: str
    market: MarketCode
    company_name: str
    currency: str | None = None
    exchange: str | None = None
    period: str
    interval: str = "1d"
    prices: list[OHLCVBar]
    warnings: list[str]
    source: DataSourceInfo


class DataQualityReport(BaseModel):
    status: Literal["ok", "warnings"]
    issues: list[str] = Field(default_factory=list)
    cleaning_actions: list[str] = Field(default_factory=list)
    field_reasons: dict[str, str] = Field(default_factory=dict)


class QuoteResponse(BaseModel):
    ticker: str
    market: MarketCode
    company_name: str | None = None
    exchange: str | None = None
    sector: str | None = None
    industry: str | None = None
    currency: str | None = None
    market_status: str | None = None
    exchange_local_time: datetime | None = None
    last_price: float | None = None
    day_change: float | None = None
    day_change_percent: float | None = None
    previous_close: float | None = None
    open: float | None = None
    day_high: float | None = None
    day_low: float | None = None
    fifty_two_week_high: float | None = None
    fifty_two_week_low: float | None = None
    fifty_two_week_position_percent: float | None = None
    volume: int | None = None
    average_volume_20d: float | None = None
    volume_vs_average_percent: float | None = None
    market_cap: float | None = None
    beta: float | None = None
    data_quality: DataQualityReport
    source: DataSourceInfo


class BenchmarkPoint(BaseModel):
    date: date
    stock_rebased: float
    benchmark_rebased: float


class BenchmarkHorizonReturn(BaseModel):
    horizon: Literal["1mo", "3mo", "6mo", "1y"]
    stock_return_percent: float | None = None
    benchmark_return_percent: float | None = None
    relative_strength_percent: float | None = None
    reason: str | None = None


class BenchmarkComparisonResponse(BaseModel):
    ticker: str
    market: MarketCode
    benchmark_ticker: str
    benchmark_name: str
    period: TechnicalPeriod
    currency: str | None = None
    points: list[BenchmarkPoint]
    returns: list[BenchmarkHorizonReturn]
    data_gaps: list[str] = Field(default_factory=list)
    sources: list[DataSourceInfo]


class FundamentalAnalysisRequest(BaseModel):
    ticker: str = Field(pattern=r"^[A-Za-z0-9.^=&_-]{1,30}$")
    period: AnalysisPeriod = "1y"
    market: MarketCode = "US"

    @model_validator(mode="after")
    def normalize_ticker(self) -> "FundamentalAnalysisRequest":
        self.ticker = self.ticker.upper()
        return self


class TechnicalAnalysisRequest(FundamentalAnalysisRequest):
    period: TechnicalPeriod = "1y"
    interval: TechnicalInterval = "1d"


class TechnicalIndicatorPoint(BaseModel):
    date: date
    timestamp: datetime | None = None
    close: float
    open: float | None = None
    high: float | None = None
    low: float | None = None
    volume: int | None = None
    sma_20: float | None = None
    sma_50: float | None = None
    sma_200: float | None = None
    ema_12: float | None = None
    ema_26: float | None = None
    rsi_14: float | None = None
    macd: float | None = None
    macd_signal: float | None = None
    macd_histogram: float | None = None
    volatility_20d_percent: float | None = None
    volatility_1y_percent: float | None = None
    bollinger_upper: float | None = None
    bollinger_middle: float | None = None
    bollinger_lower: float | None = None
    bollinger_percent_b: float | None = None
    bollinger_bandwidth_percent: float | None = None
    atr_14: float | None = None
    volume_sma_20: float | None = None


class TechnicalIndicatorSummary(BaseModel):
    close: float
    open: float | None = None
    high: float | None = None
    low: float | None = None
    volume: int | None = None
    sma_20: float | None = None
    sma_50: float | None = None
    sma_200: float | None = None
    ema_12: float | None = None
    ema_26: float | None = None
    rsi_14: float | None = None
    macd: float | None = None
    macd_signal: float | None = None
    macd_histogram: float | None = None
    volatility_20d_percent: float | None = None
    volatility_1y_percent: float | None = None
    bollinger_upper: float | None = None
    bollinger_middle: float | None = None
    bollinger_lower: float | None = None
    bollinger_percent_b: float | None = None
    bollinger_bandwidth_percent: float | None = None
    atr_14: float | None = None
    volume_sma_20: float | None = None
    volume_vs_average_percent: float | None = None


class TechnicalSignal(BaseModel):
    rule_id: str | None = None
    name: str
    direction: Literal["bullish", "bearish", "neutral"]
    detail: str
    weight: float | None = None


class TechnicalRule(BaseModel):
    rule_id: str
    name: str
    triggered: bool
    direction: Literal["bullish", "bearish", "neutral"]
    evidence: str
    weight: float


class TechnicalAnalysisResponse(BaseModel):
    ticker: str
    market: MarketCode
    company_name: str
    currency: str | None = None
    period: TechnicalPeriod
    interval: TechnicalInterval = "1d"
    trend: Literal["upward", "downward", "mixed"]
    confidence_percent: float | None = None
    score: float | None = None
    summary: str
    indicators: TechnicalIndicatorSummary
    series: list[TechnicalIndicatorPoint]
    chart_data: list[TechnicalIndicatorPoint] = Field(default_factory=list)
    signals: list[TechnicalSignal]
    score_breakdown: list[TechnicalRule] = Field(default_factory=list)
    conditions: list[str]
    data_gaps: list[str]
    warnings: list[str]
    methodology: str
    source: DataSourceInfo


class FundamentalMetrics(BaseModel):
    market_cap: float | None = None
    current_price: float | None = None
    trailing_pe: float | None = None
    price_to_book: float | None = None
    return_on_equity_percent: float | None = None
    profit_margin_percent: float | None = None
    operating_margin_percent: float | None = None
    debt_to_equity_percent: float | None = None
    net_debt: float | None = None
    current_ratio: float | None = None
    revenue_growth_percent: float | None = None
    net_income_growth_percent: float | None = None


class FinancialPeriod(BaseModel):
    period: str
    revenue: float | None = None
    net_income: float | None = None
    total_debt: float | None = None
    cash: float | None = None
    shareholders_equity: float | None = None


class PeerComparison(BaseModel):
    ticker: str
    company_name: str
    market_cap: float | None = None
    trailing_pe: float | None = None
    price_to_book: float | None = None
    return_on_equity_percent: float | None = None
    profit_margin_percent: float | None = None
    debt_to_equity_percent: float | None = None


class FundamentalAnalysisResponse(BaseModel):
    ticker: str
    market: MarketCode
    company_name: str
    sector: str | None = None
    industry: str | None = None
    currency: str | None = None
    exchange: str | None = None
    metrics: FundamentalMetrics
    historical_financials: list[FinancialPeriod]
    peer_comparisons: list[PeerComparison]
    findings: list[str]
    data_gaps: list[str]
    market_data: MarketDataResponse
    source: DataSourceInfo


SentimentLabel = Literal["positive", "neutral", "negative", "insufficient_data"]
NewsEventType = Literal["earnings", "acquisition", "regulatory", "other"]


class NewsSentimentRequest(BaseModel):
    ticker: str = Field(pattern=r"^[A-Za-z0-9.^=&_-]{1,30}$")
    market: MarketCode = "US"
    limit: int = Field(default=10, ge=1, le=30)

    @model_validator(mode="after")
    def normalize_ticker(self) -> "NewsSentimentRequest":
        self.ticker = self.ticker.upper()
        return self


class NewsArticle(BaseModel):
    title: str
    summary: str | None = None
    url: str | None = None
    publisher: str | None = None
    published_at: datetime | None = None
    sentiment_score: float
    sentiment: SentimentLabel
    event_types: list[NewsEventType] = Field(default_factory=list)
    investor_relevance: str | None = None
    uncertainty_indicators: list[str] = Field(default_factory=list)


class ConflictingReportCandidate(BaseModel):
    first_title: str
    first_url: str | None = None
    first_published_at: datetime | None = None
    second_title: str
    second_url: str | None = None
    second_published_at: datetime | None = None
    event_types: list[NewsEventType]
    shared_terms: list[str]
    note: str


class NewsSentimentResponse(BaseModel):
    ticker: str
    market: MarketCode
    articles: list[NewsArticle]
    article_count: int
    sentiment: SentimentLabel
    sentiment_score: float | None = None
    positive_count: int
    neutral_count: int
    negative_count: int
    methodology: str
    conflicting_reports: list[ConflictingReportCandidate] = Field(default_factory=list)
    data_gaps: list[str] = Field(default_factory=list)
    source: DataSourceInfo


class SavedStockCreate(BaseModel):
    ticker: str = Field(pattern=r"^[A-Za-z0-9.^=&_-]{1,30}$")
    market: MarketCode = "US"
    watchlist_name: str = Field(default="My Watchlist", min_length=1, max_length=60)

    @model_validator(mode="after")
    def normalize_fields(self) -> "SavedStockCreate":
        self.ticker = self.ticker.strip().upper()
        self.watchlist_name = self.watchlist_name.strip()
        return self


class SavedStockResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    saved_stock_id: int
    ticker: str
    market: MarketCode
    watchlist_name: str
    created_at: datetime


class ResearchHistoryItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    task_id: int
    ticker: str
    market: MarketCode
    requested_period: AnalysisPeriod
    status: str
    error_message: str | None = None
    created_at: datetime
    completed_at: datetime | None = None


class ResearchReportResponse(ResearchHistoryItem):
    result: dict[str, Any] | None = None


class RegistrationRequest(BaseModel):
    full_name: str = Field(min_length=2, max_length=120)
    email: EmailStr
    password: str = Field(min_length=8, max_length=128)
    confirm_password: str

    @model_validator(mode="after")
    def passwords_match(self) -> "RegistrationRequest":
        if self.password != self.confirm_password:
            raise ValueError("Passwords do not match")
        return self


class LoginRequest(BaseModel):
    email: EmailStr
    password: str


class GoogleAuthRequest(BaseModel):
    credential: str = Field(min_length=20, max_length=8192)


class UserResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    user_id: int
    full_name: str
    email: EmailStr


class TokenResponse(BaseModel):
    access_token: str
    token_type: str
    user: UserResponse
