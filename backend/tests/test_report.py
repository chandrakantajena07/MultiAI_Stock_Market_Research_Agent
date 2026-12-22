"""Report Generation Agent (module 8). Agents and the LLM are mocked; risk runs its real offline calculations."""

import time

import pytest
from sqlalchemy import select
from test_supervisor import NOW, SOURCE, Agents, _fundamental, _market_data, _technical, env  # noqa: F401

from app.agents.report import ReportInputs, generate_report
from app.agents.report.export import to_markdown, to_pdf
from app.agents.report.schemas import REQUIRED_SECTIONS
from app.agents.supervisor.runners import AgentContext
from app.agents.supervisor.runners import _risk as real_risk
from app.models import SourceDocument
from app.schemas import NewsArticle, NewsSentimentResponse

STATUSES = {"fundamental": "success", "technical": "success", "news": "success", "risk": "success"}


def _news_with_urls() -> NewsSentimentResponse:
    articles = [
        NewsArticle(title="Apple beats estimates", url="https://news.example.com/a", publisher="Wire",
                    published_at=NOW, sentiment_score=0.4, sentiment="positive"),
        NewsArticle(title="Apple supplier update", url="https://news.example.com/b", publisher="Daily",
                    published_at=NOW, sentiment_score=0.0, sentiment="neutral"),
        NewsArticle(title="Apple beats estimates (repost)", url="https://news.example.com/a/", publisher="Wire",
                    published_at=NOW, sentiment_score=0.4, sentiment="positive"),  # same URL: deduplicated
    ]
    return NewsSentimentResponse(ticker="AAPL", market="US", articles=articles, article_count=3, sentiment="positive",
                                 sentiment_score=0.27, positive_count=2, neutral_count=1, negative_count=0,
                                 methodology="test", source=SOURCE)


def _inputs(news: bool = True, **overrides) -> ReportInputs:
    results = {"fundamental": _fundamental(), "technical": _technical()}
    if news:
        results["news"] = _news_with_urls()
    market = _market_data()
    results["risk"] = real_risk(AgentContext(ticker="AAPL", market="US", period="1y", market_data=market,
                                             results=dict(results)))
    statuses = dict(STATUSES)
    errors = {}
    if not news:
        statuses["news"] = "failed"
        errors["news"] = "News unavailable after 2 retries: RuntimeError: feed down"
    conflicts = [{"type": "stance", "agents": ["technical", "news"], "severity": "medium",
                  "title": "Technical is bearish while news is bullish", "explanation": "Trend downward vs positive news",
                  "resolution": {"summary": "Unresolved."}}]
    data = dict(task_id=1, ticker="AAPL", market="US", period="1y", results=results, statuses=statuses, errors=errors,
                conflicts=conflicts, market_data=market)
    return ReportInputs(**{**data, **overrides})


class FakeLLM:
    def __init__(self, reply=None, error: Exception | None = None, delay: float = 0.0):
        self.reply, self.error, self.delay, self.calls = reply, error, delay, 0
        self.last_usage = {"input_tokens": 1200, "output_tokens": 150, "cost_usd": 0.002}

    def generate_structured(self, prompt, schema):
        self.calls += 1
        if self.delay:
            time.sleep(self.delay)
        if self.error:
            raise self.error
        return self.reply


def _section(report, key):
    return next(section for section in report.sections if section.key == key)


# ---------- agent ----------

def test_full_inputs_give_every_section_and_complete_status():
    report = generate_report(_inputs())
    assert [s.key for s in report.sections] == list(REQUIRED_SECTIONS)
    assert all(report.completeness.values()) and report.status == "complete"
    assert report.metadata["llm_used"] is False and report.metadata["partial_reasons"] == []
    assert report.conflicts[0].agents == ["technical", "news"]  # shown, not smoothed over
    assert report.conflicts[0].resolution == "Unresolved."
    assert {m.label for m in report.key_metrics} >= {"Price", "P/E", "ROE", "RSI 14", "Volatility", "Max drawdown",
                                                     "Risk level"}
    for section in report.sections:
        for item in [*section.blocks, *section.table]:
            assert item.tag in ("FACT", "CALCULATED", "AI")
            assert item.tag != "AI"  # no LLM, so nothing is AI
    assert "not financial advice" in _section(report, "disclaimer").notice


def test_news_unavailable_says_so_and_invents_nothing():
    report = generate_report(_inputs(news=False))
    news = _section(report, "news")
    assert news.available is False and news.blocks == [] and news.table == []
    assert news.notice == "News analysis unavailable: News unavailable after 2 retries: RuntimeError: feed down"
    assert report.status == "partial" and report.completeness["news"] is False
    assert report.unavailable["news"] == news.notice
    assert news.notice in report.metadata["partial_reasons"]
    assert not any(s.type in ("news_article", "news_provider") for s in report.sources)
    assert "sentiment" not in report.charts
    summary = " ".join(b.text for b in report.executive_summary)
    assert "sentiment" not in summary.lower()


def test_llm_sentence_with_invented_number_is_removed_and_flagged():
    base = generate_report(_inputs())
    close = _section(base, "technical").table[0].value  # e.g. "109.67", present in the data
    reply = {
        "executive_summary": (f"Apple closed at {close} in the latest session [1]. "
                              "Revenue will grow 47.3% next year. Analysts at XYZW expect more. "
                              "You should buy the shares now."),
        "section_notes": {"technical": "The trend reading is upward.", "news": "Coverage beat 99.9% of peers."},
        "conflict_explanations": ["Technical and news point in different directions, and this is not resolved."],
    }
    llm = FakeLLM(reply)
    report = generate_report(_inputs(), llm)
    assert llm.calls == 1 and report.metadata["llm_used"] is True
    summary = report.executive_summary
    assert len(summary) == 1 and summary[0].tag == "AI" and summary[0].source_ids == [1]
    assert summary[0].text == f"Apple closed at {close} in the latest session [1]."
    flagged = {item["sentence"]: item["reason"] for item in report.metadata["grounding"]["flagged"]}
    assert flagged["Revenue will grow 47.3% next year."] == "number 47.3 is not in the data"
    assert "XYZW" in flagged["Analysts at XYZW expect more."]
    assert "advice" in flagged["You should buy the shares now."]
    assert flagged["Coverage beat 99.9% of peers."] == "number 99.9 is not in the data"
    assert any(b.tag == "AI" and "upward" in b.text for b in _section(report, "technical").blocks)
    assert not any(b.tag == "AI" for b in _section(report, "news").blocks)
    assert report.conflicts[0].ai_explanation.startswith("Technical and news point")
    quality = report.metadata["quality"]
    assert quality["ai_sentences_removed"] == 4 and 0 < quality["grounding_pass_rate"] < 1
    assert quality["llm_input_tokens"] == 1200 and quality["llm_cost_usd"] == 0.002
    assert report.status == "complete"  # the grounded summary survived


@pytest.mark.parametrize("llm", [FakeLLM(error=TimeoutError("upstream timeout")),
                                 FakeLLM(error=RuntimeError("500 from provider")),
                                 FakeLLM({"executive_summary": "x"}, delay=1.0)])
def test_llm_failure_or_timeout_falls_back_to_rule_based_partial(llm):
    report = generate_report(_inputs(), llm, timeout=0.1)
    assert llm.calls == 3  # first call plus 2 retries
    assert report.status == "partial" and report.metadata["llm_used"] is False
    assert report.metadata["llm_error"]
    assert all(block.tag != "AI" for section in report.sections for block in section.blocks)
    assert report.executive_summary == generate_report(_inputs()).executive_summary
    assert any("AI interpretation unavailable" in reason for reason in report.metadata["partial_reasons"])


def test_every_fact_has_a_valid_source_and_numbering_is_consistent():
    report = generate_report(_inputs())
    ids = [source.id for source in report.sources]
    assert ids == list(range(1, len(ids) + 1))
    assert len({s.content_hash for s in report.sources}) == len(ids)
    news_urls = [s.url for s in report.sources if s.type == "news_article"]
    assert news_urls == ["https://news.example.com/a", "https://news.example.com/b"]  # repost deduplicated
    for section in report.sections:
        for item in [*section.blocks, *section.table]:
            if item.tag == "FACT":
                assert item.source_ids and set(item.source_ids) <= set(ids), (section.key, item)
    quality = report.metadata["quality"]
    assert quality["citation_coverage"] == 1.0 and quality["citation_validity"] == 1.0
    assert quality["citation_numbering_consistent"] is True and quality["section_completeness"] == 1.0
    assert quality["grounding_pass_rate"] is None  # no AI text to check


def test_markdown_and_pdf_exports():
    report = generate_report(_inputs(news=False))
    markdown = to_markdown(report)
    for text in ("**[FACT]**", "**[CALCULATED]**", "## Sources and timestamps", "https://example.com",
                 "retrieved", "Disclaimer", "not financial advice", "News analysis unavailable", "Partial report"):
        assert text in markdown, text
    pdf = to_pdf(report)
    assert pdf.startswith(b"%PDF-") and pdf.rstrip().endswith(b"%%EOF") and len(pdf) > 2000


# ---------- supervisor + API ----------

def test_supervisor_saves_report_and_api_serves_it(env):  # noqa: F811
    env.use(Agents())
    task_id = env.start()
    status = env.status(task_id)
    assert status["status"] == "completed"
    assert status["report"]["full_report"]["status"] == "complete"
    response = env.client.get(f"/api/research/{task_id}/report", headers=env.headers())
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "complete" and body["metadata"]["quality"]["section_completeness"] == 1.0
    with env.session_factory() as session:
        rows = session.scalars(select(SourceDocument).where(SourceDocument.task_id == task_id)).all()
        assert sorted(r.source_number for r in rows) == [s["id"] for s in body["sources"]]
    history = env.client.get("/api/research/reports?ticker=aap", headers=env.headers()).json()
    assert [(h["task_id"], h["ticker"], h["status"]) for h in history] == [(task_id, "AAPL", "complete")]
    md = env.client.get(f"/api/research/{task_id}/report/export?format=md", headers=env.headers())
    assert md.status_code == 200 and "attachment" in md.headers["content-disposition"]
    pdf = env.client.get(f"/api/research/{task_id}/report/export?format=pdf", headers=env.headers())
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF-")


def test_news_failure_makes_saved_report_partial(env):  # noqa: F811
    env.use(Agents(news=[RuntimeError("feed down")]))
    task_id = env.start()
    body = env.client.get(f"/api/research/{task_id}/report", headers=env.headers()).json()
    assert body["status"] == "partial" and body["unavailable"]["news"].startswith("News analysis unavailable")


def test_regenerate_does_not_rerun_agents(env):  # noqa: F811
    agents = env.use(Agents())
    task_id = env.start()
    first = env.client.get(f"/api/research/{task_id}/report", headers=env.headers()).json()
    before = dict(agents.calls)
    response = env.client.post(f"/api/research/{task_id}/report/regenerate", headers=env.headers())
    assert response.status_code == 200, response.text
    assert agents.calls == before
    again = response.json()
    assert again["generated_at"] != first["generated_at"]
    assert [s["key"] for s in again["sections"]] == [s["key"] for s in first["sections"]]
    assert again["sources"] == first["sources"]


def test_report_not_generated_yet_is_404(env):  # noqa: F811
    env.use(Agents(technical=[ValueError("no price data")]))
    task_id = env.start()
    response = env.client.get(f"/api/research/{task_id}/report", headers=env.headers())
    assert response.status_code == 404 and response.json()["detail"] == "Report not generated yet"


def test_user_cannot_access_another_users_report(env):  # noqa: F811
    env.use(Agents())
    task_id = env.start(user_id=1)
    other = env.headers(2)
    assert env.client.get(f"/api/research/{task_id}/report", headers=other).status_code == 404
    assert env.client.get(f"/api/research/{task_id}/report/export?format=pdf", headers=other).status_code == 404
    assert env.client.post(f"/api/research/{task_id}/report/regenerate", headers=other).status_code == 404
    assert env.client.get("/api/research/reports", headers=other).json() == []
    assert env.client.get(f"/api/research/{task_id}/report").status_code == 401
