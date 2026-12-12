import math
from datetime import date, datetime, timedelta, timezone

import numpy as np
import pandas as pd
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app.agents.risk import RiskInput, risk_node, run_risk_agent
from app.agents.risk.metrics import InsufficientDataError, annualized_volatility, max_drawdown
from app.agents.risk.schemas import LLMNarrative
from app.db import Base
from app.models import AgentResult
from app.schemas import (
    DataSourceInfo,
    FinancialPeriod,
    FundamentalAnalysisResponse,
    FundamentalMetrics,
    MarketDataResponse,
    NewsArticle,
    NewsSentimentResponse,
    OHLCVBar,
    TechnicalAnalysisResponse,
    TechnicalIndicatorSummary,
)

AS_OF = datetime(2026, 12, 11, tzinfo=timezone.utc)
SOURCE = DataSourceInfo(provider="test", url="https://example.com", retrieved_at=AS_OF)


# ---------- builders ----------

def _dated(values: list[float], end: date = AS_OF.date()) -> pd.Series:
    index = pd.to_datetime([end - timedelta(days=len(values) - 1 - i) for i in range(len(values))])
    return pd.Series(values, index=index, dtype="float64")


def _bars(values: list[float], end: date = AS_OF.date()) -> list[OHLCVBar]:
    series = _dated(values, end)
    return [OHLCVBar(date=d.date(), open=v, high=v, low=v, close=v) for d, v in series.items()]


def _alternating(n_returns: int, r: float, start: float = 100.0) -> list[float]:
    prices = [start]
    for i in range(n_returns):
        prices.append(prices[-1] * math.exp(r if i % 2 == 0 else -r))
    return prices


def _fundamental(net_incomes: list[float], revenues: list[float], **metrics) -> FundamentalAnalysisResponse:
    periods = [
        FinancialPeriod(period=f"{2025 - i}-12-31", revenue=rev, net_income=ni)
        for i, (rev, ni) in enumerate(zip(revenues, net_incomes))
    ]
    market_data = MarketDataResponse(
        ticker="TEST", market="US", company_name="Test Corp", period="1y", prices=[], warnings=[], source=SOURCE
    )
    return FundamentalAnalysisResponse(
        ticker="TEST", market="US", company_name="Test Corp", sector="Technology",
        metrics=FundamentalMetrics(**{"debt_to_equity_percent": 50.0, "profit_margin_percent": 10.0,
                                      "net_income_growth_percent": 5.0, **metrics}),
        historical_financials=periods, peer_comparisons=[], findings=[], data_gaps=[],
        market_data=market_data, source=SOURCE,
    )


def _technical(trend: str) -> TechnicalAnalysisResponse:
    return TechnicalAnalysisResponse(
        ticker="TEST", market="US", company_name="Test Corp", period="1y", trend=trend, summary="",
        indicators=TechnicalIndicatorSummary(close=100.0), series=[], signals=[], conditions=[],
        data_gaps=[], warnings=[], methodology="test", source=SOURCE,
    )


def _news(sentiment: str, published: datetime) -> NewsSentimentResponse:
    article = NewsArticle(title="Headline", sentiment_score=0.5, sentiment=sentiment, published_at=published)
    return NewsSentimentResponse(
        ticker="TEST", market="US", articles=[article], article_count=1, sentiment=sentiment, sentiment_score=0.5,
        positive_count=1, neutral_count=0, negative_count=0, methodology="test", source=SOURCE,
    )


# ---------- metrics: known values ----------

def test_volatility_alternating_log_returns_matches_hand_computation():
    # 30 log returns of +r/-r: mean 0, sample std = r * sqrt(30/29), annualized * sqrt(252)
    r = 0.01
    vol = annualized_volatility(_dated(_alternating(30, r)))
    assert vol == pytest.approx(r * math.sqrt(30 / 29) * math.sqrt(252), rel=1e-9)
    assert vol == pytest.approx(0.161459, abs=1e-6)


def test_volatility_constant_growth_is_zero():
    prices = [100 * 1.01**i for i in range(40)]
    assert annualized_volatility(_dated(prices)) == pytest.approx(0.0, abs=1e-12)


def test_volatility_uses_last_window_returns_only():
    calm = [100.0] * 40  # zero returns, outside the window
    prices = calm + _alternating(30, 0.02, start=100.0)[1:]
    assert annualized_volatility(_dated(prices), window=30) == pytest.approx(
        0.02 * math.sqrt(30 / 29) * math.sqrt(252), rel=1e-9
    )


def test_volatility_ignores_nan_and_raises_on_short_series():
    prices = _alternating(30, 0.01)
    with_nan = prices[:10] + [np.nan] + prices[10:]
    assert not math.isnan(annualized_volatility(_dated(with_nan)))
    with pytest.raises(InsufficientDataError):
        annualized_volatility(_dated(prices[:29]))


def test_max_drawdown_known_value_and_dates():
    prices = [100, 110, 120, 90, 84, 100] + [100 + 2 * i for i in range(1, 16)] + [130, 117] + [120 + i for i in range(10)]
    series = _dated(prices)
    result = max_drawdown(series)
    assert result.value == pytest.approx(-0.30)  # 120 -> 84
    assert result.peak_date == series.index[2].date()
    assert result.trough_date == series.index[4].date()


def test_max_drawdown_monotonic_rise_is_zero():
    result = max_drawdown(_dated([100 + i for i in range(35)]))
    assert result.value == 0.0 and result.peak_date is None and result.trough_date is None


def test_max_drawdown_raises_on_short_series():
    with pytest.raises(InsufficientDataError):
        max_drawdown(_dated([100.0] * 10))


# ---------- agent ----------

def test_conflict_bullish_technicals_vs_declining_profitability():
    fundamental = _fundamental(net_incomes=[10.0, 20.0], revenues=[100.0, 100.0])  # margin 20% -> 10%
    data = RiskInput(
        ticker="TEST", ohlcv=_bars(_alternating(40, 0.005)), fundamental=fundamental,
        technical=_technical("upward"), news=_news("negative", AS_OF - timedelta(days=1)), as_of=AS_OF,
    )
    out = run_risk_agent(data)

    assert any(r.description == "Falling profit margins" and r.severity == "high" for r in out.financial_risks)
    sources = {c.source for c in out.conflicts}
    assert "technical vs fundamental" in sources
    assert "news vs technical" in sources
    assert out.risk_level == "high"
    assert out.status == "complete"


def test_missing_and_outdated_inputs_are_reported():
    stale_end = AS_OF.date() - timedelta(days=10)
    data = RiskInput(
        ticker="TEST", ohlcv=_bars(_alternating(40, 0.005), end=stale_end),
        news=_news("positive", AS_OF - timedelta(days=45)), as_of=AS_OF,
    )
    out = run_risk_agent(data)
    descriptions = {m.description for m in out.missing_or_outdated}

    assert {"Fundamental analysis not available", "Technical analysis not available"} <= descriptions
    assert "Price data is outdated" in descriptions
    assert "News is outdated" in descriptions
    assert out.volatility is not None  # metrics still computed from what is available


def test_too_little_price_history_is_reported_not_raised():
    out = run_risk_agent(RiskInput(ticker="TEST", ohlcv=_bars([100.0] * 10), as_of=AS_OF))
    assert out.volatility is None and out.max_drawdown is None
    assert any("too short" in m.description for m in out.missing_or_outdated)


class FailingLLM:
    def __init__(self):
        self.calls = 0

    def generate_structured(self, prompt, schema):
        self.calls += 1
        raise RuntimeError("LLM unavailable")


def test_llm_failure_retries_twice_then_returns_partial_rule_output():
    llm = FailingLLM()
    out = run_risk_agent(RiskInput(ticker="TEST", ohlcv=_bars(_alternating(40, 0.005)), as_of=AS_OF), llm_client=llm)

    assert llm.calls == 3  # 1 attempt + 2 retries
    assert out.status == "partial"
    assert [s.name for s in out.scenarios] == ["bull", "base", "bear"]
    assert all(s.basis == "rule" for s in out.scenarios)
    assert any("AI narrative unavailable" in note for note in out.limitations)


class InventingLLM:
    def __init__(self):
        self.calls = 0

    def generate_structured(self, prompt, schema):
        self.calls += 1
        return {
            "scenarios": [
                {"name": "bull", "description": "Analysts target 999.99 after a merger."},
                {"name": "base", "description": "Flat."},
                {"name": "bear", "description": "Down."},
            ],
            "limitations_summary": "Uncertain.",
        }


def test_llm_output_with_invented_numbers_is_rejected():
    llm = InventingLLM()
    out = run_risk_agent(RiskInput(ticker="TEST", ohlcv=_bars(_alternating(40, 0.005)), as_of=AS_OF), llm_client=llm)
    assert llm.calls == 3
    assert out.status == "partial"


class GoodLLM:
    def generate_structured(self, prompt, schema):
        assert schema is LLMNarrative
        return LLMNarrative(
            scenarios=[
                {"name": "bull", "description": "Upside if volatility stays contained."},
                {"name": "base", "description": "Price holds near the last close."},
                {"name": "bear", "description": "Downside if listed risks materialise."},
            ],
            limitations_summary="Several inputs were unavailable, so this view is incomplete.",
        )


def test_llm_success_uses_narrative():
    out = run_risk_agent(RiskInput(ticker="TEST", ohlcv=_bars(_alternating(40, 0.005)), as_of=AS_OF), llm_client=GoodLLM())
    assert out.status == "complete"
    assert all(s.basis == "llm" for s in out.scenarios)
    assert out.limitations[-1].startswith("Several inputs")


# ---------- node ----------

@pytest.fixture()
def session_factory():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine)


def test_risk_node_writes_state_and_saves_agent_result(session_factory):
    state = {
        "ticker": "TEST",
        "as_of": AS_OF,
        "market_data": {"prices": [b.model_dump() for b in _bars(_alternating(40, 0.005))]},
        "technical": _technical("upward").model_dump(),
        "fundamental": None,
        "news": None,
    }
    update = risk_node(state, llm_client=FailingLLM(), session_factory=session_factory)

    assert update["risk"] is state["risk"]
    assert state["risk"].status == "partial"
    with session_factory() as session:
        row = session.scalars(select(AgentResult)).one()
    assert row.agent_name == "risk"
    assert row.status == "partial"
    assert row.output_json["ticker"] == "TEST"
    assert row.error_message is None


def test_risk_node_records_failure(session_factory):
    update = risk_node({"ticker": "TEST", "technical": {"bad": "shape"}}, session_factory=session_factory)
    assert update["risk"] is None
    with session_factory() as session:
        row = session.scalars(select(AgentResult)).one()
    assert row.status == "failed" and row.error_message
