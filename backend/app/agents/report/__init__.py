"""Report Generation Agent (module 8)."""

from .agent import ReportLLMClient, generate_report, inputs_from_state, required_ready, save_report
from .builder import ReportInputs, build_report
from .schemas import ResearchReport

__all__ = ["ReportInputs", "ReportLLMClient", "ResearchReport", "build_report", "generate_report",
           "inputs_from_state", "required_ready", "save_report"]
