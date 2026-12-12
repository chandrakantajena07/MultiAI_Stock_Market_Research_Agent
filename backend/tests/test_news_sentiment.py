from fastapi.testclient import TestClient

from app import main, news_sentiment
from app.main import app
from app.schemas import NewsSentimentResponse

client = TestClient(app)


def test_news_sentiment_parses_yahoo_formats_and_scores_articles(monkeypatch):
    class FakeSearch:
        news = [
            {
                "content": {
                    "title": "Example Corp beats earnings estimates with strong growth",
                    "summary": "Revenue improved.",
                    "pubDate": "2026-12-01T10:00:00Z",
                    "canonicalUrl": {"url": "https://news.example.com/positive"},
                    "provider": {"displayName": "Example News"},
                }
            },
            {
                "title": "Example Corp misses earnings estimates after revenue decline",
                "summary": "Shares fall.",
                "providerPublishTime": 1796126400,
                "link": "https://news.example.com/negative",
                "publisher": "Example Wire",
            },
            {
                "content": {
                    "title": "Example Corp beats earnings estimates with strong growth",
                    "canonicalUrl": {"url": "https://news.example.com/positive"},
                }
            },
        ]

    monkeypatch.setattr(news_sentiment.yf, "Search", lambda *args, **kwargs: FakeSearch())

    result = news_sentiment.run_news_sentiment_analysis("exmp")

    assert result.ticker == "EXMP"
    assert result.article_count == 2
    assert result.positive_count == 1
    assert result.negative_count == 1
    assert result.sentiment == "neutral"
    assert result.sentiment_score == 0
    assert result.articles[0].published_at.isoformat() == "2026-12-01T10:00:00+00:00"
    assert result.articles[0].publisher == "Example News"
    assert result.articles[1].publisher == "Example Wire"
    assert result.articles[0].event_types == ["earnings"]
    assert len(result.conflicting_reports) == 1
    assert result.source.url.endswith("/EXMP/news/")


def test_news_sentiment_handles_no_news_and_nse_tickers(monkeypatch):
    class FakeSearch:
        news = []

    search_calls = []

    def fake_search(query, **kwargs):
        search_calls.append((query, kwargs))
        return FakeSearch()

    monkeypatch.setattr(news_sentiment.yf, "Search", fake_search)

    result = news_sentiment.run_news_sentiment_analysis("reliance", market="NSE")

    assert result.ticker == "RELIANCE.NS"
    assert result.sentiment == "insufficient_data"
    assert result.sentiment_score is None
    assert result.data_gaps == ["Yahoo Finance returned no recent news articles for this ticker."]
    assert search_calls[0][0] == "RELIANCE"
    assert search_calls[0][1]["news_count"] == 10


def test_indian_news_search_keeps_only_matching_related_tickers(monkeypatch):
    class FakeSearch:
        news = [
            {
                "title": "Unrelated company reports strong growth",
                "relatedTickers": ["OTHER.NS"],
                "link": "https://news.example.com/unrelated",
            },
            {
                "title": "Reliance announces a major expansion",
                "relatedTickers": ["RELIANCE.NS", "JIO"],
                "link": "https://news.example.com/reliance",
            },
        ]

    queries = []
    monkeypatch.setattr(
        news_sentiment.yf,
        "Search",
        lambda query, **_kwargs: (queries.append(query) or FakeSearch()),
    )

    result = news_sentiment.run_news_sentiment_analysis("RELIANCE", market="NSE")

    assert queries == ["RELIANCE"]
    assert result.article_count == 1
    assert result.articles[0].title == "Reliance announces a major expansion"


def test_news_agent_identifies_event_types_and_uncertainty_cues(monkeypatch):
    class FakeSearch:
        news = [
            {
                "content": {
                    "title": "Acme is considering an acquisition, according to sources",
                    "summary": "The deal may face a regulatory probe.",
                    "pubDate": "2026-12-01T10:00:00Z",
                    "canonicalUrl": {"url": "https://news.example.com/acme"},
                    "provider": {"displayName": "Example News"},
                }
            }
        ]

    monkeypatch.setattr(news_sentiment.yf, "Search", lambda *args, **kwargs: FakeSearch())

    result = news_sentiment.run_news_sentiment_analysis("EXMP")
    article = result.articles[0]

    assert article.event_types == ["acquisition", "regulatory"]
    assert article.uncertainty_indicators == ["according to sources", "may", "considering"]
    assert "financing needs" in article.investor_relevance
    assert article.url == "https://news.example.com/acme"
    assert article.published_at.isoformat() == "2026-12-01T10:00:00+00:00"


def test_news_agent_flags_opposing_coverage_as_a_candidate_not_fact(monkeypatch):
    class FakeSearch:
        news = [
            {
                "title": "Acme acquisition approved",
                "link": "https://news.example.com/approved",
                "providerPublishTime": 1796126400,
            },
            {
                "title": "Acme acquisition blocked",
                "link": "https://news.example.com/blocked",
                "providerPublishTime": 1796126400,
            },
        ]

    monkeypatch.setattr(news_sentiment.yf, "Search", lambda *args, **kwargs: FakeSearch())

    result = news_sentiment.run_news_sentiment_analysis("EXMP")

    assert [article.sentiment for article in result.articles] == ["positive", "negative"]
    assert len(result.conflicting_reports) == 1
    conflict = result.conflicting_reports[0]
    assert conflict.event_types == ["acquisition", "regulatory"]
    assert conflict.shared_terms == ["acme", "acquisition"]
    assert conflict.first_url == "https://news.example.com/approved"
    assert conflict.second_url == "https://news.example.com/blocked"
    assert "potential coverage conflict" in conflict.note


def test_sentiment_scoring_accounts_for_negation():
    assert news_sentiment._score_text("strong growth") == 1
    assert news_sentiment._score_text("not strong growth") == -1
    assert news_sentiment._score_text("not weak; shares rise") == 1
    assert news_sentiment._score_text("not only beats estimates") == 1
    assert news_sentiment._score_text("company shares trade today") == 0


def test_sentiment_scoring_uses_financial_context_and_mixed_evidence():
    assert news_sentiment._sentiment_label(news_sentiment._score_text("record revenue growth")) == "positive"
    assert news_sentiment._sentiment_label(news_sentiment._score_text("record losses")) == "negative"
    assert news_sentiment._sentiment_label(news_sentiment._score_text("costs decline")) == "positive"
    assert news_sentiment._sentiment_label(news_sentiment._score_text("revenue rises; debt increases")) == "neutral"
    assert news_sentiment._sentiment_label(
        news_sentiment._score_text("strong growth, but growth concerns weigh on earnings")
    ) == "negative"


def test_sentiment_labels_apply_the_neutral_band_and_missing_data():
    assert news_sentiment._sentiment_label(None) == "insufficient_data"
    assert news_sentiment._sentiment_label(0) == "neutral"
    assert news_sentiment._sentiment_label(0.149) == "neutral"
    assert news_sentiment._sentiment_label(0.15) == "positive"
    assert news_sentiment._sentiment_label(-0.15) == "negative"


def test_news_sentiment_endpoint_requires_authentication():
    response = client.post("/api/research/news", json={"ticker": "EXMP"})

    assert response.status_code == 401


def test_news_sentiment_endpoint_returns_the_requested_analysis(monkeypatch):
    monkeypatch.setitem(app.dependency_overrides, main.current_user, lambda: object())
    calls = []
    expected_result = NewsSentimentResponse(
        ticker="RELIANCE.NS",
        market="NSE",
        articles=[],
        article_count=0,
        sentiment="insufficient_data",
        sentiment_score=None,
        positive_count=0,
        neutral_count=0,
        negative_count=0,
        methodology="Rule-based test result.",
        data_gaps=[],
        source={
            "provider": "Yahoo Finance via yfinance",
            "url": "https://finance.yahoo.com/quote/RELIANCE.NS/news/",
            "retrieved_at": "2026-12-01T10:00:00Z",
        },
    )

    def fake_analysis(ticker, market, limit):
        calls.append((ticker, market, limit))
        return expected_result

    monkeypatch.setattr(main, "run_news_sentiment_analysis", fake_analysis)

    response = client.post(
        "/api/research/news",
        json={"ticker": "reliance", "market": "NSE", "limit": 5},
    )

    assert response.status_code == 200
    assert response.json()["ticker"] == "RELIANCE.NS"
    assert response.json()["sentiment"] == "insufficient_data"
    assert calls == [("RELIANCE", "NSE", 5)]


def test_news_sentiment_endpoint_validates_article_limit(monkeypatch):
    monkeypatch.setitem(app.dependency_overrides, main.current_user, lambda: object())
    response = client.post(
        "/api/research/news",
        json={"ticker": "EXMP", "market": "US", "limit": 31},
    )

    assert response.status_code == 422
