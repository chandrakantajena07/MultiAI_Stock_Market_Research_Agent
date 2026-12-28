"""Supervisor: a LangGraph StateGraph that plans, collects data once, fans out to the analysis agents, validates
and retries them, then runs risk, conflict detection and the report gate.

plan -> collect -> [fundamental | technical | news] -> validate -(retry?)-> retry -> validate ... -> risk
     -> conflicts -> report

Graph node ids differ from the display names where a display name is also a state key (plan, conflicts, report).
"""

import logging
import math
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from typing import Any

from langgraph.graph import END, START, StateGraph
from pydantic import BaseModel

from ...market_data import normalize_ticker
from ..report import generate_report as generate_full_report
from ..report import inputs_from_state, save_report
from ..report.agent import ReportLLMClient
from ..risk.config import risk_settings
from ..risk.schemas import RiskInput
from ..risk.scoring import agent_stances, stance_conflicts
from .config import SupervisorSettings, supervisor_settings
from .crosscheck import cross_checks, mismatch_conflicts
from .report import build_report
from .resolution import resolve_conflict
from .runners import AgentContext, AgentRunners, default_runners, is_retryable_error, validate_output
from .state import ANALYSIS_AGENTS, REQUIRED_AGENTS, RESET, TASK_RESULT_KIND, ResearchState
from .tracker import SessionFactory, Tracker

logger = logging.getLogger(__name__)

ALLOWED_MARKETS = {"US", "NSE", "BSE"}
ALLOWED_PERIODS = {"1mo", "3mo", "6mo", "1y", "2y", "5y", "10y", "ytd", "max"}
LABELS = {
    "plan": "Supervisor", "collect": "Market data", "fundamental": "Fundamental", "technical": "Technical",
    "news": "News", "risk": "Risk", "conflicts": "Conflicts", "report": "Report",
}
DOWNSTREAM = ("risk", "conflicts", "report")
DEADLINE_ERROR = "Stopped: the run's time limit was reached"


SMA_LONG_WINDOW = 200  # the technical agent's longest moving average


def run_with_timeout(fn: Callable[[], Any], timeout: float) -> tuple[Any, str | None, float, bool]:
    """Run fn in a worker thread. Returns (output, error, seconds, retryable). Never raises."""
    started = time.perf_counter()
    pool = ThreadPoolExecutor(max_workers=1)
    future = pool.submit(fn)
    try:
        return future.result(timeout=timeout), None, time.perf_counter() - started, True
    except FutureTimeout:
        return None, f"Timed out after {timeout:g}s", time.perf_counter() - started, True
    except Exception as exc:  # noqa: BLE001 - one agent crashing must not crash the graph
        return None, f"{type(exc).__name__}: {exc}", time.perf_counter() - started, is_retryable_error(exc)
    finally:
        pool.shutdown(wait=False, cancel_futures=True)


def generate_report(state: ResearchState, snapshot: dict[str, Any]) -> dict[str, Any]:
    """Build the consolidated, rule-based report from the agents' outputs and the workflow snapshot."""
    return build_report(
        ticker=state["ticker"],
        market=state["market"],
        period=state["period"],
        question=state.get("question"),
        results={k: v for k, v in (state.get("results") or {}).items() if v is not None},
        statuses={**snapshot["statuses"], **(state.get("statuses") or {})},
        errors={**snapshot["errors"], **(state.get("errors") or {})},
        conflicts=list(snapshot.get("conflicts") or []),
        market_data=state.get("market_data"),
    )




def task_result_pointer(task_id: int, report: dict[str, Any], statuses: dict[str, str]) -> dict[str, Any]:
    """Small research_tasks.result_json: where the report lives and how each agent ended.

    The fundamental payload stays in agent_results; GET /api/research/history/{id} resolves it from there.
    """
    return {
        "kind": TASK_RESULT_KIND,
        "report": {
            "stored_in": "research_workflows.snapshot_json.report",
            "status_url": f"/api/research/{task_id}/status",
            "status": report.get("status"),
            "generated": bool(report.get("generated")),
        },
        "agent_statuses": {name: statuses.get(name) for name in (*ANALYSIS_AGENTS, "risk")},
    }


def _stance_items(risk: Any, stances: Any) -> list[dict[str, Any]]:
    """Bullish-vs-bearish items. Reuses the list run_risk_agent already stored when risk ran."""
    if risk is not None:
        source_items = [item for item in risk.conflicts if " vs " in item.source]
    else:
        source_items = stance_conflicts(stances)
    return [
        {
            "type": "stance",
            "agents": [part.strip() for part in item.source.split(" vs ")],
            "severity": item.severity,
            "title": item.description,
            "explanation": item.evidence,
        }
        for item in source_items
    ]


def _context(state: ResearchState) -> AgentContext:
    return AgentContext(
        ticker=state["ticker"],
        market=state["market"],
        period=state["period"],
        market_data=state.get("market_data"),
        benchmark_ticker=state.get("benchmark_ticker"),
        benchmark_data=state.get("benchmark_data"),
        results={k: v for k, v in (state.get("results") or {}).items() if v is not None},
    )


def build_graph(
    tracker: Tracker,
    runners: AgentRunners,
    settings: SupervisorSettings = supervisor_settings,
    sleep: Callable[[float], None] = time.sleep,
    report_llm: ReportLLMClient | None = None,
    deadline: float | None = None,
):
    """deadline: time.monotonic() value by which the whole run must end (None = no limit)."""
    max_attempts = settings.max_attempts
    deadline_hit: list[str] = []

    def remaining() -> float:
        return math.inf if deadline is None else deadline - time.monotonic()

    def time_left() -> float:
        """Seconds agents may still use: the time to the deadline minus the time kept for risk and the report."""
        return remaining() - settings.report_reserve_seconds

    def agent_budget() -> float:
        """Seconds one agent call may take: its own timeout, but never past time_left()."""
        return min(settings.agent_timeout_seconds, time_left())

    def note_deadline() -> None:
        if not deadline_hit:
            limit = f"{settings.run_deadline_seconds:g}s"
            deadline_hit.append(f"Run stopped at the {limit} time limit; results finished before it are saved")
            emit("plan", "warning", deadline_hit[0])

    def emit(node: str, level: str, message: str, duration: float | None = None) -> dict[str, Any]:
        return tracker.event(node, level, message, duration)

    def fail_task(state: ResearchState, node: str, message: str, started: float) -> dict[str, Any]:
        duration = time.perf_counter() - started
        tracker.set_node(node, "failed", error=message, duration=duration)
        skipped = {n: "skipped" for n in ("fundamental", "technical", "news", *DOWNSTREAM)}
        for name, status in skipped.items():
            tracker.set_node(name, status)
        tracker.update(final_status="failed", fatal_error=message, finished_at=time.time())
        tracker.set_task("failed", finished=True, error=message)
        event = emit(node, "error", message, duration)
        return {
            "statuses": {node: "failed", **skipped},
            "errors": {node: message},
            "fatal_error": message,
            "final_status": "failed",
            "events": [event],
        }

    # ---------- plan ----------

    def plan_node(state: ResearchState) -> dict[str, Any]:
        started = time.perf_counter()
        tracker.set_node("plan", "running")
        opening = f"Planning research for {state['ticker']} ({state['market']}, {state['period']})"
        if state.get("question"):
            opening += f'. Question: "{state["question"]}"'
        events = [emit("plan", "info", opening)]
        if state["market"] not in ALLOWED_MARKETS:
            return fail_task(state, "plan", f"Unsupported market '{state['market']}'. Use US, NSE or BSE.", started)
        if state["period"] not in ALLOWED_PERIODS:
            return fail_task(state, "plan", f"Unsupported period '{state['period']}'.", started)
        try:
            ticker = normalize_ticker(state["ticker"], state["market"])
        except ValueError as exc:
            return fail_task(state, "plan", f"Invalid ticker: {exc}", started)

        rerun = state.get("rerun")
        statuses: dict[str, str] = {}
        if rerun:
            plan = list(tracker.snapshot.get("plan") or [])
            to_run = list(rerun)
            message = f"Re-running {', '.join(to_run)}, then risk, conflicts and report"
        else:
            requested = state.get("requested_agents") or list(ANALYSIS_AGENTS)
            to_run = [a for a in ANALYSIS_AGENTS if a in requested]
            plan = ["collect", *to_run, *DOWNSTREAM]
            for agent in ANALYSIS_AGENTS:
                if agent not in to_run:
                    statuses[agent] = "skipped"
                    tracker.set_node(agent, "skipped")
            message = f"Plan: collect data, run {', '.join(to_run)} in parallel, then risk, conflicts and report"
        duration = time.perf_counter() - started
        tracker.set_node("plan", "success", duration=duration)
        tracker.update(plan=plan)
        events.append(emit("plan", "success", message, duration))
        return {
            "ticker": ticker,
            "plan": plan,
            "to_run": to_run,
            "statuses": {"plan": "success", **statuses},
            "durations": {"plan": round(duration, 3)},
            "events": events,
        }

    # ---------- collect ----------

    def collect_node(state: ResearchState) -> dict[str, Any]:
        started = time.perf_counter()
        tracker.set_node("collect", "running")
        events = [emit("collect", "info", "Fetching market data once for all agents")]
        data, error, _, _ = run_with_timeout(
            lambda: runners.collect(state["ticker"], state["period"], state["market"]), max(1.0, agent_budget())
        )
        prices = getattr(data, "prices", None) if data is not None else None
        if error or not prices or len(prices) < 2:
            reason = error or "no price history was returned"
            return fail_task(state, "collect", f"Market data unavailable for {state['ticker']}: {reason}", started)

        benchmark_ticker = risk_settings.benchmark_ticker(state["market"])
        benchmark, bench_error, _, _ = run_with_timeout(
            lambda: runners.benchmark(benchmark_ticker, state["period"], state["market"]), max(1.0, agent_budget())
        )
        duration = time.perf_counter() - started
        tracker.set_node("collect", "success", duration=duration)
        events.append(emit("collect", "success", f"Collected {len(prices)} daily prices", duration))

        # Plan the rest of the pass from what was collected. Notes explain each decision.
        notes = plan_notes(state, len(prices), benchmark_ticker, benchmark, bench_error)
        tracker.update(plan_notes=notes)
        for note in notes:
            events.append(emit("plan", "warning", f"Plan note: {note}"))
        return {
            "market_data": data,
            "benchmark_ticker": benchmark_ticker,
            "benchmark_data": benchmark,
            "plan_notes": notes,
            "statuses": {"collect": "success"},
            "durations": {"collect": round(duration, 3)},
            "events": events,
        }

    def plan_notes(state: ResearchState, price_count: int, benchmark_ticker: str, benchmark: Any,
                   bench_error: str | None) -> list[str]:
        notes: list[str] = []
        to_run = state.get("to_run") or []
        if "technical" in to_run and price_count < SMA_LONG_WINDOW:
            notes.append(f"Only {price_count} daily prices were collected, fewer than the {SMA_LONG_WINDOW} sessions "
                         f"the long moving average (SMA {SMA_LONG_WINDOW}) needs, so it will be empty. "
                         f"Technical analysis still runs.")
        if "risk" in (state.get("plan") or []) and (bench_error or not getattr(benchmark, "prices", None)):
            reason = bench_error or "no prices were returned"
            notes.append(f"Benchmark {benchmark_ticker} download failed ({reason}), so returns relative to the "
                         f"benchmark (beta, correlation, tracking error) are unavailable to risk.")
        return notes

    def after_collect(state: ResearchState) -> list[str] | str:
        return END if state.get("fatal_error") else list(ANALYSIS_AGENTS)

    def after_plan(state: ResearchState) -> str:
        return END if state.get("fatal_error") else "collect"

    # ---------- analysis agents ----------

    def attempt(state: ResearchState, agent: str, attempt_number: int) -> dict[str, Any]:
        tracker.set_node(agent, "running", attempts=attempt_number)
        budget = agent_budget()
        if time_left() < 1:
            note_deadline()
            return {"output": None, "error": DEADLINE_ERROR, "duration": 0.0, "retryable": False}
        emit(agent, "info", f"{LABELS[agent]} agent started (attempt {attempt_number}/{max_attempts})")
        output, error, duration, retryable = run_with_timeout(lambda: runners.agent(agent)(_context(state)), budget)
        return {"output": output, "error": error, "duration": duration, "retryable": retryable}

    def make_agent_node(agent: str) -> Callable[[ResearchState], dict[str, Any]]:
        def node(state: ResearchState) -> dict[str, Any]:
            if agent not in (state.get("to_run") or []):
                return {}
            number = (state.get("attempts") or {}).get(agent, 0) + 1
            return {"outcomes": {agent: attempt(state, agent, number)}, "attempts": {agent: number}}
        node.__name__ = f"{agent}_node"
        return node

    # ---------- validate / retry ----------

    def validate_node(state: ResearchState) -> dict[str, Any]:
        outcomes = {k: v for k, v in (state.get("outcomes") or {}).items() if k != RESET}
        update: dict[str, Any] = {"results": {}, "statuses": {}, "errors": {}, "durations": {}, "events": []}
        queue: list[str] = []
        for agent, outcome in outcomes.items():
            attempts = (state.get("attempts") or {}).get(agent, 1)
            total = (state.get("durations") or {}).get(agent, 0.0) + outcome["duration"]
            update["durations"][agent] = round(total, 3)
            if outcome["error"]:
                status, output, error, retryable = "invalid", None, outcome["error"], outcome["retryable"]
            else:
                checked = validate_output(agent, outcome["output"])
                status, output, error, retryable = checked.status, checked.output, checked.error, checked.retryable
            if status in ("success", "partial"):
                update["results"][agent] = output
                update["statuses"][agent] = status
                tracker.set_node(agent, status, attempts=attempts, error=None, duration=total)
                tracker.save_agent_result(agent, status, output, None)
                if agent == "news" and getattr(output, "sentiment", None) == "insufficient_data":
                    note = " (sentiment is insufficient_data: marked partial, not retried)"
                else:
                    note = " (partial data)" if status == "partial" else ""
                update["events"].append(emit(agent, "success" if status == "success" else "warning",
                                             f"{LABELS[agent]} output validated{note}", outcome["duration"]))
            elif error == DEADLINE_ERROR or (retryable and attempts < max_attempts
                                             and time_left() < settings.backoff_seconds(attempts) + 1):
                note_deadline()
                message = f"{LABELS[agent]} not finished: {deadline_hit[0]}" + (
                    f" (last error: {error})" if error != DEADLINE_ERROR else "")
                update["results"][agent] = None
                update["statuses"][agent] = "failed"
                update["errors"][agent] = message
                tracker.set_node(agent, "failed", attempts=attempts, error=message, duration=total)
                tracker.save_agent_result(agent, "failed", None, message)
                update["events"].append(emit(agent, "error", message, outcome["duration"]))
            elif not retryable:
                message = f"{LABELS[agent]} unavailable: required data is missing, so the call was not retried ({error})"
                update["results"][agent] = None
                update["statuses"][agent] = "failed"
                update["errors"][agent] = message
                tracker.set_node(agent, "failed", attempts=attempts, error=message, duration=total)
                tracker.save_agent_result(agent, "failed", None, message)
                update["events"].append(emit(agent, "error", message, outcome["duration"]))
            elif attempts < max_attempts:
                queue.append(agent)
                wait = settings.backoff_seconds(attempts)
                tracker.set_node(agent, "running", attempts=attempts, error=error, duration=total)
                update["events"].append(emit(agent, "warning",
                                             f"{LABELS[agent]} attempt {attempts} failed: {error}. Retrying in {wait:g}s",
                                             outcome["duration"]))
            else:
                retries = attempts - 1
                message = f"{LABELS[agent]} unavailable after {retries} retr{'y' if retries == 1 else 'ies'}: {error}"
                update["results"][agent] = None  # never filled in with invented data
                update["statuses"][agent] = "failed"
                update["errors"][agent] = message
                tracker.set_node(agent, "failed", attempts=attempts, error=message, duration=total)
                tracker.save_agent_result(agent, "failed", None, message)
                update["events"].append(emit(agent, "error", message, outcome["duration"]))
        update["retry_queue"] = queue
        update["outcomes"] = {RESET: True}
        return update

    def after_validate(state: ResearchState) -> str:
        return "retry" if state.get("retry_queue") else "risk"

    def retry_node(state: ResearchState) -> dict[str, Any]:
        queue = list(state.get("retry_queue") or [])

        def one(agent: str) -> tuple[str, int, dict[str, Any]]:
            previous = (state.get("attempts") or {}).get(agent, 1)
            sleep(settings.backoff_seconds(previous))
            return agent, previous + 1, attempt(state, agent, previous + 1)

        with ThreadPoolExecutor(max_workers=max(1, len(queue))) as pool:
            done = list(pool.map(one, queue))
        return {
            "outcomes": {agent: outcome for agent, _, outcome in done},
            "attempts": {agent: number for agent, number, _ in done},
            "retry_queue": [],
        }

    # ---------- risk ----------

    def risk_node(state: ResearchState) -> dict[str, Any]:
        if "risk" not in (state.get("plan") or []):
            return {}
        results = state.get("results") or {}
        statuses = state.get("statuses") or {}
        missing = [a for a in ANALYSIS_AGENTS if results.get(a) is None]
        events = []
        if missing:
            detail = ", ".join(f"{a} ({statuses.get(a, 'missing')})" for a in missing)
            events.append(emit("risk", "warning", f"Risk is running without: {detail}"))
        tracker.update(missing_inputs=missing)
        total = 0.0
        error: str | None = None
        number = 0
        for number in range(1, max_attempts + 1):
            if number > 1:
                sleep(settings.backoff_seconds(number - 1))
            outcome = attempt(state, "risk", number)
            total += outcome["duration"]
            checked = validate_output("risk", outcome["output"]) if not outcome["error"] else None
            if checked and checked.status in ("success", "partial"):
                tracker.set_node("risk", checked.status, attempts=number, error=None, duration=total)
                tracker.save_agent_result("risk", checked.status, checked.output, None)
                events.append(emit("risk", "success", f"Risk assessed: {checked.output.risk_level} "  # type: ignore[union-attr]
                                                      f"({checked.output.risk_score})", outcome["duration"]))  # type: ignore[union-attr]
                return {"results": {"risk": checked.output}, "statuses": {"risk": checked.status},
                        "attempts": {"risk": number}, "durations": {"risk": round(total, 3)},
                        "missing_inputs": missing, "events": events}
            error = outcome["error"] or (checked.error if checked else "invalid output")
            retryable = outcome["retryable"] if outcome["error"] else bool(checked and checked.retryable)
            if not retryable:
                break
            if number < max_attempts:
                events.append(emit("risk", "warning", f"Risk attempt {number} failed: {error}"))
        retries = number - 1
        if number < max_attempts or not retryable:
            message = f"Risk unavailable: required data is missing, so the call was not retried ({error})"
        else:
            message = f"Risk unavailable after {retries} retr{'y' if retries == 1 else 'ies'}: {error}"
        tracker.set_node("risk", "failed", attempts=number, error=message, duration=total)
        tracker.save_agent_result("risk", "failed", None, message)
        events.append(emit("risk", "error", message))
        return {"results": {"risk": None}, "statuses": {"risk": "failed"}, "errors": {"risk": message},
                "attempts": {"risk": number}, "durations": {"risk": round(total, 3)},
                "missing_inputs": missing, "events": events}

    # ---------- conflicts ----------

    def conflicts_node(state: ResearchState) -> dict[str, Any]:
        started = time.perf_counter()
        tracker.set_node("conflicts", "running")
        results = {k: v for k, v in (state.get("results") or {}).items() if v is not None}
        try:
            risk = results.get("risk")
            stances = getattr(risk, "agent_stances", None)
            if stances is None:
                stances = agent_stances(RiskInput(
                    ticker=state["ticker"], fundamental=results.get("fundamental"),
                    technical=results.get("technical"), news=results.get("news"),
                ), [])
            statuses = {**tracker.snapshot["statuses"], **(state.get("statuses") or {})}
            items = _stance_items(risk, stances)
            for item in items:
                item["resolution"] = resolve_conflict(item, results, statuses, stances)
            events = []
            checks: list[dict[str, Any]] = []
            if risk is not None:  # cross-check only after risk succeeded
                checks = cross_checks(state.get("market_data"), results.get("technical"), risk)
                items += mismatch_conflicts(checks)
                for check in checks:
                    level = {"mismatch": "warning", "matched": "success"}.get(check["status"], "info")
                    events.append(emit("conflicts", level, f"Cross-check {check['check']}: {check['note']}"))
            else:
                events.append(emit("conflicts", "info", "Cross-checks skipped: risk output is unavailable"))
        except Exception as exc:  # noqa: BLE001
            duration = time.perf_counter() - started
            message = f"Conflict check failed: {type(exc).__name__}: {exc}"
            tracker.set_node("conflicts", "failed", error=message, duration=duration)
            return {"conflicts": [], "statuses": {"conflicts": "failed"}, "events": [emit("conflicts", "error", message)]}
        duration = time.perf_counter() - started
        tracker.set_node("conflicts", "success", duration=duration)
        tracker.update(conflicts=items, cross_checks=checks)
        message = f"{len(items)} cross-agent conflict(s) found" if items else "No cross-agent conflicts"
        level = "warning" if items else "success"
        events.append(emit("conflicts", level, message, duration))
        return {"conflicts": items, "cross_checks": checks, "statuses": {"conflicts": "success"},
                "durations": {"conflicts": round(duration, 3)}, "events": events}

    # ---------- report gate ----------

    def full_report(state: ResearchState) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        """Module 8: tagged, cited report saved to research_reports. A failure here never fails the task."""
        events = [emit("report", "info", "Generating the tagged, cited research report"
                       + (" with AI interpretation" if report_llm is not None else " (rule-based, no LLM)"))]
        session = tracker.session_factory()
        try:
            built = generate_full_report(inputs_from_state(state, tracker.snapshot), report_llm,
                                         timeout=max(5.0, min(45.0, remaining() - 5)))
            save_report(session, state["user_id"], built)
        except Exception as exc:  # noqa: BLE001
            session.rollback()
            logger.exception("Report generation failed for task %s", state["task_id"])
            message = f"Research report could not be generated: {type(exc).__name__}: {exc}"
            events.append(emit("report", "error", message))
            return {"status": "failed", "error": message}, events
        finally:
            session.close()
        quality = built.metadata.get("quality") or {}
        removed = quality.get("ai_sentences_removed") or 0
        level = "success" if built.status == "complete" else "warning"
        detail = f"{len(built.sources)} sources, citation coverage {quality.get('citation_coverage')}"
        if removed:
            detail += f", {removed} ungrounded AI sentence(s) removed"
        events.append(emit("report", level, f"Research report saved ({built.status}): {detail}"))
        for reason in built.metadata.get("partial_reasons") or []:
            events.append(emit("report", "warning", f"Report partial: {reason}"))
        return {
            "status": built.status,
            "url": f"/api/research/{state['task_id']}/report",
            "partial_reasons": built.metadata.get("partial_reasons") or [],
        }, events  # quality metrics stay on the stored report: this snapshot copy carries agent figures only

    def report_node(state: ResearchState) -> dict[str, Any]:
        started = time.perf_counter()
        tracker.set_node("report", "running")
        full_events: list[dict[str, Any]] = []
        statuses = {**tracker.snapshot["statuses"], **(state.get("statuses") or {})}
        errors = {**tracker.snapshot["errors"], **(state.get("errors") or {})}
        usable = {"success", "partial"}
        not_ready = [a for a in REQUIRED_AGENTS if statuses.get(a) not in usable]
        planned_agents = [a for a in (*ANALYSIS_AGENTS, "risk") if statuses.get(a) != "skipped"]
        unavailable = [
            errors.get(a) or f"{LABELS[a]} {statuses.get(a, 'missing')}"
            for a in (*ANALYSIS_AGENTS, "risk") if statuses.get(a) in ("failed", "skipped")
        ]
        if not not_ready:
            report = generate_report(state, tracker.snapshot)
            all_success = all(statuses.get(a) == "success" for a in planned_agents)
            final = "completed" if all_success and len(planned_agents) == 4 else "partial"
            node_status, level = "success", "success"
            message = f"Report generated with {len(report['sections'])} sections"
            full, full_events = full_report(state)
            report["full_report"] = full
            if full.get("status") != "complete":
                final = "partial"
        else:
            report = {"status": "not_generated",
                      "reason": "Missing required analyses: " + ", ".join(f"{a} ({statuses.get(a)})" for a in not_ready)}
            any_usable = any(statuses.get(a) in usable for a in planned_agents)
            final = "partial" if any_usable else "failed"
            node_status, level, message = "skipped", "error", report["reason"]
        if deadline_hit:
            final = "partial" if final != "failed" else final
            unavailable = [*unavailable, deadline_hit[0]]
        duration = time.perf_counter() - started
        tracker.set_node("report", node_status, duration=duration)
        tracker.update(report=report, final_status=final, unavailable=unavailable, finished_at=time.time())
        tracker.set_task(
            final,
            finished=True,
            error="; ".join(unavailable) or None,
            result=task_result_pointer(state["task_id"], report, statuses),
        )
        events = [*full_events, emit("report", level, message, duration),
                  emit("plan", "success" if final == "completed" else "warning", f"Research finished: {final}")]
        return {"report": report, "final_status": final, "statuses": {"report": node_status},
                "durations": {"report": round(duration, 3)}, "events": events}

    builder = StateGraph(ResearchState)
    builder.add_node("planner", plan_node)
    builder.add_node("collect", collect_node)
    for agent in ANALYSIS_AGENTS:
        builder.add_node(agent, make_agent_node(agent))
    builder.add_node("validate", validate_node)
    builder.add_node("retry", retry_node)
    builder.add_node("risk", risk_node)
    builder.add_node("detect_conflicts", conflicts_node)
    builder.add_node("report_gate", report_node)

    builder.add_edge(START, "planner")
    builder.add_conditional_edges("planner", after_plan, {"collect": "collect", END: END})
    builder.add_conditional_edges("collect", after_collect, [*ANALYSIS_AGENTS, END])
    builder.add_edge(list(ANALYSIS_AGENTS), "validate")
    builder.add_conditional_edges("validate", after_validate, {"retry": "retry", "risk": "risk"})
    builder.add_edge("retry", "validate")
    builder.add_edge("risk", "detect_conflicts")
    builder.add_edge("detect_conflicts", "report_gate")
    builder.add_edge("report_gate", END)
    return builder.compile()


# ---------- entry points ----------

def _session_factory() -> SessionFactory:
    from ...db import SessionLocal  # lazy: tests swap the factory before the engine is touched

    return SessionLocal


def run_research_task(
    task_id: int,
    user_id: int,
    ticker: str,
    market: str,
    period: str,
    *,
    agents: list[str] | None = None,
    rerun: list[str] | None = None,
    previous_results: dict[str, Any] | None = None,
    question: str | None = None,
    session_factory: SessionFactory | None = None,
    runners: AgentRunners | None = None,
    settings: SupervisorSettings = supervisor_settings,
    sleep: Callable[[float], None] = time.sleep,
    report_llm: ReportLLMClient | None = None,
    deadline: float | None = None,
) -> ResearchState:
    """Run the whole supervisor graph for one task. Never raises.

    deadline: time.monotonic() value the run must finish by; defaults to now + settings.run_deadline_seconds.
    """
    if deadline is None:
        deadline = time.monotonic() + settings.run_deadline_seconds
    tracker = Tracker(task_id, ticker, session_factory or _session_factory(), settings.max_attempts)
    tracker.set_task("running")
    if rerun:
        for name in (*rerun, *DOWNSTREAM):
            tracker.snapshot["attempts"].pop(name, None)
            tracker.set_node(name, "pending", error=None)
        tracker.update(final_status=None, report=None, finished_at=None, started_at=time.time())
        question = question if question is not None else tracker.snapshot.get("question")
    else:
        tracker.update(started_at=time.time(), question=question)
    graph = build_graph(tracker, runners or default_runners(), settings, sleep, report_llm, deadline)
    initial: ResearchState = {
        "task_id": task_id, "user_id": user_id, "ticker": ticker, "market": market, "period": period,
        "requested_agents": agents, "rerun": rerun, "question": question, "results": dict(previous_results or {}),  # type: ignore[typeddict-unknown-key]
        "statuses": {k: v for k, v in tracker.snapshot["statuses"].items() if not rerun or k not in (*rerun, *DOWNSTREAM)},
        "attempts": {}, "errors": {}, "durations": {}, "events": [], "retry_queue": [],
    }
    try:
        return graph.invoke(initial, {"recursion_limit": 50})
    except Exception as exc:  # noqa: BLE001 - last line of defence: the task is marked failed, never left running
        logger.exception("Supervisor crashed for task %s", task_id)
        message = f"Supervisor error: {type(exc).__name__}: {exc}"
        tracker.update(final_status="failed", fatal_error=message, finished_at=time.time())
        tracker.event("plan", "error", message)
        tracker.set_task("failed", finished=True, error=message)
        return {**initial, "final_status": "failed", "fatal_error": message}
