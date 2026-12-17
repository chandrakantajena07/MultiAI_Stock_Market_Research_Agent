"""Adapters that run each existing agent from the supervisor state, plus the output checks used by "validate"."""

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel, ValidationError

from ...fundamental_analysis import run_fundamental_analysis
from ...market_data import fetch_benchmark_prices, fetch_market_data
from ...news_sentiment import run_news_sentiment_analysis
from ...schemas import (
    FundamentalAnalysisResponse,
    MarketDataResponse,
    NewsSentimentResponse,
    TechnicalAnalysisResponse,
)
from ...technical_analysis import build_technical_analysis
from ..risk.agent import run_risk_agent
from ..risk.schemas import RiskInput, RiskOutput
from .config import supervisor_settings


@dataclass
class AgentContext:
    ticker: str
    market: str
    period: str
    market_data: MarketDataResponse | None = None
    benchmark_ticker: str | None = None
    benchmark_data: MarketDataResponse | None = None
    results: dict[str, BaseModel] = field(default_factory=dict)


AgentRunner = Callable[[AgentContext], Any]


@dataclass
class AgentRunners:
    """Everything the graph calls out to. Tests replace these with mocks."""

    collect: Callable[[str, str, str], MarketDataResponse]
    benchmark: Callable[[str, str, str], MarketDataResponse | None]
    fundamental: AgentRunner
    technical: AgentRunner
    news: AgentRunner
    risk: AgentRunner

    def agent(self, name: str) -> AgentRunner:
        return getattr(self, name)


def _collect(ticker: str, period: str, market: str) -> MarketDataResponse:
    return fetch_market_data(ticker, period, market, "1d")


def _benchmark(benchmark_ticker: str, period: str, market: str) -> MarketDataResponse | None:
    return fetch_benchmark_prices(benchmark_ticker, period, market)


def _fundamental(ctx: AgentContext) -> FundamentalAnalysisResponse:
    # reuse the prices collect already downloaded; statements and company info are still fetched here
    return run_fundamental_analysis(ctx.ticker, ctx.period, ctx.market, preloaded_market_data=ctx.market_data)


def _technical(ctx: AgentContext) -> TechnicalAnalysisResponse:
    if ctx.market_data is None:
        raise ValueError("No market data was collected")
    return build_technical_analysis(ctx.market_data)  # reuses the shared price download


def _news(ctx: AgentContext) -> NewsSentimentResponse:
    return run_news_sentiment_analysis(ctx.ticker, ctx.market, supervisor_settings.news_article_limit)


def _risk(ctx: AgentContext) -> RiskOutput:
    data = RiskInput(
        ticker=ctx.ticker,
        market=ctx.market,  # type: ignore[arg-type]
        ohlcv=ctx.market_data.prices if ctx.market_data else None,
        fundamental=ctx.results.get("fundamental"),
        technical=ctx.results.get("technical"),
        news=ctx.results.get("news"),
        benchmark_ticker=ctx.benchmark_ticker,
        benchmark_ohlcv=ctx.benchmark_data.prices if ctx.benchmark_data else None,
    )
    return run_risk_agent(data)


def default_runners() -> AgentRunners:
    return AgentRunners(
        collect=_collect,
        benchmark=_benchmark,
        fundamental=_fundamental,
        technical=_technical,
        news=_news,
        risk=_risk,
    )


# ---------- validation ----------

OUTPUT_SCHEMAS: dict[str, type[BaseModel]] = {
    "fundamental": FundamentalAnalysisResponse,
    "technical": TechnicalAnalysisResponse,
    "news": NewsSentimentResponse,
    "risk": RiskOutput,
}

REQUIRED_FIELDS: dict[str, tuple[str, ...]] = {
    "fundamental": ("ticker", "company_name", "metrics", "market_data"),
    "technical": ("ticker", "trend", "indicators"),
    "news": ("ticker", "sentiment", "articles"),
    "risk": ("ticker", "risk_level", "risk_score"),
}


@dataclass
class Validation:
    output: BaseModel | None
    status: str  # success | partial | invalid
    error: str | None = None
    retryable: bool = True  # False when a required field is missing: asking again returns the same gap


def validate_output(agent: str, raw: Any) -> Validation:
    """Check an agent's output against its Pydantic schema and required fields. Never fills in missing data."""
    schema = OUTPUT_SCHEMAS[agent]
    if raw is None:
        return Validation(None, "invalid", "Agent returned no output", retryable=False)
    try:
        output = raw if isinstance(raw, schema) else schema.model_validate(
            raw.model_dump() if isinstance(raw, BaseModel) else raw
        )
    except ValidationError as exc:
        errors = exc.errors()
        first = errors[0]
        location = ".".join(str(part) for part in first["loc"])
        only_missing = all(error["type"] == "missing" for error in errors)
        return Validation(None, "invalid", f"Output failed {schema.__name__} validation at {location}: {first['msg']}",
                          retryable=not only_missing)
    missing = [name for name in REQUIRED_FIELDS[agent] if getattr(output, name, None) in (None, "")]
    if missing:
        return Validation(output, "invalid", f"Output is missing required field(s): {', '.join(missing)}",
                          retryable=False)
    return Validation(output, _usable_status(agent, output))


# Errors that mean the data itself is missing. Calling again returns the same answer, so they are not retried.
_DATA_ERROR_TYPES: tuple[type[BaseException], ...] = (ValueError, KeyError, LookupError)
_MISSING_DATA = re.compile(
    r"\b(no|missing|empty|insufficient|not enough|unavailable)\b.{0,60}\b(data|prices?|history|statements?|financials?)\b",
    re.IGNORECASE,
)


def is_retryable_error(exc: BaseException) -> bool:
    """Retry timeouts and provider/network exceptions; never retry missing-data failures."""
    if isinstance(exc, TimeoutError):
        return True
    if isinstance(exc, _DATA_ERROR_TYPES):
        return False
    return not _MISSING_DATA.search(str(exc))


def _usable_status(agent: str, output: BaseModel) -> str:
    """Valid output that itself reports too little data is 'partial', not 'success'."""
    if agent == "news" and getattr(output, "sentiment", None) == "insufficient_data":
        return "partial"
    if agent == "risk" and getattr(output, "status", "complete") != "complete":
        return "partial"
    return "success"
