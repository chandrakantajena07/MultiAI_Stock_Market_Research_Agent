"""Shared LangGraph state for one research task."""

from typing import Annotated, Any, Literal, TypedDict

AgentStatus = Literal["pending", "running", "success", "partial", "failed", "skipped"]
TaskStatus = Literal["queued", "running", "completed", "partial", "failed"]

ANALYSIS_AGENTS: tuple[str, ...] = ("fundamental", "technical", "news")
REQUIRED_AGENTS: tuple[str, ...] = ("fundamental", "technical", "risk")  # news may be unavailable
WORKFLOW_NODES: tuple[str, ...] = ("plan", "collect", "fundamental", "technical", "news", "risk", "conflicts", "report")
RESET = "__reset__"


def merge_dicts(left: dict[str, Any] | None, right: dict[str, Any] | None) -> dict[str, Any]:
    """Reducer so parallel agent nodes can each write their own key. {RESET: True} clears the dict."""
    if right and right.get(RESET):
        return {}
    return {**(left or {}), **(right or {})}


def append_list(left: list[Any] | None, right: list[Any] | None) -> list[Any]:
    return [*(left or []), *(right or [])]


class ResearchState(TypedDict, total=False):
    task_id: int
    user_id: int
    ticker: str
    market: str
    period: str
    requested_agents: list[str] | None  # None = run every analysis agent
    question: str | None  # optional research question, answered in the report overview
    plan_notes: list[str]  # decisions taken after collect, with the reason
    cross_checks: list[dict[str, Any]]
    rerun: list[str] | None  # set by the retry endpoint: only these agents run again
    plan: list[str]
    to_run: list[str]  # analysis agents that run in this pass
    market_data: Any  # MarketDataResponse shared by all agents, kept in memory only
    benchmark_ticker: str | None
    benchmark_data: Any
    results: Annotated[dict[str, Any], merge_dicts]  # agent -> validated Pydantic output
    outcomes: Annotated[dict[str, Any], merge_dicts]  # agent -> raw output/error of the latest attempt
    statuses: Annotated[dict[str, AgentStatus], merge_dicts]
    attempts: Annotated[dict[str, int], merge_dicts]
    errors: Annotated[dict[str, str], merge_dicts]
    durations: Annotated[dict[str, float], merge_dicts]
    retry_queue: list[str]
    conflicts: list[dict[str, Any]]
    missing_inputs: list[str]
    report: dict[str, Any] | None
    events: Annotated[list[dict[str, Any]], append_list]
    final_status: TaskStatus | None
    fatal_error: str | None

TASK_RESULT_KIND = "supervisor_workflow"  # research_tasks.result_json["kind"] for supervisor runs
