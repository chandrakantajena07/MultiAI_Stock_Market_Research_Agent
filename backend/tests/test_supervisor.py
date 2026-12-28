"""Supervisor graph and workflow API. Every agent is mocked; risk runs its real (offline) calculations on mock data."""

import math
import re
import time
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app import research_workflow_api as api
from app.agents.supervisor import AgentRunners, SupervisorSettings
from app.agents.supervisor.runners import _risk as real_risk
from app.db import Base, get_db
from app.main import app
from app.models import AgentResult, ResearchTask, User
from app.schemas import (
    DataSourceInfo,
    FundamentalAnalysisResponse,
    FundamentalMetrics,
    MarketDataResponse,
    NewsArticle,
    NewsSentimentResponse,
    OHLCVBar,
    TechnicalAnalysisResponse,
    TechnicalIndicatorSummary,
)
from app.security import create_access_token

NOW = datetime.now(timezone.utc)
SOURCE = DataSourceInfo(provider="test", url="https://example.com", retrieved_at=NOW)


# ---------- fixtures ----------

def _market_data() -> MarketDataResponse:
    today = NOW.date()
    prices = [100 * math.exp(0.01 * math.sin(i)) * (1 + 0.001 * i) for i in range(80)]
    bars = [OHLCVBar(date=today - timedelta(days=79 - i), open=p, high=p, low=p, close=p) for i, p in enumerate(prices)]
    return MarketDataResponse(ticker="AAPL", market="US", company_name="Apple", period="1y", prices=bars,
                              warnings=[], source=SOURCE)


def _fundamental(growth: float = 5.0) -> FundamentalAnalysisResponse:
    return FundamentalAnalysisResponse(
        ticker="AAPL", market="US", company_name="Apple", sector="Technology",
        metrics=FundamentalMetrics(net_income_growth_percent=growth, revenue_growth_percent=growth,
                                   profit_margin_percent=20.0, debt_to_equity_percent=50.0),
        historical_financials=[], peer_comparisons=[], findings=[], data_gaps=[],
        market_data=_market_data(), source=SOURCE,
    )


def _technical(trend: str = "upward", score: float = 2.0, volatility_1y: float | None = None) -> TechnicalAnalysisResponse:
    last_close = _market_data().prices[-1].close  # same close the supervisor collected
    return TechnicalAnalysisResponse(
        ticker="AAPL", market="US", company_name="Apple", period="1y", trend=trend, summary="", score=score,
        indicators=TechnicalIndicatorSummary(close=last_close, volatility_1y_percent=volatility_1y),
        series=[], signals=[], conditions=[], data_gaps=[], warnings=[], methodology="test", source=SOURCE,
    )


def _news(sentiment: str = "positive") -> NewsSentimentResponse:
    article = NewsArticle(title="Apple beats estimates", sentiment_score=0.4, sentiment=sentiment, published_at=NOW)
    return NewsSentimentResponse(
        ticker="AAPL", market="US", articles=[article], article_count=1, sentiment=sentiment, sentiment_score=0.4,
        positive_count=1, neutral_count=0, negative_count=0, methodology="test", source=SOURCE,
    )


class Agents:
    """Mock agents with call counters. Each behaviour is a list consumed per call (last item repeats)."""

    def __init__(self, **behaviours):
        defaults = {"fundamental": [_fundamental()], "technical": [_technical()], "news": [_news()]}
        self.behaviours = {**defaults, **behaviours}
        self.calls = {name: 0 for name in ("fundamental", "technical", "news", "risk")}
        self.risk_inputs: list[dict] = []

    def _make(self, name):
        def run(ctx):
            self.calls[name] += 1
            plan = self.behaviours[name]
            item = plan[min(self.calls[name], len(plan)) - 1]
            if isinstance(item, Exception):
                raise item
            return item() if callable(item) else item
        return run

    def _risk(self, ctx):
        self.calls["risk"] += 1
        self.risk_inputs.append(dict(ctx.results))
        return real_risk(ctx)

    def runners(self) -> AgentRunners:
        return AgentRunners(
            collect=lambda ticker, period, market: _market_data(),
            benchmark=lambda ticker, period, market: None,
            fundamental=self._make("fundamental"),
            technical=self._make("technical"),
            news=self._make("news"),
            risk=self._risk,
        )


@pytest.fixture
def env(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, autoflush=False)
    with factory() as session:
        session.add_all([User(user_id=1, full_name="Owner", email="owner@example.com", password_hash="x"),
                         User(user_id=2, full_name="Other", email="other@example.com", password_hash="x")])
        session.commit()

    def override_db():
        session = factory()
        try:
            yield session
        finally:
            session.close()

    sleeps: list[float] = []
    monkeypatch.setitem(app.dependency_overrides, get_db, override_db)
    monkeypatch.setitem(api.workflow_hooks, "session_factory", factory)
    monkeypatch.setitem(api.workflow_hooks, "settings", SupervisorSettings(max_retries=2, agent_timeout_seconds=5,
                                                                         backoff_base_seconds=1, sse_poll_seconds=0.01))
    monkeypatch.setitem(api.workflow_hooks, "sleep", sleeps.append)
    monkeypatch.setitem(api.workflow_hooks, "run_inline", True)  # one shared SQLite connection: no worker thread

    class Env:
        client = TestClient(app)
        session_factory = factory
        backoffs = sleeps

        def use(self, agents: Agents) -> Agents:
            monkeypatch.setitem(api.workflow_hooks, "runners", agents.runners())
            return agents

        def headers(self, user_id: int = 1) -> dict[str, str]:
            return {"Authorization": f"Bearer {create_access_token(user_id)}"}

        def start(self, user_id: int = 1, **body) -> int:
            response = self.client.post("/api/research", json={"ticker": "AAPL", "market": "US", **body},
                                        headers=self.headers(user_id))
            assert response.status_code == 202, response.text
            assert response.json()["status"] == "queued"
            task_id = response.json()["task_id"]
            assert response.json()["run_url"] == f"/api/research/{task_id}/run"
            self.run(task_id, user_id)
            return task_id

        def run(self, task_id: int, user_id: int = 1) -> str:
            """Execute the queued run the way the frontend does: POST run_url and read the SSE stream to the end."""
            response = self.client.post(f"/api/research/{task_id}/run", headers=self.headers(user_id))
            assert response.status_code == 200, response.text
            assert response.headers["content-type"].startswith("text/event-stream")
            assert "event: done" in response.text
            return response.text

        def status(self, task_id: int, user_id: int = 1) -> dict:
            response = self.client.get(f"/api/research/{task_id}/status", headers=self.headers(user_id))
            assert response.status_code == 200, response.text
            return response.json()

    return Env()


def _agent(status: dict, name: str) -> dict:
    return next(node for node in status["agents"] if node["name"] == name)


# ---------- graph behaviour ----------

def test_happy_path_completes_and_triggers_report(env):
    agents = env.use(Agents())
    status = env.status(env.start())
    assert status["status"] == "completed"
    assert status["progress_percent"] == 100
    assert status["report"]["status"] == "generated" and status["report"]["generated"] is True
    assert status["plan"] == ["collect", "fundamental", "technical", "news", "risk", "conflicts", "report"]
    for name in ("plan", "collect", "fundamental", "technical", "news", "risk", "conflicts", "report"):
        assert _agent(status, name)["status"] == "success", name
    assert _agent(status, "news")["attempts"] == 1 and _agent(status, "news")["max_attempts"] == 3
    assert agents.calls == {"fundamental": 1, "technical": 1, "news": 1, "risk": 1}
    assert status["conflicts"] == [] and status["unavailable"] == []


def test_news_fails_twice_then_succeeds_on_third_attempt(env):
    agents = env.use(Agents(news=[RuntimeError("feed down"), RuntimeError("feed down"), _news()]))
    status = env.status(env.start())
    news = _agent(status, "news")
    assert news["status"] == "success" and news["attempts"] == 3 and news["error"] is None
    assert agents.calls["news"] == 3 and agents.calls["fundamental"] == 1
    assert env.backoffs == [1, 2]  # exponential backoff 1s then 2s
    assert status["status"] == "completed"


def test_news_always_failing_gives_partial_task_without_invented_news(env):
    agents = env.use(Agents(news=[RuntimeError("feed down")]))
    task_id = env.start()
    status = env.status(task_id)
    news = _agent(status, "news")
    assert status["status"] == "partial"
    assert news["status"] == "failed" and news["attempts"] == 3
    assert news["error"].startswith("News unavailable after 2 retries")
    assert status["unavailable"] == [news["error"]]
    assert _agent(status, "risk")["status"] == "success"
    assert status["missing_inputs"] == ["news"]
    assert "news" not in agents.risk_inputs[0]  # risk got no news at all, not a placeholder
    assert status["report"]["generated"] is True  # news is optional for the report
    report = status["report"]
    assert report["sections"]["news"]["figures"] == {} and report["sections"]["news"]["status"] == "failed"
    assert {"agent": "news", "status": "failed", "error": news["error"]} in report["agent_issues"]
    with env.session_factory() as session:
        row = session.scalar(select(AgentResult).where(AgentResult.task_id == task_id, AgentResult.agent_name == "news"))
        assert row.status == "failed" and row.output_json is None and "feed down" in row.error_message


def test_invalid_agent_output_is_routed_to_retry(env):
    malformed = {**_technical().model_dump(), "trend": "sideways"}  # wrong value, not a missing field
    agents = env.use(Agents(technical=[malformed, _technical()]))
    task_id = env.start()
    status = env.status(task_id)
    assert _agent(status, "technical")["status"] == "success"
    assert _agent(status, "technical")["attempts"] == 2
    assert agents.calls["technical"] == 2
    events = env.client.get(f"/api/research/{task_id}/events", headers=env.headers()).json()["events"]
    assert any(e["node"] == "technical" and e["level"] == "warning" and "validation" in e["message"] for e in events)


def test_agent_timeout_does_not_crash_the_graph(env, monkeypatch):
    monkeypatch.setitem(api.workflow_hooks, "settings", SupervisorSettings(max_retries=0, agent_timeout_seconds=0.2))

    def slow():
        time.sleep(1.0)
        return _fundamental()

    env.use(Agents(fundamental=[slow]))
    status = env.status(env.start())
    fundamental = _agent(status, "fundamental")
    assert fundamental["status"] == "failed" and "Timed out after 0.2s" in fundamental["error"]
    assert _agent(status, "technical")["status"] == "success"
    assert _agent(status, "risk")["status"] == "success"
    assert status["status"] == "partial"  # fundamental is required, so no report
    assert status["report"]["status"] == "not_generated"


def test_conflict_between_bullish_technicals_and_declining_fundamentals(env):
    env.use(Agents(fundamental=[_fundamental(growth=-30.0)], technical=[_technical("upward")]))
    status = env.status(env.start())
    pairs = [sorted(c["agents"]) for c in status["conflicts"]]
    assert ["fundamental", "technical"] in pairs
    conflict = next(c for c in status["conflicts"] if sorted(c["agents"]) == ["fundamental", "technical"])
    assert conflict["severity"] == "high" and "bullish" in conflict["title"] and conflict["explanation"]


def test_market_data_failure_fails_the_task_with_clear_error(env, monkeypatch):
    def unreachable(*_args):
        raise RuntimeError("Yahoo unreachable")

    agents = Agents()
    runners = agents.runners()
    runners.collect = unreachable
    monkeypatch.setitem(api.workflow_hooks, "runners", runners)
    status = env.status(env.start())
    assert status["status"] == "failed"
    assert "Market data unavailable" in status["error_message"] and "Yahoo unreachable" in status["error_message"]
    assert agents.calls == {"fundamental": 0, "technical": 0, "news": 0, "risk": 0}


# ---------- API ----------

def test_retry_endpoint_reruns_only_the_failed_agent(env):
    agents = env.use(Agents(news=[RuntimeError("feed down")]))
    task_id = env.start()
    assert env.status(task_id)["status"] == "partial"
    agents.behaviours["news"] = [_news()]
    before = dict(agents.calls)

    response = env.client.post(f"/api/research/{task_id}/retry/news", headers=env.headers())
    assert response.status_code == 202 and response.json()["agent"] == "news"
    assert env.status(task_id)["status"] == "queued"
    env.run(task_id)

    status = env.status(task_id)
    assert agents.calls["news"] == before["news"] + 1
    assert agents.calls["fundamental"] == before["fundamental"]
    assert agents.calls["technical"] == before["technical"]
    assert agents.calls["risk"] == before["risk"] + 1  # risk, conflicts and report are re-checked
    assert _agent(status, "news")["status"] == "success" and _agent(status, "news")["attempts"] == 1
    assert status["status"] == "completed"
    assert "news" in agents.risk_inputs[-1] and "fundamental" in agents.risk_inputs[-1]
    # a successful agent cannot be "retried"
    assert env.client.post(f"/api/research/{task_id}/retry/technical", headers=env.headers()).status_code == 409


def test_persistence_and_task_ownership(env):
    env.use(Agents())
    task_id = env.start()
    with env.session_factory() as session:
        task = session.get(ResearchTask, task_id)
        assert task.status == "completed" and task.completed_at is not None and task.user_id == 1
        pointer = task.result_json  # small pointer to the report plus agent statuses
        assert pointer["kind"] == "supervisor_workflow" and pointer["report"]["generated"] is True
        assert pointer["agent_statuses"] == {"fundamental": "success", "technical": "success", "news": "success",
                                             "risk": "success"}
        names = {row.agent_name: row.status for row in session.scalars(
            select(AgentResult).where(AgentResult.task_id == task_id))}
        assert names == {"fundamental": "success", "technical": "success", "news": "success", "risk": "success"}

    # the existing history endpoint still returns the fundamental payload for current clients
    old_view = env.client.get(f"/api/research/history/{task_id}", headers=env.headers()).json()
    assert old_view["result"]["ticker"] == "AAPL" and old_view["result"]["metrics"]["profit_margin_percent"] == 20.0

    history = env.client.get("/api/research", headers=env.headers()).json()
    assert [row["task_id"] for row in history] == [task_id] and history[0]["status"] == "completed"

    other = env.headers(2)
    assert env.client.get(f"/api/research/{task_id}/status", headers=other).status_code == 404
    assert env.client.get(f"/api/research/{task_id}/events", headers=other).status_code == 404
    assert env.client.post(f"/api/research/{task_id}/retry/news", headers=other).status_code == 404
    assert env.client.get("/api/research", headers=other).json() == []
    assert env.client.get(f"/api/research/{task_id}/status").status_code == 401


def test_events_stream_as_sse_and_poll_with_after(env):
    env.use(Agents())
    task_id = env.start()
    response = env.client.get(f"/api/research/{task_id}/events",
                              headers={**env.headers(), "Accept": "text/event-stream"})
    assert response.headers["content-type"].startswith("text/event-stream")
    body = response.text
    assert "data: " in body and body.rstrip().endswith('data: {"status": "completed"}')
    assert "event: done" in body

    polled = env.client.get(f"/api/research/{task_id}/events?after=2", headers=env.headers()).json()
    assert polled["finished"] is True and polled["events"][0]["index"] == 3
    assert {"timestamp", "node", "level", "message", "duration"} <= set(polled["events"][0])


# ---------- adaptive supervisor ----------

def test_missing_data_is_not_retried(env):
    agents = env.use(Agents(
        fundamental=[ValueError("No annual financial statements were available"), _fundamental()],
        technical=[{"ticker": "AAPL"}, _technical()],  # required fields missing
    ))
    status = env.status(env.start())
    for name in ("fundamental", "technical"):
        node = _agent(status, name)
        assert node["status"] == "failed" and node["attempts"] == 1, name
        assert "required data is missing, so the call was not retried" in node["error"]
    assert agents.calls["fundamental"] == 1 and agents.calls["technical"] == 1
    assert env.backoffs == []


def test_timeouts_are_still_retried(env, monkeypatch):
    monkeypatch.setitem(api.workflow_hooks, "settings", SupervisorSettings(max_retries=2, agent_timeout_seconds=0.2))

    def slow():
        time.sleep(1.0)
        return _fundamental()

    agents = env.use(Agents(fundamental=[slow, _fundamental()]))
    status = env.status(env.start())
    assert _agent(status, "fundamental")["status"] == "success"
    assert _agent(status, "fundamental")["attempts"] == 2 and agents.calls["fundamental"] == 2
    assert env.backoffs == [1]


def test_insufficient_news_is_partial_and_not_retried(env):
    insufficient = _news().model_copy(update={"sentiment": "insufficient_data", "sentiment_score": None})
    agents = env.use(Agents(news=[insufficient]))
    status = env.status(env.start())
    assert _agent(status, "news")["status"] == "partial" and agents.calls["news"] == 1
    events = env.client.get(f"/api/research/{status['task_id']}/events", headers=env.headers()).json()["events"]
    assert any("insufficient_data: marked partial, not retried" in e["message"] for e in events)


def test_plan_notes_for_short_history_and_missing_benchmark(env):
    env.use(Agents())
    status = env.status(env.start())
    notes = status["plan_notes"]
    assert any("SMA 200" in note and "Technical analysis still runs" in note for note in notes)
    assert any("Benchmark ^GSPC" in note and "unavailable to risk" in note for note in notes)
    assert _agent(status, "technical")["status"] == "success"  # not dropped


def test_fundamental_runner_receives_the_collected_prices(monkeypatch):
    from app.agents.supervisor import runners
    from app.agents.supervisor.runners import AgentContext

    seen = {}

    def fake(ticker, period, market, preloaded_market_data=None):
        seen["prices"] = preloaded_market_data
        return _fundamental()

    monkeypatch.setattr(runners, "run_fundamental_analysis", fake)
    collected = _market_data()
    runners._fundamental(AgentContext(ticker="AAPL", market="US", period="1y", market_data=collected))
    assert seen["prices"] is collected


def test_fundamental_analysis_skips_history_download_when_prices_are_preloaded(monkeypatch):
    import pandas as pd

    from app import fundamental_analysis

    class NoHistoryTicker:
        financials = balance_sheet = cashflow = pd.DataFrame()

        def get_info(self):
            return {"shortName": "Apple"}

        def history(self, **_kwargs):
            raise AssertionError("history must not be downloaded twice")

    monkeypatch.setattr(fundamental_analysis.yf, "Ticker", lambda _ticker: NoHistoryTicker())
    monkeypatch.setattr(fundamental_analysis, "_peer_comparisons", lambda *args: ([], None))
    collected = _market_data()
    result = fundamental_analysis.run_fundamental_analysis("AAPL", preloaded_market_data=collected)
    assert result.market_data.prices == collected.prices


def test_volatility_mismatch_is_recorded_without_changing_numbers(env):
    env.use(Agents(technical=[_technical(volatility_1y=250.0)]))
    task_id = env.start()
    status = env.status(task_id)
    check = next(c for c in status["cross_checks"] if c["check"] == "volatility")
    assert check["status"] == "mismatch" and check["values"][0] == 250.0
    mismatch = next(c for c in status["conflicts"] if c.get("type") == "mismatch")
    assert mismatch["agents"] == ["technical", "risk"]
    assert mismatch["values"]["technical.indicators.volatility_1y_percent"] == 250.0
    with env.session_factory() as session:  # the technical agent's own figure is untouched
        row = session.scalar(select(AgentResult).where(AgentResult.task_id == task_id,
                                                       AgentResult.agent_name == "technical"))
        assert row.output_json["indicators"]["volatility_1y_percent"] == 250.0
    prices = [c for c in status["cross_checks"] if c["check"] == "last_price"]
    assert [c["status"] for c in prices] == ["matched", "matched"]


def test_missing_figure_is_not_compared(env):
    env.use(Agents())  # technical has no one-year volatility
    check = next(c for c in env.status(env.start())["cross_checks"] if c["check"] == "volatility")
    assert check["status"] == "not_compared"
    assert "technical.indicators.volatility_1y_percent" in check["note"]


def test_bullish_vs_bearish_conflict_has_a_resolution(env):
    env.use(Agents(fundamental=[_fundamental(growth=-30.0)], technical=[_technical("upward", score=0.5)]))
    status = env.status(env.start())
    conflict = next(c for c in status["conflicts"] if sorted(c["agents"]) == ["fundamental", "technical"])
    resolution = conflict["resolution"]
    assert conflict["title"] and conflict["explanation"]  # the conflict itself is kept
    assert resolution["weaker_side"] == "technical"
    assert "technical score is only 0.5" in resolution["summary"]
    assert "is the risk agent's score" in resolution["summary"]
    assert "not a buy, sell or hold recommendation" in resolution["summary"]
    assert resolution["status"] in ("resolved", "unresolved")
    for word in (" buy ", " sell ", " hold "):
        assert word not in resolution["summary"].replace("not a buy, sell or hold", "")


NUMBER = re.compile(r"\d+(?:\.\d+)?")


def _numbers(value) -> list[float]:
    """Every number in a JSON value: numeric values and digits inside strings (keys are ignored)."""
    if isinstance(value, bool) or value is None:
        return []
    if isinstance(value, (int, float)):
        return [abs(float(value))]
    if isinstance(value, str):
        return [float(n) for n in NUMBER.findall(value)]
    if isinstance(value, dict):
        return [n for item in value.values() for n in _numbers(item)]
    if isinstance(value, list):
        return [n for item in value for n in _numbers(item)]
    return []


def test_report_is_generated_from_agent_figures_only(env):
    env.use(Agents())
    task_id = env.start()
    status = env.status(task_id)
    report = status["report"]
    assert report["generated"] is True and report["status"] == "generated"
    assert (report["ticker"], report["market"], report["period"]) == ("AAPL", "US", "1y")
    assert set(report["sections"]) == {"fundamental", "technical", "news", "risk", "market_data"}
    assert report["sections"]["technical"]["source"] == "technical"
    assert report["sections"]["fundamental"]["figures"]["profit_margin_percent"] == 20.0
    assert "investment advice" in report["disclaimer"]

    with env.session_factory() as session:
        risk_json = session.scalar(select(AgentResult).where(AgentResult.task_id == task_id,
                                                             AgentResult.agent_name == "risk")).output_json
    sources = [_fundamental().model_dump(mode="json"), _technical().model_dump(mode="json"),
               _news().model_dump(mode="json"), _market_data().model_dump(mode="json"), risk_json, "1y"]
    allowed: set[float] = set()
    for number in _numbers(sources):
        allowed |= {number, round(number), round(number, 1), round(number, 2)}
    found = _numbers(report)
    assert len(found) > 20  # the check is not passing on an empty report
    invented = [n for n in found if n not in allowed]
    assert invented == []


def test_missing_required_agent_keeps_report_not_generated(env):
    env.use(Agents(technical=[ValueError("No price history for indicators")]))
    status = env.status(env.start())
    assert status["report"]["status"] == "not_generated" and not status["report"].get("generated")
    assert "technical" in status["report"]["reason"]
    assert status["status"] == "partial"


def test_question_is_stored_quoted_and_answered(env):
    env.use(Agents(news=[RuntimeError("feed down")]))
    question = "How risky is AAPL and what does the news say?"
    task_id = env.start(question=question)
    status = env.status(task_id)
    assert status["question"] == question
    events = env.client.get(f"/api/research/{task_id}/events", headers=env.headers()).json()["events"]
    assert f'Question: "{question}"' in events[0]["message"]
    overview = status["report"]["overview"]
    assert overview.startswith(f'On "{question}"')
    assert "The risk agent scores it" in overview
    assert "The news part of the question cannot be answered because the news analysis is unavailable" in overview


def test_no_question_keeps_the_default_overview_and_long_questions_are_rejected(env):
    env.use(Agents())
    status = env.status(env.start())
    assert status["question"] is None and status["report"]["overview"].startswith("Apple (AAPL, US, period 1y).")
    response = env.client.post("/api/research", json={"ticker": "AAPL", "question": "x" * 501}, headers=env.headers())
    assert response.status_code == 422