"""Report exports: Markdown and PDF for full, partial, empty, Unicode and very long reports; filename, cache, auth."""

import re
from datetime import datetime, timezone

import pytest
from test_report import _inputs
from test_supervisor import Agents, env  # noqa: F401

from app.agents.report import generate_report
from app.agents.report.export import clean, pdf_text, report_filename, to_markdown, to_pdf
from app.agents.report.schemas import Block, MetricRow, ReportSection, ResearchReport, SourceRef

GENERATED = datetime(2026, 12, 27, 9, 30, tzinfo=timezone.utc)


def _pages(pdf: bytes) -> int:
    return len(re.findall(rb"/Type\s*/Page(?!s)", pdf))


def _assert_pdf(pdf: bytes, min_pages: int = 1) -> None:
    assert pdf.startswith(b"%PDF-") and pdf.rstrip().endswith(b"%%EOF")
    assert _pages(pdf) >= min_pages


def _bare(**fields) -> ResearchReport:
    base = {"task_id": 9, "ticker": "TEST", "market": "NSE", "generated_at": GENERATED, "status": "partial"}
    return ResearchReport(**{**base, **fields})


def test_full_report_exports():
    report = generate_report(_inputs())
    markdown = to_markdown(report)
    for text in ("[FACT]", "[CALCULATED]", "## Key metrics", "## Sources and timestamps", "1. [", "retrieved",
                 "Not financial advice", report.disclaimer, "| Metric | Value | Period | Tag | Sources | Method |"):
        assert text in markdown, text
    assert "Partial report" not in markdown
    _assert_pdf(to_pdf(report))


def test_partial_report_has_unavailable_box():
    report = generate_report(_inputs(news=False))
    markdown = to_markdown(report)
    assert "**Partial report. Unavailable sections and reasons:**" in markdown
    assert "**News and sentiment**: News analysis unavailable" in markdown
    assert "> Unavailable: News analysis unavailable" in markdown
    pdf = to_pdf(report)
    _assert_pdf(pdf)


def test_none_and_empty_fields_do_not_crash():
    report = _bare(
        company_name=None, as_of=None, question=None,
        sections=[ReportSection(key="overview", title="Company overview", available=False, notice=None),
                  ReportSection(key="sources", title="Sources and timestamps"),
                  ReportSection(key="fundamental", title="Fundamental analysis",
                                table=[MetricRow(label="P/E", value="", tag="FACT", source_ids=[42])],
                                blocks=[Block(text="", tag="AI")], charts=["price"])],
        sources=[SourceRef(id=1, type="news_article", title="", url=None, content_hash="x")],
        metadata={},
    )
    markdown = to_markdown(report)
    assert "No sources" not in markdown and "Untitled source" in markdown
    assert "Interactive charts are available in the dashboard." in markdown
    assert "## Disclaimer" in markdown and "Not financial advice" in markdown
    _assert_pdf(to_pdf(report))
    _assert_pdf(to_pdf(_bare()))  # nothing at all


def test_unicode_text_and_control_characters():
    text = "Revenue ₹1,234 crore — café Société Générale, naïve résumé\x00\x07 ✓ 日本"
    report = _bare(company_name="Tata Consultancy Services – TCS", question="Is ₹ revenue growing?",
                   executive_summary=[Block(text=text, tag="FACT", source_ids=[1])],
                   sections=[ReportSection(key="executive_summary", title="Executive summary",
                                           blocks=[Block(text=text, tag="FACT", source_ids=[1])])],
                   sources=[SourceRef(id=1, type="news_article", title="Société Générale note ₹",
                                      url="https://example.com/a?b=1&c=2", content_hash="h", retrieved_at=GENERATED)])
    markdown = to_markdown(report)
    assert "₹1,234" in markdown and "café" in markdown and "\x00" not in markdown and "\x07" not in markdown
    assert markdown.encode("utf-8").decode("utf-8") == markdown
    _assert_pdf(to_pdf(report))
    safe = pdf_text(text)
    assert "\x00" not in safe and ("₹" in safe or "Rs." in safe) and ("é" in safe or "cafe" in safe)
    assert pdf_text("<b>&") == "&lt;b&gt;&amp;"  # escaped for reportlab Paragraph
    assert clean(None) == ""


def test_very_long_text_and_table_span_pages():
    long_text = "Very long statement " * 600
    rows = [MetricRow(label=f"Metric {i}", value=str(i) * 40, period="2026-12-27 " * 10, tag="CALCULATED",
                      method="m" * 900) for i in range(250)]
    report = _bare(sections=[ReportSection(key="technical", title="Technical analysis", table=rows,
                                           blocks=[Block(text=long_text, tag="AI"),
                                                   Block(text="x" * 4000, tag="FACT", source_ids=[1])])],
                   sources=[SourceRef(id=1, type="market_data", title="Prices", url="https://example.com/" + "p" * 300,
                                      content_hash="h", retrieved_at=GENERATED)])
    markdown = to_markdown(report)
    assert markdown.count("| Metric ") >= 250
    pdf = to_pdf(report)
    _assert_pdf(pdf, min_pages=5)


def test_filename_format():
    report = generate_report(_inputs())
    assert report_filename(report, "pdf") == f"AAPL_research_report_{report.as_of}.pdf"
    odd = _bare(ticker="^nsei/../x", as_of="not a date")
    assert report_filename(odd, "md") == "NSEI.X_research_report_2026-12-27.md"


# ---------- API ----------

def test_export_api_filename_type_and_cache(env, monkeypatch):  # noqa: F811
    from app import data_cache

    monkeypatch.setitem(data_cache.cache_hooks, "enabled", True)  # exports are cached in the shared DB cache
    monkeypatch.setitem(data_cache.cache_hooks, "session_factory", env.session_factory)
    env.use(Agents())
    task_id = env.start()
    as_of = env.client.get(f"/api/research/{task_id}/report", headers=env.headers()).json()["as_of"]
    first = env.client.get(f"/api/research/{task_id}/report/export?format=pdf", headers=env.headers())
    assert first.status_code == 200 and first.headers["content-type"] == "application/pdf"
    assert f'filename="AAPL_research_report_{as_of}.pdf"' in first.headers["content-disposition"]
    assert first.headers["x-report-cache"] == "miss" and _pages(first.content) >= 1
    again = env.client.get(f"/api/research/{task_id}/report/export?format=pdf", headers=env.headers())
    assert again.headers["x-report-cache"] == "hit" and again.content == first.content
    md = env.client.get(f"/api/research/{task_id}/report/export?format=md", headers=env.headers())
    assert md.headers["content-type"].startswith("text/markdown") and "charset=utf-8" in md.headers["content-type"]
    assert f'filename="AAPL_research_report_{as_of}.md"' in md.headers["content-disposition"]
    assert env.client.post(f"/api/research/{task_id}/report/regenerate", headers=env.headers()).status_code == 200
    after = env.client.get(f"/api/research/{task_id}/report/export?format=pdf", headers=env.headers())
    assert after.headers["x-report-cache"] == "miss"  # regenerate invalidates the cache
    bad = env.client.get(f"/api/research/{task_id}/report/export?format=docx", headers=env.headers())
    assert bad.status_code == 422


@pytest.mark.parametrize("fmt", ["pdf", "md"])
def test_export_requires_auth_and_ownership(env, fmt):  # noqa: F811
    env.use(Agents())
    task_id = env.start()
    assert env.client.get(f"/api/research/{task_id}/report/export?format={fmt}").status_code == 401
    assert env.client.get(f"/api/research/{task_id}/report/export?format={fmt}", headers=env.headers(2)).status_code == 404
