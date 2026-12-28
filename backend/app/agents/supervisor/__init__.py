"""Supervisor agent. The graph (LangGraph) is imported lazily so API cold starts do not pay for it."""

from typing import Any

from .config import SupervisorSettings, supervisor_settings
from .state import ResearchState

_LAZY = {
    "build_graph": "graph", "generate_report": "graph", "run_research_task": "graph",
    "AgentContext": "runners", "AgentRunners": "runners", "default_runners": "runners", "validate_output": "runners",
}

__all__ = ["AgentContext", "AgentRunners", "ResearchState", "SupervisorSettings", "build_graph", "default_runners",
           "generate_report", "run_research_task", "supervisor_settings", "validate_output"]


def __getattr__(name: str) -> Any:
    if name in _LAZY:
        import importlib

        return getattr(importlib.import_module(f".{_LAZY[name]}", __name__), name)
    raise AttributeError(name)
