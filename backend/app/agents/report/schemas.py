"""Report Generation Agent schemas. Every statement is a Block tagged FACT (from a cited source), CALCULATED
(computed in code, with its method) or AI (model interpretation of the computed facts)."""

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

Tag = Literal["FACT", "CALCULATED", "AI"]
ReportStatus = Literal["complete", "partial"]

SECTION_ORDER: tuple[tuple[str, str], ...] = (
    ("overview", "Company overview"),
    ("executive_summary", "Executive summary"),
    ("fundamental", "Fundamental analysis"),
    ("technical", "Technical analysis"),
    ("news", "News and sentiment"),
    ("risk", "Risk assessment"),
    ("conflicts", "Conflicting findings"),
    ("scenarios", "Scenarios"),
    ("limitations", "Data limitations and uncertainty"),
    ("sources", "Sources and timestamps"),
    ("disclaimer", "Disclaimer"),
)
REQUIRED_SECTIONS: tuple[str, ...] = tuple(key for key, _ in SECTION_ORDER)
DISCLAIMER = ("This report is generated automatically from historical market data, company filings data and news "
              "headlines. It is for information and research only and is not financial advice. It makes no buy, sell "
              "or hold recommendation. Check the cited sources before relying on any figure.")


class Block(BaseModel):
    text: str
    tag: Tag
    source_ids: list[int] = Field(default_factory=list)
    method: str | None = None  # CALCULATED: formula and window


class MetricRow(BaseModel):
    label: str
    value: str  # formatted for display
    raw: float | str | None = None
    period: str | None = None  # date, window or fiscal period the value refers to
    tag: Tag
    source_ids: list[int] = Field(default_factory=list)
    method: str | None = None


class ReportSection(BaseModel):
    key: str
    title: str
    available: bool = True
    notice: str | None = None  # e.g. "News analysis unavailable: <reason>"
    blocks: list[Block] = Field(default_factory=list)
    table: list[MetricRow] = Field(default_factory=list)
    charts: list[str] = Field(default_factory=list)  # keys into ResearchReport.charts


class ReportConflict(BaseModel):
    agents: list[str]
    severity: str | None = None
    title: str
    explanation: str | None = None
    resolution: str | None = None
    ai_explanation: str | None = None
    tag: Tag = "CALCULATED"


class SourceRef(BaseModel):
    id: int
    type: str  # market_data | financial_statements | technical_data | news_provider | news_article
    title: str
    url: str | None = None
    provider: str | None = None
    published_at: datetime | None = None
    retrieved_at: datetime | None = None
    content_hash: str


class KeyMetric(BaseModel):
    label: str
    value: str | None = None
    tag: Tag
    source_ids: list[int] = Field(default_factory=list)


class ResearchReport(BaseModel):
    task_id: int
    ticker: str
    company_name: str | None = None
    market: str
    period: str | None = None
    question: str | None = None
    as_of: str | None = None  # date of the latest price used
    generated_at: datetime
    status: ReportStatus
    executive_summary: list[Block] = Field(default_factory=list)
    key_metrics: list[KeyMetric] = Field(default_factory=list)
    sections: list[ReportSection] = Field(default_factory=list)
    conflicts: list[ReportConflict] = Field(default_factory=list)
    sources: list[SourceRef] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)
    unavailable: dict[str, str] = Field(default_factory=dict)  # section key -> reason
    completeness: dict[str, bool] = Field(default_factory=dict)
    charts: dict[str, Any] = Field(default_factory=dict)
    disclaimer: str = DISCLAIMER
    metadata: dict[str, Any] = Field(default_factory=dict)  # llm_used, duration_s, grounding, quality...

    def summary_text(self) -> str:
        return " ".join(block.text for block in self.executive_summary)


class LLMReportText(BaseModel):
    """The only things the LLM may write. All of it is tagged AI and grounding-checked."""

    executive_summary: str = Field(min_length=1)
    section_notes: dict[str, str] = Field(default_factory=dict)  # section key -> short interpretation
    conflict_explanations: list[str] = Field(default_factory=list)  # same order as the conflicts given
