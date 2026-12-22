"""Supervisor workflow API: start a research run, follow it live (SSE or polling), retry an agent, list runs."""

import json
import time
from collections.abc import Callable, Iterator
from typing import Any, Literal

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field, ValidationError, model_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from .agents.supervisor import run_research_task, supervisor_settings
from .agents.supervisor.graph import LABELS
from .agents.supervisor.runners import OUTPUT_SCHEMAS
from .agents.supervisor.state import ANALYSIS_AGENTS, WORKFLOW_NODES
from .agents.supervisor.tracker import empty_snapshot
from .db import get_db
from .market_data import normalize_ticker
from .models import AgentResult, ResearchTask, ResearchWorkflow, User
from .schemas import AnalysisPeriod, MarketCode
from .security import get_user_id

router = APIRouter(prefix="/api/research", tags=["research workflow"])

TERMINAL = {"completed", "partial", "failed"}
AGENT_NODES = (*ANALYSIS_AGENTS, "risk")
AnalysisAgent = Literal["fundamental", "technical", "news"]

# Overridable for tests: where the background run gets its DB sessions, agents, limits and sleep function.
workflow_hooks: dict[str, Any] = {"session_factory": None, "runners": None, "settings": None, "sleep": None,
                                  "report_llm": None}  # report_llm: injected LLM client for the report agent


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


# ---------- helpers ----------

def _owned_task(db: Session, task_id: int, user: User) -> ResearchTask:
    task = db.scalar(select(ResearchTask).where(ResearchTask.task_id == task_id, ResearchTask.user_id == user.user_id))
    if task is None or db.get(ResearchWorkflow, task_id) is None:
        raise HTTPException(status_code=404, detail="Research task not found")
    return task


def _run_kwargs() -> dict[str, Any]:
    kwargs: dict[str, Any] = {"session_factory": _session_factory()}
    for key in ("runners", "settings", "sleep", "report_llm"):
        if workflow_hooks[key] is not None:
            kwargs[key] = workflow_hooks[key]
    return kwargs


def _run_in_background(**kwargs: Any) -> None:
    run_research_task(**kwargs, **_run_kwargs())


def _elapsed(snapshot: dict[str, Any]) -> float | None:
    started = snapshot.get("started_at")
    if not started:
        return None
    return round((snapshot.get("finished_at") or time.time()) - started, 1)


def _status_payload(task: ResearchTask, workflow: ResearchWorkflow) -> dict[str, Any]:
    settings = workflow_hooks["settings"] or supervisor_settings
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
        "created_at": task.created_at,
        "completed_at": task.completed_at,
    }


# ---------- routes ----------

@router.post("", response_model=ResearchRunResponse, status_code=status.HTTP_202_ACCEPTED)
def start_research(
    payload: ResearchRunRequest,
    background: BackgroundTasks,
    user: User = Depends(workflow_user),
    db: Session = Depends(get_db),
) -> ResearchRunResponse:
    try:
        ticker = normalize_ticker(payload.ticker, payload.market)
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    task = ResearchTask(user_id=user.user_id, ticker=ticker, market=payload.market,
                        requested_period=payload.period, status="queued")
    db.add(task)
    db.flush()
    settings = workflow_hooks["settings"] or supervisor_settings
    snapshot = {**empty_snapshot(settings.max_attempts), "question": payload.question}
    db.add(ResearchWorkflow(task_id=task.task_id, snapshot_json=snapshot, events_json=[]))
    db.commit()
    background.add_task(_run_in_background, task_id=task.task_id, user_id=user.user_id, ticker=ticker,
                        market=payload.market, period=payload.period, agents=payload.agents,
                        question=payload.question)
    return ResearchRunResponse(task_id=task.task_id, status="queued")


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
    return StreamingResponse(_event_stream(task_id, after), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


def _event_stream(task_id: int, after: int) -> Iterator[str]:
    settings = workflow_hooks["settings"] or supervisor_settings
    factory = _session_factory()
    last = after
    deadline = time.monotonic() + settings.sse_max_seconds
    last_beat = time.monotonic()
    while time.monotonic() < deadline:
        session = factory()
        try:
            task = session.get(ResearchTask, task_id)
            workflow = session.get(ResearchWorkflow, task_id)
            events = list(workflow.events_json or []) if workflow else []
            task_status = task.status if task else "failed"
        finally:
            session.close()
        for event in events:
            if event["index"] > last:
                last = event["index"]
                yield f"id: {last}\ndata: {json.dumps(event)}\n\n"
        if task_status in TERMINAL:
            yield f"event: done\ndata: {json.dumps({'status': task_status})}\n\n"
            return
        if time.monotonic() - last_beat > 15:
            last_beat = time.monotonic()
            yield ": keep-alive\n\n"
        time.sleep(settings.sse_poll_seconds)
    yield "event: timeout\ndata: {}\n\n"


@router.post("/{task_id}/retry/{agent}", response_model=ResearchRunResponse, status_code=status.HTTP_202_ACCEPTED)
def retry_agent(
    task_id: int,
    agent: AnalysisAgent,
    background: BackgroundTasks,
    user: User = Depends(workflow_user),
    db: Session = Depends(get_db),
) -> ResearchRunResponse:
    task = _owned_task(db, task_id, user)
    if task.status not in TERMINAL:
        raise HTTPException(status_code=409, detail="This research task is still running")
    workflow = db.get(ResearchWorkflow, task_id)
    agent_status = (workflow.snapshot_json or {}).get("statuses", {}).get(agent)  # type: ignore[union-attr]
    if agent_status not in ("failed", "partial"):
        raise HTTPException(status_code=409, detail=f"{LABELS[agent]} did not fail, so there is nothing to retry")

    previous: dict[str, Any] = {}
    for row in db.scalars(select(AgentResult).where(AgentResult.task_id == task_id)):
        if row.agent_name in ANALYSIS_AGENTS and row.agent_name != agent and row.output_json \
                and row.status in ("success", "partial"):
            try:
                previous[row.agent_name] = OUTPUT_SCHEMAS[row.agent_name].model_validate(row.output_json)
            except ValidationError:
                continue  # an unreadable stored output is treated as missing, never repaired
    task.status = "queued"
    task.completed_at = None
    db.commit()
    background.add_task(_run_in_background, task_id=task.task_id, user_id=user.user_id, ticker=task.ticker,
                        market=task.market, period=task.requested_period, rerun=[agent], previous_results=previous,
                        question=(workflow.snapshot_json or {}).get("question"))  # type: ignore[union-attr]
    return ResearchRunResponse(task_id=task.task_id, status="queued", agent=agent)
