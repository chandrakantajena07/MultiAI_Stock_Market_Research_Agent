"""Supervisor graph and workflow API. Every agent is mocked; risk runs its real (offline) calculations on mock data."""

import math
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


def _technical(trend: str = "upward") -> TechnicalAnalysisResponse:
    return TechnicalAnalysisResponse(
        ticker="AAPL", market="US", company_name="Apple", period="1y", trend=trend, summary="", score=2.0,
        indicators=TechnicalIndicatorSummary(close=100.0), series=[], signals=[], conditions=[],
        data_gaps=[], warnings=[], methodology="test", source=SOURCE,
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
            return response.json()["task_id"]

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
    assert status["report"]["status"] == "ready_for_report"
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
    assert status["report"]["status"] == "ready_for_report"  # news is optional for the report
    with env.session_factory() as session:
        row = session.scalar(select(AgentResult).where(AgentResult.task_id == task_id, AgentResult.agent_name == "news"))
        assert row.status == "failed" and row.output_json is None and "feed down" in row.error_message


def test_invalid_agent_output_is_routed_to_retry(env):
    agents = env.use(Agents(technical=[{"ticker": "AAPL"}, _technical()]))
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
        assert task.result_json["ticker"] == "AAPL"  # fundamental output, so the old history view still opens it
        names = {row.agent_name: row.status for row in session.scalars(
            select(AgentResult).where(AgentResult.task_id == task_id))}
        assert names == {"fundamental": "success", "technical": "success", "news": "success", "risk": "success"}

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
