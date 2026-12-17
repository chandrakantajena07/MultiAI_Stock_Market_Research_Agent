"""Writes supervisor progress to the database as it happens, so the API and SSE stream can show it live."""

import copy
import logging
import threading
from collections.abc import Callable
from datetime import datetime, timezone
from typing import Any

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from ...models import AgentResult, ResearchTask, ResearchWorkflow
from .state import WORKFLOW_NODES

logger = logging.getLogger(__name__)
SessionFactory = Callable[[], Session]


def utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def empty_snapshot(max_attempts: int) -> dict[str, Any]:
    return {
        "plan": [],
        "plan_notes": [],
        "question": None,
        "cross_checks": [],
        "statuses": {node: "pending" for node in WORKFLOW_NODES},
        "attempts": {},
        "errors": {},
        "durations": {},
        "conflicts": [],
        "missing_inputs": [],
        "report": None,
        "final_status": None,
        "fatal_error": None,
        "max_attempts": max_attempts,
        "started_at": None,
        "finished_at": None,
    }


class Tracker:
    """In-memory copy of the run state that is persisted after every change. Thread-safe."""

    def __init__(self, task_id: int, ticker: str, session_factory: SessionFactory, max_attempts: int) -> None:
        self.task_id = task_id
        self.ticker = ticker
        self.session_factory = session_factory
        self._lock = threading.RLock()
        self.snapshot, self.events = self._load(max_attempts)

    # ---------- reads ----------

    def _load(self, max_attempts: int) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        session = self.session_factory()
        try:
            row = session.get(ResearchWorkflow, self.task_id)
            if row is None:
                return empty_snapshot(max_attempts), []
            snapshot = {**empty_snapshot(max_attempts), **copy.deepcopy(row.snapshot_json or {})}
            snapshot["max_attempts"] = max_attempts
            return snapshot, list(row.events_json or [])
        finally:
            session.close()

    # ---------- writes ----------

    def event(self, node: str, level: str, message: str, duration: float | None = None) -> dict[str, Any]:
        with self._lock:
            item = {
                "index": len(self.events),
                "timestamp": utc_now().isoformat() + "Z",
                "node": node,
                "level": level,
                "message": message,
                "duration": round(duration, 3) if duration is not None else None,
            }
            self.events.append(item)
            self._persist()
            return item

    def update(self, **fields: Any) -> None:
        with self._lock:
            self.snapshot.update(copy.deepcopy(fields))
            self._persist()

    def set_node(
        self,
        node: str,
        status: str | None = None,
        *,
        attempts: int | None = None,
        error: str | None | bool = False,
        duration: float | None = None,
    ) -> None:
        """error=False leaves the stored error alone; None clears it."""
        with self._lock:
            if status is not None:
                self.snapshot["statuses"][node] = status
            if attempts is not None:
                self.snapshot["attempts"][node] = attempts
            if error is not False:
                if error:
                    self.snapshot["errors"][node] = error
                else:
                    self.snapshot["errors"].pop(node, None)
            if duration is not None:
                self.snapshot["durations"][node] = round(duration, 3)
            self._persist()

    def _persist(self) -> None:
        session = self.session_factory()
        try:
            row = session.get(ResearchWorkflow, self.task_id)
            if row is None:
                row = ResearchWorkflow(task_id=self.task_id)
                session.add(row)
            row.snapshot_json = copy.deepcopy(self.snapshot)
            row.events_json = list(self.events)
            row.updated_at = utc_now()
            session.commit()
        except SQLAlchemyError:
            session.rollback()
            logger.exception("Could not persist workflow progress for task %s", self.task_id)
        finally:
            session.close()

    def save_agent_result(self, agent: str, status: str, output: BaseModel | None, error: str | None) -> None:
        """One agent_results row per agent per task, updated on retries."""
        with self._lock:
            session = self.session_factory()
            try:
                row = session.scalar(select(AgentResult).where(
                    AgentResult.task_id == self.task_id, AgentResult.agent_name == agent
                ))
                if row is None:
                    row = AgentResult(task_id=self.task_id, agent_name=agent, ticker=self.ticker, status=status)
                    session.add(row)
                row.status = status
                row.output_json = output.model_dump(mode="json") if output is not None else None
                row.error_message = error[:500] if error else None
                row.created_at = utc_now()
                session.commit()
            except SQLAlchemyError:
                session.rollback()
                logger.exception("Could not save %s result for task %s", agent, self.task_id)
            finally:
                session.close()

    def set_task(
        self,
        status: str,
        *,
        finished: bool = False,
        error: str | None = None,
        result: dict[str, Any] | None = None,
    ) -> None:
        with self._lock:
            session = self.session_factory()
            try:
                task = session.get(ResearchTask, self.task_id)
                if task is None:
                    return
                task.status = status
                task.error_message = error[:500] if error else None
                if result is not None:
                    task.result_json = result
                task.completed_at = utc_now() if finished else None
                session.commit()
            except SQLAlchemyError:
                session.rollback()
                logger.exception("Could not update research task %s", self.task_id)
            finally:
                session.close()
