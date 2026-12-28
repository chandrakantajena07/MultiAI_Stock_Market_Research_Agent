"""Supervisor workflow API: create a research run, execute it inside a streaming request, follow it (SSE or
polling), retry an agent, list runs.

Serverless-safe: nothing runs after a response is sent. POST /api/research only creates the task; the client then
calls POST /api/research/{id}/run, which executes the supervisor graph while streaming its progress (SSE). All state
lives in the database, so status and event requests can hit any instance, and a run cut off by the platform's time
limit is detected as stale and finished as "partial".
"""

import json
import threading
import time
from collections.abc import Callable, Iterator
from datetime import timedelta
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field, ValidationError, model_validator
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from .agents.supervisor.config import SupervisorSettings, supervisor_settings
from .agents.supervisor.state import ANALYSIS_AGENTS, WORKFLOW_NODES
from .agents.supervisor.tracker import empty_snapshot
from .config import settings as app_settings
from .db import get_db
from .market_data import normalize_ticker
from .models import AgentResult, ResearchTask, ResearchWorkflow, User, utc_now
from .schemas import AnalysisPeriod, MarketCode
from .security import get_user_id
from .usage import enforce_daily_limit

# Display names, kept here so importing the API does not load LangGraph (cold start); must match graph.LABELS.
LABELS = {
    "plan": "Supervisor", "collect": "Market data", "fundamental": "Fundamental", "technical": "Technical",
    "news": "News", "risk": "Risk", "conflicts": "Conflicts", "report": "Report",
}
SSE_HEADERS = {"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no", "Connection": "keep-alive"}
HEARTBEAT_SECONDS = 15.0

router = APIRouter(prefix="/api/research", tags=["research workflow"])

TERMINAL = {"completed", "partial", "failed"}
AGENT_NODES = (*ANALYSIS_AGENTS, "risk")
AnalysisAgent = Literal["fundamental", "technical", "news"]

# Overridable for tests: DB sessions, agents, limits, sleep function, the report LLM client, and run_inline
# (run the graph before streaming instead of in a worker thread; for single-connection test databases).
workflow_hooks: dict[str, Any] = {"session_factory": None, "runners": None, "settings": None, "sleep": None,
                                  "report_llm": None, "run_inline": False}


def _settings() -> SupervisorSettings:
    return workflow_hooks["settings"] or supervisor_settings


def _session_factory() -> Callable[[], Session]:
    if workflow_hooks["session_factory"] is not None:
        return workflow_hooks["session_factory"]
    from .db import SessionLocal

    return SessionLocal


def workflow_user(request: Request, db: Session = Depends(get_db)) -> User:
    user = db.get(User, get_user_id(request))
    if not user:
        raise HTTPException(status_code=401, detail="User account no longer exists")
    return user


class ResearchRunRequest(BaseModel):
    ticker: str = Field(pattern=r"^[A-Za-z0-9.^=&_-]{1,30}$")
    market: MarketCode = "US"
    period: AnalysisPeriod = "1y"
    agents: list[AnalysisAgent] | None = None  # default: all analysis agents
    question: str | None = Field(default=None, max_length=500)  # answered in the report overview

    @model_validator(mode="after")
    def upper_ticker(self) -> "ResearchRunRequest":
        self.ticker = self.ticker.upper()
        self.question = (self.question or "").strip() or None
        return self


class ResearchRunResponse(BaseModel):
    task_id: int
    status: str
    agent: str | None = None
    run_url: str | None = None  # POST here (streams SSE) to execute the queued run


# ---------- helpers ----------

def _owned_task(db: Session, task_id: int, user: User) -> ResearchTask:
    task = db.scalar(select(ResearchTask).where(ResearchTask.task_id == task_id, ResearchTask.user_id == user.user_id))
    workflow = db.get(ResearchWorkflow, task_id) if task is not None else None
    if task is None or workflow is None:
        raise HTTPException(status_code=404, detail="Research task not found")
    expire_if_stale(db, task, workflow)
    return task


def _run_kwargs() -> dict[str, Any]:
    kwargs: dict[str, Any] = {"session_factory": _session_factory()}
    for key in ("runners", "settings", "sleep", "report_llm"):
        if workflow_hooks[key] is not None:
            kwargs[key] = workflow_hooks[key]
    return kwargs


def _previous_results(db: Session, task_id: int, rerun: list[str]) -> dict[str, Any]:
    """Saved outputs of the agents that are not re-run, so a retry does not repeat finished work."""
    from .agents.supervisor.runners import OUTPUT_SCHEMAS  # lazy: pulls in the agents

    previous: dict[str, Any] = {}
    for row in db.scalars(select(AgentResult).where(AgentResult.task_id == task_id)):
        if row.agent_name in ANALYSIS_AGENTS and row.agent_name not in rerun and row.output_json \
                and row.status in ("success", "partial"):
            try:
                previous[row.agent_name] = OUTPUT_SCHEMAS[row.agent_name].model_validate(row.output_json)
            except ValidationError:
                continue  # an unreadable stored output is treated as missing, never repaired
    return previous


def expire_if_stale(db: Session, task: ResearchTask, workflow: ResearchWorkflow) -> bool:
    """Finish a run that stopped making progress (cut off by the platform's time limit, a crash or a dropped
    request) as partial or failed, so it never stays "running" forever. Returns True when it changed the task."""
    if task.status not in ("queued", "running"):
        return False
    last = workflow.updated_at or task.created_at
    if last is None or utc_now() - last < timedelta(seconds=_settings().stale_after_seconds):
        return False
    snapshot = {**empty_snapshot(_settings().max_attempts), **(workflow.snapshot_json or {})}
    statuses = dict(snapshot["statuses"])
    usable = [a for a in (*ANALYSIS_AGENTS, "risk") if statuses.get(a) in ("success", "partial")]
    if task.status == "queued":
        reason = "The run was created but never started. Start a new run."
    else:
        reason = ("The run was cut off before it finished (server time limit or restart). "
                  "Results saved before that are kept; retry the failed agents.")
    errors = dict(snapshot["errors"])
    for node, node_status in statuses.items():
        if node_status in ("running", "pending"):
            statuses[node] = "failed" if node in (*ANALYSIS_AGENTS, "risk") and node_status == "running" else "skipped"
            if statuses[node] == "failed":
                errors[node] = f"{LABELS.get(node, node)} interrupted: {reason}"
    final = "partial" if usable else "failed"
    events = list(workflow.events_json or [])
    events.append({"index": len(events), "timestamp": utc_now().isoformat() + "Z", "node": "plan",
                   "level": "error", "message": reason, "duration": None})
    workflow.snapshot_json = {**snapshot, "statuses": statuses, "errors": errors, "final_status": final,
                              "fatal_error": None if usable else reason, "finished_at": time.time(),
                              "unavailable": [*(snapshot.get("unavailable") or []), reason], "pending_run": None}
    workflow.events_json = events
    task.status = final
    task.error_message = reason[:500]
    task.completed_at = utc_now()
    db.commit()
    return True


def _elapsed(snapshot: dict[str, Any]) -> float | None:
    started = snapshot.get("started_at")
    if not started:
        return None
    return round((snapshot.get("finished_at") or time.time()) - started, 1)


def _status_payload(task: ResearchTask, workflow: ResearchWorkflow) -> dict[str, Any]:
    settings = _settings()
    snapshot = {**empty_snapshot(settings.max_attempts), **(workflow.snapshot_json or {})}
    statuses = snapshot["statuses"]
    nodes = []
    for node in WORKFLOW_NODES:
        nodes.append({
            "name": node,
            "label": LABELS[node],
            "status": statuses.get(node, "pending"),
            "attempts": snapshot["attempts"].get(node, 0) if node in AGENT_NODES else None,
            "max_attempts": snapshot["max_attempts"] if node in AGENT_NODES else None,
            "duration_seconds": snapshot["durations"].get(node),
            "error": snapshot["errors"].get(node),
        })
    counted = [n for n in nodes if n["status"] != "skipped"]
    done = [n for n in counted if n["status"] in ("success", "partial", "failed")]
    progress = 100 if task.status in TERMINAL else round(100 * len(done) / max(1, len(counted)))
    return {
        "task_id": task.task_id,
        "ticker": task.ticker,
        "market": task.market,
        "period": task.requested_period,
        "status": task.status,
        "progress_percent": progress,
        "elapsed_seconds": _elapsed(snapshot),
        "plan": snapshot["plan"],
        "plan_notes": snapshot["plan_notes"],
        "question": snapshot["question"],
        "agents": nodes,
        "cross_checks": snapshot["cross_checks"],
        "conflicts": snapshot["conflicts"],
        "missing_inputs": snapshot["missing_inputs"],
        "unavailable": snapshot.get("unavailable") or [],
        "report": snapshot["report"],
        "error_message": task.error_message,
        "event_count": len(workflow.events_json or []),
        "run_url": f"/api/research/{task.task_id}/run" if task.status == "queued" else None,
        "created_at": task.created_at,
        "completed_at": task.completed_at,
    }


# ---------- routes ----------

@router.post("", response_model=ResearchRunResponse, status_code=status.HTTP_202_ACCEPTED)
def start_research(
    payload: ResearchRunRequest,
    user: User = Depends(workflow_user),
    db: Session = Depends(get_db),
) -> ResearchRunResponse:
    """Create a queued run. Nothing runs yet: POST the returned run_url to execute it (streams progress)."""
    try:
        ticker = normalize_ticker(payload.ticker, payload.market)
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    enforce_daily_limit(db, user.user_id, "research", app_settings.research_daily_limit, "research runs")
    task = ResearchTask(user_id=user.user_id, ticker=ticker, market=payload.market,
                        requested_period=payload.period, status="queued")
    db.add(task)
    db.flush()
    snapshot = {**empty_snapshot(_settings().max_attempts), "question": payload.question,
                "pending_run": {"agents": payload.agents, "rerun": None}}
    db.add(ResearchWorkflow(task_id=task.task_id, snapshot_json=snapshot, events_json=[]))
    db.commit()
    return ResearchRunResponse(task_id=task.task_id, status="queued", run_url=f"/api/research/{task.task_id}/run")


@router.get("")
def list_research_runs(
    limit: int = Query(default=20, ge=1, le=100),
    user: User = Depends(workflow_user),
    db: Session = Depends(get_db),
) -> list[dict[str, Any]]:
    rows = db.execute(
        select(ResearchTask, ResearchWorkflow)
        .join(ResearchWorkflow, ResearchWorkflow.task_id == ResearchTask.task_id)
        .where(ResearchTask.user_id == user.user_id)
        .order_by(ResearchTask.created_at.desc(), ResearchTask.task_id.desc())
        .limit(limit)
    ).all()
    for task, workflow in rows:
        expire_if_stale(db, task, workflow)
    return [
        {
            "task_id": task.task_id,
            "ticker": task.ticker,
            "market": task.market,
            "period": task.requested_period,
            "status": task.status,
            "created_at": task.created_at,
            "completed_at": task.completed_at,
            "duration_seconds": _elapsed(workflow.snapshot_json or {}),
        }
        for task, workflow in rows
    ]


@router.get("/{task_id}/status")
def research_status(task_id: int, user: User = Depends(workflow_user), db: Session = Depends(get_db)) -> dict[str, Any]:
    task = _owned_task(db, task_id, user)
    return _status_payload(task, db.get(ResearchWorkflow, task_id))  # type: ignore[arg-type]


@router.get("/{task_id}/events")
def research_events(
    task_id: int,
    request: Request,
    after: int = Query(default=-1, ge=-1, description="Return events with index greater than this"),
    user: User = Depends(workflow_user),
    db: Session = Depends(get_db),
):
    task = _owned_task(db, task_id, user)
    if "text/event-stream" not in request.headers.get("accept", ""):
        workflow = db.get(ResearchWorkflow, task_id)
        events = [e for e in (workflow.events_json or []) if e["index"] > after]  # type: ignore[union-attr]
        return {"events": events, "status": task.status, "finished": task.status in TERMINAL,
                "next_after": events[-1]["index"] if events else after}
    return StreamingResponse(_event_stream(task_id, after), media_type="text/event-stream", headers=SSE_HEADERS)


def _read_progress(task_id: int) -> tuple[list[dict[str, Any]], str]:
    session = _session_factory()()
    try:
        task = session.get(ResearchTask, task_id)
        workflow = session.get(ResearchWorkflow, task_id)
        if task is not None and workflow is not None:
            expire_if_stale(session, task, workflow)
        return (list(workflow.events_json or []) if workflow else []), (task.status if task else "failed")
    finally:
        session.close()


def _event_stream(task_id: int, after: int, worker: threading.Thread | None = None,
                  hard_deadline: float | None = None) -> Iterator[str]:
    """SSE from the database: events after `after`, a heartbeat comment every 15s, then `done` (or `timeout`;
    the client then resumes with ?after=<last id> or falls back to polling)."""
    settings = _settings()
    last = after
    stream_deadline = time.monotonic() + settings.sse_max_seconds
    if hard_deadline is not None:
        stream_deadline = max(stream_deadline, hard_deadline + 5)
    last_beat = time.monotonic()
    yield ": connected\n\n"
    while time.monotonic() < stream_deadline:
        events, task_status = _read_progress(task_id)
        for event in events:
            if event["index"] > last:
                last = event["index"]
                yield f"id: {last}\ndata: {json.dumps(event)}\n\n"
        if task_status in TERMINAL and (worker is None or not worker.is_alive()):
            yield f"event: done\ndata: {json.dumps({'status': task_status})}\n\n"
            return
        if worker is not None and hard_deadline is not None and time.monotonic() > hard_deadline:
            final = _finish_cut_off(task_id)
            yield f"event: done\ndata: {json.dumps({'status': final})}\n\n"
            return
        if time.monotonic() - last_beat >= HEARTBEAT_SECONDS:
            last_beat = time.monotonic()
            yield ": keep-alive\n\n"
        if worker is not None:
            worker.join(timeout=settings.sse_poll_seconds)
        else:
            time.sleep(settings.sse_poll_seconds)
    yield "event: timeout\ndata: {}\n\n"


def _finish_cut_off(task_id: int) -> str:
    """The graph overran even the hard deadline: finish the task now instead of leaving it running."""
    session = _session_factory()()
    try:
        task = session.get(ResearchTask, task_id)
        workflow = session.get(ResearchWorkflow, task_id)
        if task is None or workflow is None:
            return "failed"
        if task.status in TERMINAL:
            return task.status
        workflow.updated_at = utc_now() - timedelta(seconds=_settings().stale_after_seconds + 1)
        expire_if_stale(session, task, workflow)
        return task.status
    finally:
        session.close()


def _claim(db: Session, task_id: int) -> bool:
    """queued -> running, atomically, so two /run requests never execute the same task twice."""
    claimed = db.execute(update(ResearchTask).where(ResearchTask.task_id == task_id, ResearchTask.status == "queued")
                         .values(status="running")).rowcount
    db.commit()
    return bool(claimed)


@router.post("/{task_id}/run")
def run_research(
    task_id: int,
    after: int = Query(default=-1, ge=-1),
    user: User = Depends(workflow_user),
    db: Session = Depends(get_db),
) -> StreamingResponse:
    """Execute a queued run inside this request and stream its progress as SSE. If the run is already running or
    finished, this just follows it (same stream as GET /events)."""
    task = _owned_task(db, task_id, user)
    workflow = db.get(ResearchWorkflow, task_id)
    snapshot = dict(workflow.snapshot_json or {})  # type: ignore[union-attr]
    pending = snapshot.get("pending_run") or {}
    if not _claim(db, task_id):
        return StreamingResponse(_event_stream(task_id, after), media_type="text/event-stream", headers=SSE_HEADERS)

    rerun = pending.get("rerun") or None
    kwargs: dict[str, Any] = {
        "task_id": task.task_id, "user_id": user.user_id, "ticker": task.ticker, "market": task.market,
        "period": task.requested_period, "agents": pending.get("agents"), "question": snapshot.get("question"),
    }
    if rerun:
        kwargs.update(rerun=rerun, previous_results=_previous_results(db, task_id, rerun))
    workflow.snapshot_json = {**snapshot, "pending_run": None}  # type: ignore[union-attr]
    db.commit()

    settings = _settings()
    deadline = time.monotonic() + settings.run_deadline_seconds
    kwargs["deadline"] = deadline

    def execute() -> None:
        from .agents.supervisor.graph import run_research_task  # lazy: LangGraph loads only for runs

        run_research_task(**kwargs, **_run_kwargs())

    if workflow_hooks["run_inline"]:
        execute()
        return StreamingResponse(_event_stream(task_id, after), media_type="text/event-stream", headers=SSE_HEADERS)
    worker = threading.Thread(target=execute, name=f"research-{task_id}", daemon=True)
    worker.start()
    stream = _event_stream(task_id, after, worker=worker, hard_deadline=deadline + 15)
    return StreamingResponse(stream, media_type="text/event-stream", headers=SSE_HEADERS)


@router.post("/{task_id}/retry/{agent}", response_model=ResearchRunResponse, status_code=status.HTTP_202_ACCEPTED)
def retry_agent(
    task_id: int,
    agent: AnalysisAgent,
    user: User = Depends(workflow_user),
    db: Session = Depends(get_db),
) -> ResearchRunResponse:
    """Queue a re-run of one failed agent (plus risk, conflicts and report). POST run_url to execute it."""
    task = _owned_task(db, task_id, user)
    if task.status not in TERMINAL:
        raise HTTPException(status_code=409, detail="This research task is still running")
    workflow = db.get(ResearchWorkflow, task_id)
    agent_status = (workflow.snapshot_json or {}).get("statuses", {}).get(agent)  # type: ignore[union-attr]
    if agent_status not in ("failed", "partial"):
        raise HTTPException(status_code=409, detail=f"{LABELS[agent]} did not fail, so there is nothing to retry")

    task.status = "queued"
    task.completed_at = None
    workflow.snapshot_json = {**(workflow.snapshot_json or {}), "pending_run": {"agents": None, "rerun": [agent]}}  # type: ignore[union-attr]
    workflow.updated_at = utc_now()  # type: ignore[union-attr]
    db.commit()
    return ResearchRunResponse(task_id=task.task_id, status="queued", agent=agent,
                               run_url=f"/api/research/{task.task_id}/run")
