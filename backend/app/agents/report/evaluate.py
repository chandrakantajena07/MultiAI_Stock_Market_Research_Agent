"""Report quality metrics stored in report.metadata["quality"]: citation coverage and validity, section completeness,
number-grounding pass rate, generation time and LLM usage."""

from typing import Any
from urllib.parse import urlparse

from .schemas import REQUIRED_SECTIONS, ResearchReport


def url_ok(url: str | None) -> bool:
    if not url:
        return False
    parsed = urlparse(url)
    return parsed.scheme in ("http", "https") and bool(parsed.netloc)


def _ratio(part: int, whole: int) -> float | None:
    return round(part / whole, 4) if whole else None


def evaluate_report(report: ResearchReport) -> dict[str, Any]:
    fact_items = [(b.source_ids) for s in report.sections for b in s.blocks if b.tag == "FACT"]
    fact_items += [(r.source_ids) for s in report.sections for r in s.table if r.tag == "FACT"]
    cited_facts = sum(1 for ids in fact_items if ids)

    by_id = {source.id: source for source in report.sources}
    cited_ids = {i for s in report.sections for item in (*s.blocks, *s.table) for i in item.source_ids}
    cited_ids |= {i for b in report.executive_summary for i in b.source_ids}
    invalid: list[dict[str, Any]] = []
    for source_id in sorted(cited_ids):
        source = by_id.get(source_id)
        problems = []
        if source is None:
            problems.append("source id does not exist")
        else:
            if not url_ok(source.url):
                problems.append("URL missing or malformed")
            if source.retrieved_at is None and source.published_at is None:
                problems.append("no date")
            if source.type == "news_article" and source.published_at is None:
                problems.append("no published date")
        if problems:
            invalid.append({"id": source_id, "problems": problems})
    numbering_ok = [source.id for source in report.sources] == list(range(1, len(report.sources) + 1))

    present = {s.key: s.available for s in report.sections}
    complete = sum(1 for key in REQUIRED_SECTIONS if present.get(key))

    grounding = (report.metadata or {}).get("grounding") or {}
    checked = grounding.get("checked", 0)
    usage = (report.metadata or {}).get("llm_usage") or {}
    return {
        "citation_coverage": _ratio(cited_facts, len(fact_items)),
        "fact_items": len(fact_items),
        "fact_items_cited": cited_facts,
        "citation_validity": _ratio(len(cited_ids) - len(invalid), len(cited_ids)),
        "cited_sources": len(cited_ids),
        "invalid_citations": invalid,
        "citation_numbering_consistent": numbering_ok,
        "section_completeness": _ratio(complete, len(REQUIRED_SECTIONS)),
        "sections_available": complete,
        "sections_required": len(REQUIRED_SECTIONS),
        "grounding_pass_rate": _ratio(grounding.get("kept", 0), checked),  # None when there was no AI text
        "ai_sentences_checked": checked,
        "ai_sentences_removed": grounding.get("removed", 0),
        "generation_seconds": (report.metadata or {}).get("duration_s"),
        "llm_input_tokens": usage.get("input_tokens"),
        "llm_output_tokens": usage.get("output_tokens"),
        "llm_cost_usd": usage.get("cost_usd"),
    }
