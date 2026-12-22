"""Report Generation Agent: deterministic report first, then an optional single LLM call (injected, mockable) that may
only write the executive summary, short section interpretations and plain-English conflict explanations. All LLM
text is tagged AI and grounding-checked: a sentence whose numbers, tickers, dates or citations are not in the input
data is removed and flagged. With no LLM, or when it fails, the rule-based text stands and nothing is invented."""

import json
import logging
import math
import re
import time
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from datetime import datetime, timezone
from typing import Any, Protocol

from pydantic import BaseModel, ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from ...models import ResearchReportRecord
from .builder import ReportInputs, build_report
from .evaluate import evaluate_report
from .schemas import REQUIRED_SECTIONS, Block, LLMReportText, ResearchReport
from .sources import save_sources

logger = logging.getLogger(__name__)

MAX_LLM_RETRIES = 2
LLM_TIMEOUT_SECONDS = 45.0
MAX_SUMMARY_SENTENCES = 5
NOTE_SECTIONS = ("overview", "fundamental", "technical", "news", "risk", "scenarios")
REQUIRED_AGENTS = ("fundamental", "technical", "risk")  # news may be unavailable


class ReportLLMClient(Protocol):
    """Any client returning structured output for `schema` (model instance or dict). May set `last_usage`
    ({"input_tokens", "output_tokens", "cost_usd"}) after a call."""

    def generate_structured(self, prompt: str, schema: type[BaseModel]) -> BaseModel | dict[str, Any]: ...


# ---------- grounding ----------

_NUMBER = re.compile(r"(?<![A-Za-z_])-?\d[\d,]*(?:\.\d+)?")
_FACT_NUMBER = re.compile(r"\d+(?:\.\d+)?")
_ISO_DATE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")
_UPPER = re.compile(r"\b[A-Z][A-Z0-9&]{1,5}(?:\.[A-Z]{1,3})?\b")
_CITATION = re.compile(r"\[(\d+)\]")
_SENTENCE = re.compile(r"(?<=[.!?])\s+(?=[A-Z\"(\[])")
_ADVICE = re.compile(r"\b(buy|sell|hold|recommend(?:ed|s|ation)?|should (?:buy|sell|invest)|price target|"
                     r"target price|undervalued|overvalued)\b", re.IGNORECASE)
KNOWN_TERMS = {"AI", "RSI", "MACD", "SMA", "EMA", "ATR", "ROE", "VAR", "CVAR", "P/E", "PE", "EPS", "TTM", "YOY", "US",
               "USA", "NSE", "BSE", "USD", "INR", "EUR", "GBP", "CEO", "CFO", "IPO", "ETF", "GDP", "FACT", "OK"}


class GroundingIndex:
    """Everything the LLM is allowed to mention: numbers, ISO dates, upper-case tokens (tickers) and source ids."""

    def __init__(self, facts: dict[str, Any], source_ids: set[int]) -> None:
        text = json.dumps(facts, default=str)
        self.numbers = [float(n) for n in _FACT_NUMBER.findall(text.replace(",", ""))]
        self.dates = set(_ISO_DATE.findall(text))
        self.upper = {token.upper() for token in _UPPER.findall(text)}
        self.source_ids = source_ids

    def number_ok(self, token: str) -> bool:
        cleaned = token.replace(",", "")
        value = abs(float(cleaned))
        decimals = len(cleaned.split(".")[1]) if "." in cleaned else 0
        tolerance = 0.5 * 10 ** -decimals + 1e-9
        return any(math.isclose(value, v, abs_tol=tolerance) for v in self.numbers)

    def check(self, sentence: str) -> str | None:
        """Reason the sentence fails, or None when every claim in it is grounded."""
        if _ADVICE.search(sentence):
            return "contains investment-advice wording"
        for cited in _CITATION.findall(sentence):
            if int(cited) not in self.source_ids:
                return f"cites unknown source [{cited}]"
        body = _CITATION.sub("", sentence)
        for day in _ISO_DATE.findall(body):
            if day not in self.dates:
                return f"date {day} is not in the data"
        body = _ISO_DATE.sub("", body)
        for token in _NUMBER.findall(body):
            if not self.number_ok(token):
                return f"number {token} is not in the data"
        for token in _UPPER.findall(body):
            if token.upper() not in self.upper and token.upper() not in KNOWN_TERMS:
                return f"ticker or name {token} is not in the data"
        return None


def split_sentences(text: str) -> list[str]:
    return [s.strip() for s in _SENTENCE.split(text.strip()) if s.strip()]


def ground_text(text: str, index: GroundingIndex, where: str, stats: dict[str, Any],
                max_sentences: int | None = None) -> str:
    kept: list[str] = []
    for sentence in split_sentences(text):
        stats["checked"] += 1
        reason = index.check(sentence)
        if reason:
            stats["removed"] += 1
            stats["flagged"].append({"where": where, "sentence": sentence, "reason": reason})
            continue
        if max_sentences is not None and len(kept) >= max_sentences:
            stats["removed"] += 1
            stats["flagged"].append({"where": where, "sentence": sentence, "reason": "over the sentence limit"})
            continue
        stats["kept"] += 1
        kept.append(sentence)
    return " ".join(kept)


# ---------- LLM ----------

def llm_facts(report: ResearchReport) -> dict[str, Any]:
    """The computed facts only: what the deterministic report already states. No raw agent payloads."""
    sections = {}
    for section in report.sections:
        if section.key in ("sources", "disclaimer"):
            continue
        sections[section.key] = {
            "available": section.available,
            "notice": section.notice,
            "rows": [{"label": r.label, "value": r.value, "period": r.period, "tag": r.tag, "sources": r.source_ids}
                     for r in section.table],
            "statements": [{"text": b.text, "tag": b.tag, "sources": b.source_ids} for b in section.blocks
                           if b.tag != "AI"],
        }
    return {
        "ticker": report.ticker, "company": report.company_name, "market": report.market, "as_of": report.as_of,
        "question": report.question,
        "sections": sections,
        "conflicts": [c.model_dump(include={"agents", "severity", "title", "explanation", "resolution"})
                      for c in report.conflicts],
        "sources": [{"id": s.id, "type": s.type, "title": s.title} for s in report.sources],
    }


def llm_prompt(facts: dict[str, Any]) -> str:
    return (
        "You write short interpretations for an automated stock research report.\n"
        "Rules:\n"
        "- Use ONLY the facts in the JSON below. Do not add any number, date, ticker, company, news item or source "
        "that is not in it. Copy numbers exactly as written.\n"
        f"- executive_summary: at most {MAX_SUMMARY_SENTENCES} sentences.\n"
        f"- section_notes: optional, keys from {list(NOTE_SECTIONS)}, one or two sentences each, only for "
        "available sections.\n"
        "- conflict_explanations: one plain-English explanation per conflict, in the same order; keep the "
        "disagreement visible, do not resolve or soften it.\n"
        "- If a section is unavailable, say it is unavailable; never fill the gap.\n"
        "- You may cite sources as [n] using their ids.\n"
        "- No buy, sell or hold recommendation, no price targets, no advice.\n\n"
        f"FACTS:\n{json.dumps(facts, default=str, indent=1)}"
    )


def call_llm(llm: ReportLLMClient, prompt: str, timeout: float) -> tuple[LLMReportText | None, str | None, int]:
    """One structured call with up to MAX_LLM_RETRIES retries. Returns (text, error, attempts)."""
    error: str | None = None
    attempts = 0
    for attempts in range(1, MAX_LLM_RETRIES + 2):
        pool = ThreadPoolExecutor(max_workers=1)
        try:
            raw = pool.submit(llm.generate_structured, prompt, LLMReportText).result(timeout=timeout)
            data = raw.model_dump() if isinstance(raw, BaseModel) else raw
            return LLMReportText.model_validate(data), None, attempts
        except FutureTimeout:
            error = f"LLM timed out after {timeout:g}s"
        except ValidationError as exc:
            error = f"LLM output failed validation: {exc.errors()[0]['msg']}"
        except Exception as exc:  # noqa: BLE001 - any client failure falls back to rule-based text
            error = f"LLM error: {type(exc).__name__}: {exc}"
        finally:
            pool.shutdown(wait=False, cancel_futures=True)
        logger.warning("Report LLM attempt %s failed: %s", attempts, error)
    return None, error, attempts


def _apply_llm(report: ResearchReport, text: LLMReportText, index: GroundingIndex, stats: dict[str, Any]) -> bool:
    """Returns False when the executive summary had to fall back to rule-based text."""
    summary = ground_text(text.executive_summary, index, "executive_summary", stats, MAX_SUMMARY_SENTENCES)
    summary_ok = bool(summary)
    if summary_ok:
        report.executive_summary = [Block(text=summary, tag="AI", source_ids=_cited(summary))]
    by_key = {section.key: section for section in report.sections}
    for key, note in text.section_notes.items():
        section = by_key.get(key)
        if key not in NOTE_SECTIONS or section is None or not section.available:
            if note.strip():
                stats["flagged"].append({"where": f"section:{key}", "sentence": note,
                                         "reason": "note for an unknown or unavailable section"})
            continue
        kept = ground_text(note, index, f"section:{key}", stats)
        if kept:
            section.blocks.append(Block(text=kept, tag="AI", source_ids=_cited(kept)))
    conflicts_section = by_key["conflicts"]
    for position, explanation in enumerate(text.conflict_explanations):
        if position >= len(report.conflicts):
            break
        kept = ground_text(explanation, index, f"conflict:{position + 1}", stats)
        if kept:
            report.conflicts[position].ai_explanation = kept
            conflicts_section.blocks.append(Block(text=kept, tag="AI", source_ids=_cited(kept)))
    return summary_ok


def _cited(text: str) -> list[int]:
    return sorted({int(n) for n in _CITATION.findall(text)})


# ---------- entry points ----------

def generate_report(inputs: ReportInputs, llm: ReportLLMClient | None = None,
                    timeout: float = LLM_TIMEOUT_SECONDS) -> ResearchReport:
    started = time.perf_counter()
    report = build_report(inputs)
    partial_reasons: list[str] = []
    stats: dict[str, Any] = {"checked": 0, "kept": 0, "removed": 0, "flagged": []}
    llm_error: str | None = None
    attempts = 0
    usage = None

    if llm is not None:
        index = GroundingIndex(llm_facts(report), {s.id for s in report.sources})
        text, llm_error, attempts = call_llm(llm, llm_prompt(llm_facts(report)), timeout)
        usage = getattr(llm, "last_usage", None)
        if text is None:
            partial_reasons.append(f"AI interpretation unavailable ({llm_error}); rule-based text was used.")
        elif not _apply_llm(report, text, index, stats):
            partial_reasons.append("Every AI summary sentence failed the grounding check; rule-based summary used.")
    else:
        report.limitations.append("No LLM is configured: all text is rule-based from the agents' outputs.")
    if stats["removed"]:
        report.limitations.append(f"{stats['removed']} AI sentence(s) were removed because they were not grounded "
                                  f"in the input data.")
    by_key = {section.key: section for section in report.sections}
    by_key["executive_summary"].blocks = list(report.executive_summary)
    by_key["limitations"].blocks = [Block(text=t, tag="CALCULATED", method="Data checks by the agents and supervisor")
                                    for t in report.limitations]

    # completeness
    report.completeness = {key: key in by_key and by_key[key].available for key in REQUIRED_SECTIONS}
    missing = [key for key in REQUIRED_SECTIONS if key not in by_key]
    if missing:
        partial_reasons.append(f"Missing sections: {', '.join(missing)}")
    for key, notice in report.unavailable.items():
        partial_reasons.append(notice)
    for agent in ("fundamental", "technical", "news", "risk"):
        if inputs.statuses.get(agent) == "partial":
            partial_reasons.append(f"The {agent} agent returned partial data.")
    report.status = "partial" if partial_reasons else "complete"
    report.metadata = {
        "llm_used": llm is not None and llm_error is None,
        "llm_configured": llm is not None,
        "llm_error": llm_error,
        "llm_attempts": attempts,
        "llm_usage": usage,
        "duration_s": round(time.perf_counter() - started, 3),
        "grounding": stats,
        "partial_reasons": list(dict.fromkeys(partial_reasons)),
        "missing_sections": missing,
    }
    report.metadata["quality"] = evaluate_report(report)
    return report


def inputs_from_state(state: dict[str, Any], snapshot: dict[str, Any]) -> ReportInputs:
    return ReportInputs(
        task_id=state["task_id"], ticker=state["ticker"], market=state["market"], period=state.get("period"),
        question=state.get("question"),
        results={k: v for k, v in (state.get("results") or {}).items() if v is not None},
        statuses={**(snapshot.get("statuses") or {}), **(state.get("statuses") or {})},
        errors={**(snapshot.get("errors") or {}), **(state.get("errors") or {})},
        conflicts=list(snapshot.get("conflicts") or []), market_data=state.get("market_data"),
        plan_notes=list(snapshot.get("plan_notes") or []),
    )


def required_ready(statuses: dict[str, str]) -> list[str]:
    """Required analyses that are not usable. Empty means the report may run."""
    return [agent for agent in REQUIRED_AGENTS if statuses.get(agent) not in ("success", "partial")]


def save_report(session: Session, user_id: int, report: ResearchReport) -> ResearchReportRecord:
    """Upsert research_reports and replace source_documents for the task. Commits."""
    row = session.scalar(select(ResearchReportRecord).where(ResearchReportRecord.task_id == report.task_id))
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    if row is None:
        row = ResearchReportRecord(task_id=report.task_id, user_id=user_id, ticker=report.ticker, created_at=now,
                                   status=report.status, report_content={})
        session.add(row)
    row.ticker = report.ticker
    row.status = report.status
    row.report_content = report.model_dump(mode="json")
    row.summary = report.summary_text()[:4000]
    row.limitations = list(report.limitations)
    row.created_at = now
    row.updated_at = now
    save_sources(session, report.task_id, report.sources)
    session.commit()
    return row
