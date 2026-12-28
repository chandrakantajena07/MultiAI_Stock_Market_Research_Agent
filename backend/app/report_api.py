"""Research report API (module 8): read, regenerate from saved agent results, export, and history. JWT-protected;
every task and report must belong to the signed-in user."""

import base64
import logging
from typing import Any, Literal
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from .agents.report import ReportInputs, ResearchReport, generate_report, required_ready, save_report
from .agents.supervisor.runners import OUTPUT_SCHEMAS
from .config import settings as app_settings
from .data_cache import TTL_SECONDS
from .data_cache import drop as cache_drop
from .data_cache import get as cache_get
from .data_cache import put as cache_put
from .db import get_db
from .models import AgentResult, ResearchReportRecord, ResearchTask, ResearchWorkflow, User
from .research_workflow_api import TERMINAL, _owned_task, workflow_hooks, workflow_user
from .usage import enforce_daily_limit

router = APIRouter(prefix="/api/research", tags=["research reports"])
logger = logging.getLogger(__name__)

MEDIA_TYPES = {"pdf": "application/pdf", "md": "text/markdown; charset=utf-8"}


def _export_prefix(task_id: int) -> str:
    return f"export:{task_id}:"


def invalidate_exports(task_id: int) -> None:
    """Exports live in the shared DB cache (any instance can serve them); dropped when the report changes."""
    cache_drop(_export_prefix(task_id))


def _stored(db: Session, task_id: int) -> ResearchReportRecord:
    row = db.scalar(select(ResearchReportRecord).where(ResearchReportRecord.task_id == task_id))
    if row is None:
        raise HTTPException(status_code=404, detail="Report not generated yet")
    return row


def _validated(row: ResearchReportRecord) -> ResearchReport:
    try:
        return ResearchReport.model_validate(row.report_content or {})
    except ValidationError as exc:
        first = exc.errors()[0]
        where = ".".join(str(part) for part in first["loc"])
        raise HTTPException(status_code=422, detail=f"The saved report is invalid at {where}: {first['msg']}. "
                                                    f"Regenerate it.") from exc


def _report(db: Session, task_id: int, user: User) -> ResearchReport:
    _owned_task(db, task_id, user)
    return _validated(_stored(db, task_id))


@router.get("/reports")
def report_history(
    ticker: str | None = Query(default=None, max_length=30),
    status: Literal["complete", "partial"] | None = None,
    limit: int = Query(default=50, ge=1, le=200),
    user: User = Depends(workflow_user),
    db: Session = Depends(get_db),
) -> list[dict[str, Any]]:
    query = (select(ResearchReportRecord, ResearchTask)
             .join(ResearchTask, ResearchTask.task_id == ResearchReportRecord.task_id)
             .where(ResearchReportRecord.user_id == user.user_id, ResearchTask.user_id == user.user_id))
    if ticker:
        query = query.where(ResearchReportRecord.ticker.ilike(f"%{ticker.strip()}%"))
    if status:
        query = query.where(ResearchReportRecord.status == status)
    rows = db.execute(query.order_by(ResearchReportRecord.created_at.desc(), ResearchReportRecord.report_id.desc())
                      .limit(limit)).all()
    return [
        {
            "task_id": record.task_id,
            "ticker": record.ticker,
            "market": task.market,
            "period": task.requested_period,
            "status": record.status,
            "summary": record.summary,
            "created_at": record.created_at,
            "company_name": (record.report_content or {}).get("company_name"),
        }
        for record, task in rows
    ]


@router.get("/{task_id}/report")
def get_report(task_id: int, user: User = Depends(workflow_user), db: Session = Depends(get_db)) -> dict[str, Any]:
    return _report(db, task_id, user).model_dump(mode="json")


@router.post("/{task_id}/report/regenerate")
def regenerate_report(task_id: int, user: User = Depends(workflow_user), db: Session = Depends(get_db)) -> dict[str, Any]:
    """Rebuild the report from the saved agent_results. No agent is run again."""
    task = _owned_task(db, task_id, user)
    if task.status not in TERMINAL:
        raise HTTPException(status_code=409, detail="This research task is still running")
    workflow = db.get(ResearchWorkflow, task_id)
    snapshot = dict(workflow.snapshot_json or {})  # type: ignore[union-attr]
    statuses = dict(snapshot.get("statuses") or {})
    errors = dict(snapshot.get("errors") or {})
    results: dict[str, Any] = {}
    for row in db.scalars(select(AgentResult).where(AgentResult.task_id == task_id)):
        if row.agent_name not in OUTPUT_SCHEMAS:
            continue
        statuses.setdefault(row.agent_name, row.status)
        if row.error_message:
            errors.setdefault(row.agent_name, row.error_message)
        if row.output_json and row.status in ("success", "partial"):
            try:
                results[row.agent_name] = OUTPUT_SCHEMAS[row.agent_name].model_validate(row.output_json)
            except ValidationError:
                errors[row.agent_name] = f"Saved {row.agent_name} output could not be read"
                statuses[row.agent_name] = "failed"
    for agent in OUTPUT_SCHEMAS:
        if agent not in results and statuses.get(agent) in ("success", "partial"):
            statuses[agent] = "failed"
            errors.setdefault(agent, "No saved output for this agent")
    missing = required_ready(statuses)
    if missing:
        raise HTTPException(status_code=409, detail="Cannot build a report without: " + ", ".join(missing))
    inputs = ReportInputs(
        task_id=task_id, ticker=task.ticker, market=task.market, period=task.requested_period,
        question=snapshot.get("question"), results=results, statuses=statuses, errors=errors,
        conflicts=list(snapshot.get("conflicts") or []),
        market_data=getattr(results.get("fundamental"), "market_data", None),
        plan_notes=list(snapshot.get("plan_notes") or []),
    )
    enforce_daily_limit(db, user.user_id, "regenerate", app_settings.regenerate_daily_limit, "report regenerations")
    db.commit()
    report = generate_report(inputs, workflow_hooks.get("report_llm"))
    save_report(db, task.user_id, report)
    invalidate_exports(task_id)
    legacy = dict(snapshot.get("report") or {})
    if legacy:
        legacy["full_report"] = {"status": report.status, "url": f"/api/research/{task_id}/report",
                                 "partial_reasons": report.metadata.get("partial_reasons") or []}
        snapshot["report"] = legacy
        workflow.snapshot_json = snapshot  # type: ignore[union-attr]
        db.commit()
    return report.model_dump(mode="json")


@router.get("/{task_id}/report/export")
def export_report(
    task_id: int,
    format: Literal["md", "pdf"] = Query(default="md"),
    user: User = Depends(workflow_user),
    db: Session = Depends(get_db),
) -> Response:
    """Download as {TICKER}_research_report_{YYYY-MM-DD}.md|pdf. Cached per report version until regenerated."""
    _owned_task(db, task_id, user)
    row = _stored(db, task_id)
    report = _validated(row)
    version = f"{report.generated_at.isoformat()}|{row.updated_at.isoformat() if row.updated_at else ''}"
    key = f"{_export_prefix(task_id)}{format}:{version}"
    cached = cache_get(key)
    if cached is not None:
        body, filename = base64.b64decode(cached["body"]), cached["filename"]
        cache_state = "hit"
    else:
        from .agents.report.export import report_filename, to_markdown, to_pdf  # lazy: reportlab only for exports

        try:
            body = to_pdf(report) if format == "pdf" else to_markdown(report).encode("utf-8")
        except Exception as exc:  # noqa: BLE001 - reported as a clear 500, never a stack trace
            logger.exception("Report export failed for task %s (%s)", task_id, format)
            raise HTTPException(status_code=500, detail=f"Could not build the {format.upper()} file: "
                                                        f"{type(exc).__name__}") from exc
        filename = report_filename(report, format)
        cache_drop(f"{_export_prefix(task_id)}{format}:")  # files built from an older version of this report
        cache_put(key, "export", {"body": base64.b64encode(body).decode("ascii"), "filename": filename},
                  TTL_SECONDS["export"])
        cache_state = "miss"
    disposition = f"attachment; filename=\"{filename}\"; filename*=UTF-8''{quote(filename)}"
    return Response(body, media_type=MEDIA_TYPES[format],
                    headers={"Content-Disposition": disposition, "X-Report-Cache": cache_state,
                             "Cache-Control": "private, no-store", "Access-Control-Expose-Headers": "Content-Disposition"})
