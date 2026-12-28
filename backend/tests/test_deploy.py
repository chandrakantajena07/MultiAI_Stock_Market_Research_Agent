"""Deployment readiness: health, CORS, DB URL handling, DB-only run state, deadlines, stale runs, limits, settings."""

import time
from datetime import timedelta

import pytest
from pydantic import ValidationError

from app import research_workflow_api as api
from app.agents.supervisor import SupervisorSettings
from app.config import Settings
from app.db import SQLITE_FALLBACK, normalize_database_url
from app.main import app
from app.models import AgentResult, ResearchTask, ResearchWorkflow, utc_now
from tests.test_supervisor import Agents, _agent, _technical, env  # noqa: F401 - env is a fixture


# ---------- health and HTTP hardening ----------

def test_health_reports_version_and_db(env):  # noqa: F811
    response = env.client.get("/api/health")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok" and body["database"] == "ok" and body["version"]
    assert "postgres" not in response.text and "sqlite" not in response.text  # no connection details
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["x-frame-options"] == "DENY"
    assert response.headers["referrer-policy"] == "strict-origin-when-cross-origin"


def test_cors_allows_only_configured_origins(env):  # noqa: F811
    allowed = env.client.options("/api/auth/me", headers={
        "Origin": "http://localhost:5173", "Access-Control-Request-Method": "GET",
        "Access-Control-Request-Headers": "authorization"})
    assert allowed.status_code == 200
    assert allowed.headers["access-control-allow-origin"] == "http://localhost:5173"
    assert allowed.headers["access-control-allow-credentials"] == "true"
    denied = env.client.options("/api/auth/me", headers={
        "Origin": "https://evil.example", "Access-Control-Request-Method": "GET"})
    assert "access-control-allow-origin" not in denied.headers
    simple = env.client.get("/api/health", headers={"Origin": "https://evil.example"})
    assert "access-control-allow-origin" not in simple.headers


def test_oversized_body_rejected_and_validation_errors_do_not_echo_input(env):  # noqa: F811
    big = env.client.post("/api/auth/login", content=b"x" * 1_100_000,
                          headers={"Content-Type": "application/json", "Content-Length": "1100000"})
    assert big.status_code == 413
    bad = env.client.post("/api/auth/login", json={"email": "not-an-email", "password": "Sup3r-secret-pw"})
    assert bad.status_code == 422 and "Sup3r-secret-pw" not in bad.text


# ---------- settings and database URL ----------

@pytest.mark.parametrize("raw, expected", [
    ("postgres://u:p@ep-x.neon.tech/db", "postgresql+psycopg://u:p@ep-x.neon.tech/db?sslmode=require"),
    ("postgresql://u:p@db.supabase.co:6543/postgres?sslmode=require",
     "postgresql+psycopg://u:p@db.supabase.co:6543/postgres?sslmode=require"),
    ("postgresql+psycopg2://u:p@host.example/db?sslmode=disable", "postgresql+psycopg://u:p@host.example/db?sslmode=disable"),
    ("postgresql+psycopg://postgres:postgres@localhost:5433/stock", "postgresql+psycopg://postgres:postgres@localhost:5433/stock"),
])
def test_database_url_normalization(raw, expected):
    assert normalize_database_url(raw) == expected


def test_sqlite_only_outside_production():
    assert normalize_database_url("") == SQLITE_FALLBACK
    with pytest.raises(RuntimeError):
        normalize_database_url("", production=True)
    with pytest.raises(RuntimeError):
        normalize_database_url("sqlite:///x.db", production=True)
    with pytest.raises(RuntimeError):
        normalize_database_url("mysql://u:p@h/db")


def test_production_refuses_weak_jwt_secret_and_missing_database():
    with pytest.raises(ValidationError):
        Settings(environment="production", jwt_secret_key="short", database_url="postgres://u:p@h/db")
    with pytest.raises(ValidationError):
        Settings(environment="production", jwt_secret_key="x" * 40, database_url="")
    ok = Settings(environment="production", jwt_secret_key="x" * 40, database_url="postgres://u:p@h/db",
                  frontend_origins="https://app.example.com, *")
    assert ok.cookie_secure and not ok.create_tables_on_start
    assert ok.allowed_origins == ["https://app.example.com"]  # "*" is never allowed with credentials


# ---------- research runs on serverless ----------

def test_run_state_lives_in_the_database(env):  # noqa: F811
    agents = env.use(Agents())
    created = env.client.post("/api/research", json={"ticker": "AAPL"}, headers=env.headers())
    task_id = created.json()["task_id"]
    assert env.status(task_id)["status"] == "queued"
    assert agents.calls["fundamental"] == 0  # creating a run executes nothing
    env.run(task_id)
    assert env.status(task_id)["status"] == "completed"
    # what another instance would see: the status endpoint reads the stored row, not process memory
    with env.session_factory() as session:
        workflow = session.get(ResearchWorkflow, task_id)
        workflow.snapshot_json = {**workflow.snapshot_json, "plan_notes": ["edited directly in the database"]}
        session.commit()
    assert env.status(task_id)["plan_notes"] == ["edited directly in the database"]
    # a second /run only follows the finished run: nothing executes twice
    calls = dict(agents.calls)
    stream = env.run(task_id)
    assert agents.calls == calls and '"status": "completed"' in stream


def test_run_requires_ownership(env):  # noqa: F811
    env.use(Agents())
    task_id = env.client.post("/api/research", json={"ticker": "AAPL"}, headers=env.headers(1)).json()["task_id"]
    assert env.client.post(f"/api/research/{task_id}/run", headers=env.headers(2)).status_code == 404
    assert env.client.post(f"/api/research/{task_id}/run").status_code == 401
    assert env.status(task_id)["status"] == "queued"


def test_deadline_marks_the_run_partial(env, monkeypatch):  # noqa: F811
    monkeypatch.setitem(api.workflow_hooks, "settings", SupervisorSettings(
        max_retries=2, agent_timeout_seconds=10, backoff_base_seconds=1, sse_poll_seconds=0.01,
        run_deadline_seconds=3.5, report_reserve_seconds=2))
    slow = lambda: (time.sleep(3), _technical())[1]  # noqa: E731 - longer than the time left
    env.use(Agents(technical=[slow]))
    started = time.monotonic()
    task_id = env.start()
    assert time.monotonic() - started < 8
    status = env.status(task_id)
    assert status["status"] == "partial"
    technical = _agent(status, "technical")
    assert technical["status"] == "failed" and "time limit" in technical["error"]
    assert _agent(status, "fundamental")["status"] == "success"
    assert any("time limit" in item for item in status["unavailable"])


def test_stale_runs_are_finished_not_left_running(env):  # noqa: F811
    env.use(Agents())
    never = env.client.post("/api/research", json={"ticker": "AAPL"}, headers=env.headers()).json()["task_id"]
    cut = env.client.post("/api/research", json={"ticker": "MSFT"}, headers=env.headers()).json()["task_id"]
    old = utc_now() - timedelta(hours=1)
    with env.session_factory() as session:
        session.get(ResearchWorkflow, never).updated_at = old
        task = session.get(ResearchTask, cut)
        task.status = "running"  # as if the platform killed the request mid-run
        workflow = session.get(ResearchWorkflow, cut)
        workflow.snapshot_json = {**workflow.snapshot_json, "statuses": {
            **workflow.snapshot_json["statuses"], "fundamental": "success", "technical": "running"}}
        workflow.updated_at = old
        session.add(AgentResult(task_id=cut, agent_name="fundamental", ticker="MSFT", status="success"))
        session.commit()
    first = env.status(never)
    assert first["status"] == "failed" and "never started" in first["error_message"]
    second = env.status(cut)
    assert second["status"] == "partial" and "cut off" in second["error_message"]
    assert _agent(second, "technical")["status"] == "failed"
    events = env.client.get(f"/api/research/{cut}/events", headers=env.headers()).json()
    assert events["finished"] is True and "cut off" in events["events"][-1]["message"]


def test_daily_limit_on_research_runs(env, monkeypatch):  # noqa: F811
    from app.config import settings

    env.use(Agents())
    monkeypatch.setattr(settings, "research_daily_limit", 2)
    for _ in range(2):
        assert env.client.post("/api/research", json={"ticker": "AAPL"}, headers=env.headers()).status_code == 202
    blocked = env.client.post("/api/research", json={"ticker": "AAPL"}, headers=env.headers())
    assert blocked.status_code == 429 and "Daily limit" in blocked.json()["detail"]
    other_user = env.client.post("/api/research", json={"ticker": "AAPL"}, headers=env.headers(2))
    assert other_user.status_code == 202  # limits are per user


def test_app_has_no_background_tasks():
    from fastapi.routing import APIRoute

    for route in app.routes:
        if isinstance(route, APIRoute):
            assert "background" not in route.dependant.path_params  # sanity
            assert all(p.name != "background" for p in route.dependant.query_params)
    import inspect

    source = inspect.getsource(api)
    assert "BackgroundTasks" not in source and "add_task" not in source
