import math
from datetime import date, datetime, timedelta, timezone

import numpy as np
import pandas as pd
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app.agents.risk import RiskInput, risk_node, run_risk_agent
from app.agents.risk import metrics as m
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

TODAY = datetime.now(timezone.utc).date()
AS_OF = datetime.combine(TODAY, datetime.min.time(), tzinfo=timezone.utc)
SOURCE = DataSourceInfo(provider="test", url="https://example.com", retrieved_at=AS_OF)
SQRT_252 = math.sqrt(252)


# ---------- builders ----------

def _dated(values: list[float], end: date = TODAY) -> pd.Series:
    index = pd.to_datetime([end - timedelta(days=len(values) - 1 - i) for i in range(len(values))])
    return pd.Series(values, index=index, dtype="float64")


def _bars(values: list[float], end: date = TODAY) -> list[OHLCVBar]:
    return [OHLCVBar(date=d.date(), open=v, high=v, low=v, close=v) for d, v in _dated(values, end).items()]


def _from_returns(returns: list[float], start: float = 100.0) -> list[float]:
    prices = [start]
    for r in returns:
        prices.append(prices[-1] * (1 + r))
    return prices


def _alternating(n_returns: int, r: float, start: float = 100.0) -> list[float]:
    prices = [start]
    for i in range(n_returns):
        prices.append(prices[-1] * math.exp(r if i % 2 == 0 else -r))
    return prices


def _fundamental(net_incomes: list[float], revenues: list[float], sector: str | None = "Technology", **metrics) -> FundamentalAnalysisResponse:
    periods = [
        FinancialPeriod(period=f"{2025 - i}-12-31", revenue=rev, net_income=ni)
        for i, (rev, ni) in enumerate(zip(revenues, net_incomes))
    ]
    market_data = MarketDataResponse(ticker="TEST", market="US", company_name="Test Corp", period="1y", prices=[],
                                     warnings=[], source=SOURCE)
    return FundamentalAnalysisResponse(
        ticker="TEST", market="US", company_name="Test Corp", sector=sector,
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


def _input(prices: list[float], **kwargs) -> RiskInput:
    return RiskInput(ticker="TEST", ohlcv=_bars(prices), as_of=AS_OF, **kwargs)


# 30 returns alternating +2% / -1%: mean 0.005, deviations +-0.015, sample std 0.015 * sqrt(30/29)
PATTERN = pd.Series([0.02, -0.01] * 15)
# 100 returns from -0.050 to 0.049 in steps of 0.001
LADDER = pd.Series([(i - 50) / 1000 for i in range(100)])


# ---------- original metrics ----------

def test_volatility_alternating_log_returns_matches_hand_computation():
    r = 0.01
    vol = annualized_volatility(_dated(_alternating(30, r)))
    assert vol == pytest.approx(r * math.sqrt(30 / 29) * SQRT_252, rel=1e-9)


def test_volatility_ignores_nan_and_raises_on_short_series():
    prices = _alternating(30, 0.01)
    assert not math.isnan(annualized_volatility(_dated(prices[:10] + [np.nan] + prices[10:])))
    with pytest.raises(InsufficientDataError):
        annualized_volatility(_dated(prices[:29]))


def test_max_drawdown_known_value_and_dates():
    prices = [100, 110, 120, 90, 84, 100] + [100 + 2 * i for i in range(1, 16)] + [130, 117] + [120 + i for i in range(10)]
    series = _dated(prices)
    result = max_drawdown(series)
    assert result.value == pytest.approx(-0.30)
    assert (result.peak_date, result.trough_date) == (series.index[2].date(), series.index[4].date())


# ---------- return metrics (hand-computed) ----------

def test_sharpe_known_value():
    std = 0.015 * math.sqrt(30 / 29)
    assert m.sharpe_ratio(PATTERN, 0.0) == pytest.approx(0.005 / std * SQRT_252, rel=1e-9)
    # rf 2.52% a year = 0.0001 a day, so the mean excess return is 0.0049 and std is unchanged
    assert m.sharpe_ratio(PATTERN, 0.0252) == pytest.approx(0.0049 / std * SQRT_252, rel=1e-9)


def test_sortino_and_downside_deviation_known_values():
    # half the returns fall 0.01 below the 0 target: mean squared shortfall = 0.5 * 0.0001
    downside_daily = math.sqrt(0.00005)
    assert m.downside_deviation(PATTERN, 0.0) == pytest.approx(downside_daily * SQRT_252, rel=1e-9)
    assert m.sortino_ratio(PATTERN, 0.0) == pytest.approx(0.005 * 252 / (downside_daily * SQRT_252), rel=1e-9)


def test_annualized_return_and_calmar():
    prices = _dated([100.0] * 29 + [121.0])  # 29 returns, total +21%
    annual = m.annualized_return(prices)
    assert annual == pytest.approx(1.21 ** (252 / 29) - 1, rel=1e-9)
    assert m.calmar_ratio(0.12, -0.30) == pytest.approx(0.4)
    assert math.isnan(m.calmar_ratio(0.12, 0.0))


# ---------- tail risk (hand-computed) ----------

def test_historical_var_and_cvar_known_values():
    # 5% quantile position = 99 * 0.05 = 4.95 -> -0.046 + 0.95 * 0.001 = -0.04505
    assert m.historical_var(LADDER, 0.95) == pytest.approx(0.04505, abs=1e-12)
    # returns at or below -0.04505: -0.050 .. -0.046, mean -0.048
    assert m.historical_cvar(LADDER, 0.95) == pytest.approx(0.048, abs=1e-12)
    # 1% quantile position = 0.99 -> -0.050 + 0.99 * 0.001 = -0.04901; only -0.050 is at or below it
    assert m.historical_var(LADDER, 0.99) == pytest.approx(0.04901, abs=1e-12)
    assert m.historical_cvar(LADDER, 0.99) == pytest.approx(0.050, abs=1e-12)


def test_parametric_var_known_value():
    # mean -0.0005; sample std of an evenly spaced ladder = step * sqrt(n (n + 1) / 12)
    std = 0.001 * math.sqrt(100 * 101 / 12)
    assert m.parametric_var(LADDER, 0.95) == pytest.approx(-(-0.0005 - 1.6448536269514722 * std), rel=1e-9)
    with pytest.raises(ValueError):
        m.parametric_var(LADDER, 0.9)


def test_distribution_stats():
    stats = m.distribution_stats(PATTERN)
    assert (stats.best_day, stats.worst_day, stats.positive_days_percent) == (0.02, -0.01, 50.0)
    assert stats.observations == 30


# ---------- drawdown episodes ----------

def test_drawdown_episodes_known_values():
    rise = [80.0 + i for i in range(20)]  # new highs, no drawdown
    tail = [100, 110, 99, 105, 110, 120, 90, 96, 121, 125, 100, 101, 102]
    series = _dated(rise + tail)
    d = series.index
    episodes = m.drawdown_episodes(series, top=3)

    assert [round(e.depth, 6) for e in episodes] == [-0.25, -0.2, -0.1]
    deepest, current, smallest = episodes
    assert (deepest.peak_date, deepest.trough_date, deepest.recovery_date) == (d[25].date(), d[26].date(), d[28].date())
    assert deepest.days_to_recover == 2
    assert current.recovery_date is None and current.days_to_recover is None
    assert (current.peak_date, current.trough_date) == (d[29].date(), d[30].date())
    assert (smallest.peak_date, smallest.recovery_date) == (d[21].date(), d[24].date())
    assert m.current_drawdown(series) == pytest.approx(102 / 125 - 1)


# ---------- benchmark ----------

def test_beta_correlation_tracking_error_known_values():
    bench_returns = [0.01, -0.005] * 20
    bench = _dated(_from_returns(bench_returns))
    stock = _dated(_from_returns([2 * r for r in bench_returns]))  # exactly twice the index's daily moves
    stats = m.benchmark_stats(stock, bench)
    b = pd.Series(bench_returns)
    assert stats.beta == pytest.approx(2.0, rel=1e-9)
    assert stats.correlation == pytest.approx(1.0, rel=1e-9)
    # stock - bench = bench, so tracking error is the benchmark's own annualized std
    assert stats.tracking_error == pytest.approx(b.std(ddof=1) * SQRT_252, rel=1e-9)
    assert stats.observations == 40


def test_missing_benchmark_is_reported_and_skipped():
    out = run_risk_agent(_input(_alternating(40, 0.005)))
    assert out.benchmark is None
    assert any(item.description == "Benchmark data unavailable" for item in out.missing_or_outdated)


# ---------- stress tests and Monte Carlo ----------

def test_stress_tests_use_last_price_and_worst_20_day_fall():
    prices = [100.0] * 25 + [80.0] + [100.0] * 15  # worst 20-day return is 80 / 100 - 1
    tests = m.stress_tests(_dated(prices))
    assert [round(t.shock, 4) for t in tests] == [-0.1, -0.2, -0.2]
    assert [round(t.price, 4) for t in tests] == [90.0, 80.0, 80.0]


def test_monte_carlo_is_reproducible_with_fixed_seed():
    close = _dated(_alternating(60, 0.01))
    first = m.monte_carlo_gbm(close, paths=500, days=50, seed=7)
    second = m.monte_carlo_gbm(close, paths=500, days=50, seed=7)
    other = m.monte_carlo_gbm(close, paths=500, days=50, seed=8)
    for p in (5, 25, 50, 75, 95):
        np.testing.assert_array_equal(first.percentiles[p], second.percentiles[p])
        assert len(first.percentiles[p]) == 51 and first.percentiles[p][0] == pytest.approx(close.iloc[-1])
    assert (first.prob_loss, first.prob_drop_20) == (second.prob_loss, second.prob_drop_20)
    assert not np.array_equal(first.percentiles[50], other.percentiles[50])
    assert np.all(first.percentiles[5] <= first.percentiles[95])


# ---------- agent: Part A fixes ----------

def test_staleness_is_measured_against_today():
    stale = RiskInput(ticker="TEST", ohlcv=_bars(_alternating(40, 0.005), end=TODAY - timedelta(days=10)))
    fresh = RiskInput(ticker="TEST", ohlcv=_bars(_alternating(40, 0.005), end=TODAY - timedelta(days=1)))
    stale_items = [i for i in run_risk_agent(stale).missing_or_outdated if i.description == "Price data is outdated"]
    assert stale_items and "10 days before today" in stale_items[0].evidence
    assert not any(i.description == "Price data is outdated" for i in run_risk_agent(fresh).missing_or_outdated)


def test_short_history_volatility_label_and_limitation():
    out = run_risk_agent(_input(_alternating(246, 0.005)))
    assert out.volatility.observations == 246 and out.volatility.label == "246 daily returns"
    assert any("246 daily returns, fewer than a full trading year" in note for note in out.limitations)


def test_currently_in_drawdown_when_trough_is_latest_price():
    prices = [100 + i for i in range(30)] + [120, 110, 100]  # ends at its lowest point since the 129 peak
    out = run_risk_agent(_input(prices))
    assert any(r.description == "Currently in drawdown" for r in out.financial_risks)
    assert out.max_drawdown.current_percent == pytest.approx((100 / 129 - 1) * 100, abs=0.01)


def test_sector_not_assessed_without_sector_data():
    out = run_risk_agent(_input(_alternating(40, 0.005)))
    assert out.sector_assessed is False
    assert any(i.description == "Sector risk not assessed (no sector data)" for i in out.missing_or_outdated)
    with_sector = run_risk_agent(_input(_alternating(40, 0.005), fundamental=_fundamental([10.0, 9.0], [100.0, 100.0])))
    assert with_sector.sector_assessed is True


def test_bull_and_bear_scenarios_say_over_one_year_and_carry_prices():
    out = run_risk_agent(_input(_alternating(40, 0.01)))
    by_name = {s.name: s for s in out.scenarios}
    assert "over ~1 year" in by_name["bull"].description and "over ~1 year" in by_name["bear"].description
    assert by_name["bull"].change_percent == pytest.approx(out.volatility.annualized_percent, abs=0.01)
    assert by_name["bear"].change_percent == pytest.approx(-out.volatility.annualized_percent, abs=0.01)


# ---------- agent: score, stances, charts ----------

def test_conflict_matrix_flags_bullish_vs_bearish_pairs():
    fundamental = _fundamental(net_incomes=[10.0, 20.0], revenues=[100.0, 100.0])  # margin 20% -> 10%: high
    out = run_risk_agent(_input(_alternating(40, 0.005), fundamental=fundamental, technical=_technical("upward"),
                                news=_news("negative", AS_OF - timedelta(days=1))))
    stances = out.agent_stances
    assert (stances.fundamental.stance, stances.technical.stance, stances.news.stance) == ("bearish", "bullish", "bearish")
    by_source = {c.source: c for c in out.conflicts}
    assert by_source["technical vs fundamental"].severity == "high"
    assert by_source["news vs technical"].severity == "medium"
    assert "news vs fundamental" not in by_source  # both bearish: they agree


def test_unavailable_agent_never_conflicts():
    out = run_risk_agent(_input(_alternating(40, 0.005), technical=_technical("upward")))
    assert out.agent_stances.fundamental.stance == "unavailable"
    assert out.conflicts == []


def test_risk_score_breakdown_and_level_mapping():
    calm = run_risk_agent(_input(_alternating(60, 0.002)))
    assert 0 <= calm.risk_score <= 100
    assert {c.name for c in calm.score_breakdown} == {"volatility", "drawdown", "tail_risk", "fundamental", "news", "data_quality"}
    assert sum(c.contribution for c in calm.score_breakdown) == pytest.approx(calm.risk_score, abs=0.3)
    wild = run_risk_agent(_input(_alternating(60, 0.04)))  # ~64% volatility -> high regardless of score
    assert wild.volatility.annualized_percent > 40 and wild.risk_level == "high"


def test_chart_series_are_downsampled_to_300_points():
    out = run_risk_agent(_input(_alternating(599, 0.01)))
    chart = out.chart_data
    assert len(chart.dates) == len(chart.drawdown) == len(chart.rolling_vol_30) == len(chart.rolling_vol_90) <= 300
    assert chart.dates[-1] == TODAY.isoformat()
    assert len(chart.monte_carlo_bands.p50) == len(chart.monte_carlo_bands.days) <= 300
    assert len(chart.return_histogram.bins) == len(chart.return_histogram.counts) + 1


def test_too_little_price_history_is_reported_not_raised():
    out = run_risk_agent(RiskInput(ticker="TEST", ohlcv=_bars([100.0] * 10), as_of=AS_OF))
    assert out.volatility is None and out.risk_score is not None
    assert any("too short" in item.description for item in out.missing_or_outdated)


# ---------- LLM ----------

class FailingLLM:
    def __init__(self):
        self.calls = 0

    def generate_structured(self, prompt, schema):
        self.calls += 1
        raise RuntimeError("LLM unavailable")


def _narrative(**overrides) -> dict:
    payload = {
        "executive_summary": "Risk is elevated. Volatility is meaningful. Inputs are partly missing.",
        "key_risks": ["Volatility", "Drawdown", "Missing data"],
        "metric_explanations": {"sharpe": "Return per unit of risk."},
        "scenarios": [
            {"name": "bull", "description": "Upside if swings stay contained."},
            {"name": "base", "description": "Price drifts near the median path."},
            {"name": "bear", "description": "Downside if listed risks materialise."},
        ],
        "limitations_summary": "Several inputs were unavailable.",
    }
    return {**payload, **overrides}


def test_llm_failure_retries_twice_then_returns_partial_calculated_output():
    llm = FailingLLM()
    out = run_risk_agent(_input(_alternating(40, 0.005)), llm_client=llm)
    assert llm.calls == 3  # 1 attempt + 2 retries
    assert out.status == "partial"
    assert all(s.basis == "calculated" for s in out.scenarios)
    assert out.executive_summary.basis == "calculated" and len(out.key_risks) <= 3
    assert any("AI narrative unavailable" in note for note in out.limitations)


def test_llm_output_with_invented_numbers_is_rejected():
    class InventingLLM(FailingLLM):
        def generate_structured(self, prompt, schema):
            self.calls += 1
            return _narrative(executive_summary="Analysts target 999.99 after a merger.")

    llm = InventingLLM()
    out = run_risk_agent(_input(_alternating(40, 0.005)), llm_client=llm)
    assert llm.calls == 3 and out.status == "partial"


def test_llm_success_labels_text_as_ai_interpretation_and_keeps_computed_prices():
    class GoodLLM:
        def generate_structured(self, prompt, schema):
            assert schema is LLMNarrative
            return LLMNarrative(**_narrative())

    baseline = run_risk_agent(_input(_alternating(40, 0.005)))
    out = run_risk_agent(_input(_alternating(40, 0.005)), llm_client=GoodLLM())
    assert out.status == "complete"
    assert out.executive_summary.basis == "ai_interpretation"
    assert all(s.basis == "ai_interpretation" for s in out.scenarios)
    assert [s.price for s in out.scenarios] == [s.price for s in baseline.scenarios]
    assert out.metric_explanations["sharpe"].basis == "ai_interpretation"
    assert out.metric_explanations["beta"].basis == "calculated"
    assert out.limitation_notes[-1].basis == "ai_interpretation"


# ---------- node ----------

@pytest.fixture()
def session_factory():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine)


def test_risk_node_writes_state_and_saves_agent_result(session_factory):
    prices = _bars(_alternating(40, 0.005))
    state = {
        "ticker": "TEST",
        "market": "NSE",
        "as_of": AS_OF,
        "market_data": {"prices": [b.model_dump() for b in prices]},
        "benchmark": {"prices": [b.model_dump() for b in _bars(_alternating(40, 0.004))]},
        "technical": _technical("upward").model_dump(),
    }
    update = risk_node(state, llm_client=FailingLLM(), session_factory=session_factory)

    risk = state["risk"]
    assert update["risk"] is risk and risk.status == "partial"
    assert risk.benchmark.ticker == "^NSEI" and risk.returns_metrics.risk_free_rate_percent == 6.5
    with session_factory() as session:
        row = session.scalars(select(AgentResult)).one()
    assert (row.agent_name, row.status, row.output_json["ticker"]) == ("risk", "partial", "TEST")


def test_risk_node_records_failure(session_factory):
    update = risk_node({"ticker": "TEST", "technical": {"bad": "shape"}}, session_factory=session_factory)
    assert update["risk"] is None
    with session_factory() as session:
        row = session.scalars(select(AgentResult)).one()
    assert row.status == "failed" and row.error_message
