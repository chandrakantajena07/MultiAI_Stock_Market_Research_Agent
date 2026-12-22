"""Research report API (module 8): read, regenerate from saved agent results, export, and history. JWT-protected;
every task and report must belong to the signed-in user."""

from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from .agents.report import ReportInputs, ResearchReport, generate_report, required_ready, save_report
from .agents.report.export import to_markdown, to_pdf
from .agents.supervisor.runners import OUTPUT_SCHEMAS
from .db import get_db
from .models import AgentResult, ResearchReportRecord, ResearchTask, ResearchWorkflow, User
from .research_workflow_api import TERMINAL, _owned_task, workflow_hooks, workflow_user

router = APIRouter(prefix="/api/research", tags=["research reports"])


def _stored(db: Session, task_id: int) -> ResearchReportRecord:
    row = db.scalar(select(ResearchReportRecord).where(ResearchReportRecord.task_id == task_id))
    if row is None:
        raise HTTPException(status_code=404, detail="Report not generated yet")
    return row


def _report(db: Session, task_id: int, user: User) -> ResearchReport:
    _owned_task(db, task_id, user)
    return ResearchReport.model_validate(_stored(db, task_id).report_content)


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
    report = generate_report(inputs, workflow_hooks.get("report_llm"))
    save_report(db, task.user_id, report)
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
    report = _report(db, task_id, user)
    stem = f"{report.ticker}-report-{report.as_of or task_id}".replace("/", "-")
    if format == "pdf":
        return Response(to_pdf(report), media_type="application/pdf",
                        headers={"Content-Disposition": f'attachment; filename="{stem}.pdf"'})
    return Response(to_markdown(report), media_type="text/markdown; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{stem}.md"'})
