import html
import re
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlsplit

import yfinance as yf

from .market_data import (
    ALLOWED_MARKETS,
    DATA_PROVIDER,
    YFinanceError,
    _call_provider,
    normalize_ticker,
)
from .data_cache import cached
from .schemas import (
    ConflictingReportCandidate,
    DataSourceInfo,
    NewsArticle,
    NewsEventType,
    NewsSentimentResponse,
    SentimentLabel,
)

POSITIVE_TERMS = {
    "beat",
    "beats",
    "beating",
    "bullish",
    "approved",
    "approval",
    "cleared",
    "exceed",
    "exceeds",
    "exceeded",
    "gain",
    "gains",
    "growth",
    "improve",
    "improved",
    "outperform",
    "profit",
    "profitable",
    "rise",
    "rises",
    "rising",
    "raise",
    "raises",
    "raised",
    "surge",
    "surged",
    "strong",
    "upgrade",
    "upgraded",
}
NEGATIVE_TERMS = {
    "bankruptcy",
    "bearish",
    "blocked",
    "cancelled",
    "canceled",
    "concern",
    "concerns",
    "decline",
    "declined",
    "drop",
    "dropped",
    "fall",
    "falls",
    "falling",
    "failed",
    "fraud",
    "lawsuit",
    "loss",
    "losses",
    "miss",
    "missed",
    "misses",
    "negative",
    "probe",
    "rejected",
    "denied",
    "recession",
    "risk",
    "risks",
    "slump",
    "sold",
    "selling",
    "sell",
    "struggle",
    "struggles",
    "weak",
    "warning",
    "downgrade",
    "downgraded",
    "underperform",
    "weigh",
    "weighing",
    "worsen",
    "worsened",
    "worse",
}
NEGATIONS = {"cannot", "hardly", "never", "no", "not", "without"}
UPWARD_MOVEMENT_TERMS = {
    "increase",
    "increases",
    "increased",
    "increasing",
    "grow",
    "grows",
    "grew",
    "surge",
    "surges",
    "surged",
    "surging",
    "rising",
    "rise",
    "rises",
    "growth",
}
DOWNWARD_MOVEMENT_TERMS = {
    "decrease",
    "decreases",
    "decreased",
    "decreasing",
    "decline",
    "declines",
    "declined",
    "declining",
    "fall",
    "falls",
    "fell",
    "falling",
    "drop",
    "drops",
    "dropped",
}
ADVERSE_CHANGE_TARGETS = {
    "debt",
    "debts",
    "cost",
    "costs",
    "expense",
    "expenses",
    "risk",
    "risks",
    "loss",
    "losses",
    "inflation",
}
BENEFICIAL_CHANGE_TARGETS = {
    "earnings",
    "guidance",
    "income",
    "margin",
    "margins",
    "profit",
    "profits",
    "revenue",
    "sales",
}
CUT_TERMS = {"cut", "cuts", "cutting"}
SENTIMENT_THRESHOLD = 0.15
WORD_PATTERN = re.compile(r"[a-z]+")
HTML_TAG_PATTERN = re.compile(r"<[^>]*>")
SENTENCE_BOUNDARY_PATTERN = re.compile(r"[\n.!?;:,]+|\b(?:but|however|although|yet)\b")
EVENT_PATTERNS: dict[NewsEventType, re.Pattern[str]] = {
    "earnings": re.compile(
        r"\b(?:earnings|quarterly results|financial results|eps|per.share|"
        r"guidance|profit warning)\b",
        re.IGNORECASE,
    ),
    "acquisition": re.compile(
        r"\b(?:acquir\w*|acquisition|merg\w*|takeover|buyout)\b",
        re.IGNORECASE,
    ),
    "regulatory": re.compile(
        r"\b(?:regulator\w*|regulatory|sec|ftc|antitrust|investigat\w*|probe|"
        r"lawsuit|court|settlement|fine[ds]?|compliance|approved|approval|"
        r"cleared|blocked|rejected|denied)\b",
        re.IGNORECASE,
    ),
}
INVESTOR_RELEVANCE: dict[NewsEventType, str] = {
    "earnings": (
        "Earnings can show changes in revenue, profitability, and company outlook; "
        "compare reported figures with prior periods and official guidance."
    ),
    "acquisition": (
        "An acquisition may change growth prospects, financing needs, integration costs, "
        "and regulatory exposure; terms and completion status matter."
    ),
    "regulatory": (
        "Regulatory developments may affect permitted operations, compliance costs, or "
        "legal exposure; verify status in primary filings or regulator notices."
    ),
    "other": "No specific event category was detected; review the linked source directly.",
}
UNCERTAINTY_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("reportedly", re.compile(r"\breportedly\b", re.IGNORECASE)),
    ("alleged", re.compile(r"\balleg(?:ed|edly)\b", re.IGNORECASE)),
    ("unconfirmed", re.compile(r"\bunconfirmed\b", re.IGNORECASE)),
    ("rumor", re.compile(r"\brumou?rs?\b", re.IGNORECASE)),
    ("according to sources", re.compile(r"\baccording to (?:unnamed )?sources\b", re.IGNORECASE)),
    ("sources say", re.compile(r"\bsources say\b", re.IGNORECASE)),
    ("may", re.compile(r"\bmay\b", re.IGNORECASE)),
    ("might", re.compile(r"\bmight\b", re.IGNORECASE)),
    ("could", re.compile(r"\bcould\b", re.IGNORECASE)),
    ("possibly", re.compile(r"\bpossibly\b", re.IGNORECASE)),
    ("potentially", re.compile(r"\bpotentially\b", re.IGNORECASE)),
    ("expected", re.compile(r"\bexpected\b", re.IGNORECASE)),
    ("plans to", re.compile(r"\bplans? to\b", re.IGNORECASE)),
    ("considering", re.compile(r"\bconsidering\b", re.IGNORECASE)),
    ("proposed", re.compile(r"\bproposed\b", re.IGNORECASE)),
)
CONFLICT_STOP_WORDS = {
    "after",
    "amid",
    "announces",
    "announced",
    "company",
    "corp",
    "inc",
    "limited",
    "market",
    "shares",
    "stock",
    "the",
    "with",
}


def _clean_text(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = html.unescape(HTML_TAG_PATTERN.sub(" ", value)).strip()
    return cleaned or None


def _external_url(value: Any) -> str | None:
    if isinstance(value, dict):
        value = value.get("url")
    if not isinstance(value, str):
        return None
    url = value.strip()
    try:
        parsed_url = urlsplit(url)
    except ValueError:
        return None
    if parsed_url.scheme.lower() not in {"http", "https"} or not parsed_url.netloc:
        return None
    return url


def _published_at(content: dict[str, Any]) -> datetime | None:
    value = content.get("pubDate") or content.get("publishedAt") or content.get("providerPublishTime")
    try:
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return datetime.fromtimestamp(value, tz=timezone.utc)
        if isinstance(value, str):
            published_at = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if published_at.tzinfo is None:
                published_at = published_at.replace(tzinfo=timezone.utc)
            return published_at.astimezone(timezone.utc)
    except (OSError, OverflowError, TypeError, ValueError):
        return None
    return None


def _article_fields(raw_article: Any) -> tuple[str | None, str | None, str | None, str | None, datetime | None]:
    if not isinstance(raw_article, dict):
        return None, None, None, None, None
    content = raw_article.get("content")
    if not isinstance(content, dict):
        content = raw_article

    title = _clean_text(content.get("title") or content.get("headline"))
    summary = _clean_text(content.get("summary") or content.get("description"))
    url = (
        _external_url(content.get("canonicalUrl"))
        or _external_url(content.get("clickThroughUrl"))
        or _external_url(content.get("link"))
        or _external_url(raw_article.get("link"))
        or _external_url(content.get("url"))
    )
    provider = content.get("provider") or content.get("publisher") or raw_article.get("publisher")
    if isinstance(provider, dict):
        provider = provider.get("displayName") or provider.get("name")
    publisher = _clean_text(provider)
    return title, summary, url, publisher, _published_at(content)


def _article_matches_ticker(raw_article: Any, ticker: str, market: str) -> bool:
    if market == "US":
        return True
    if not isinstance(raw_article, dict):
        return False
    content = raw_article.get("content")
    if not isinstance(content, dict):
        content = raw_article
    related_tickers = content.get("relatedTickers") or raw_article.get("relatedTickers")
    if not isinstance(related_tickers, list):
        return False
    target_tickers = {ticker.upper(), ticker.rsplit(".", 1)[0].upper()}
    return any(
        isinstance(related_ticker, str) and related_ticker.upper() in target_tickers
        for related_ticker in related_tickers
    )


def _term_polarity(tokens: list[str], index: int) -> int:
    term = tokens[index]
    context = set(tokens[max(0, index - 2):index] + tokens[index + 1:index + 4])
    if term == "growth" and context & {"concern", "concerns", "risk", "risks", "warning"}:
        return -1
    if term == "record":
        if context & BENEFICIAL_CHANGE_TARGETS:
            return 1
        if context & {"debt", "loss", "losses", "layoffs"}:
            return -1
        return 0
    if term in CUT_TERMS:
        return 1 if context & ADVERSE_CHANGE_TARGETS else -1
    if term in UPWARD_MOVEMENT_TERMS:
        if context & ADVERSE_CHANGE_TARGETS:
            return -1
        if context & BENEFICIAL_CHANGE_TARGETS:
            return 1
        return 0 if term in {"increase", "increases", "increased", "increasing"} else 1
    if term in DOWNWARD_MOVEMENT_TERMS:
        if context & ADVERSE_CHANGE_TARGETS:
            return 1
        if context & BENEFICIAL_CHANGE_TARGETS:
            return -1
        return -1
    if term in POSITIVE_TERMS:
        return 1
    if term in NEGATIVE_TERMS:
        return -1
    return 0


def _score_text(text: str) -> float:
    scored_terms = 0
    score = 0
    for sentence in SENTENCE_BOUNDARY_PATTERN.split(text.casefold()):
        tokens = WORD_PATTERN.findall(sentence)
        negated_until = -1
        for index, token in enumerate(tokens):
            if token in NEGATIONS:
                if token == "not" and tokens[index + 1:index + 2] == ["only"]:
                    continue
                negated_until = index + 3
                continue
            polarity = _term_polarity(tokens, index)
            if polarity:
                score += -polarity if index <= negated_until else polarity
                scored_terms += 1
    return score / scored_terms if scored_terms else 0.0


def _sentiment_label(score: float | None) -> SentimentLabel:
    if score is None:
        return "insufficient_data"
    if score >= SENTIMENT_THRESHOLD:
        return "positive"
    if score <= -SENTIMENT_THRESHOLD:
        return "negative"
    return "neutral"


def _event_types(text: str) -> list[NewsEventType]:
    matches = [
        event_type
        for event_type, pattern in EVENT_PATTERNS.items()
        if pattern.search(text)
    ]
    return matches or ["other"]


def _uncertainty_indicators(text: str) -> list[str]:
    return [
        indicator
        for indicator, pattern in UNCERTAINTY_PATTERNS
        if pattern.search(text)
    ]


def _investor_relevance(event_types: list[NewsEventType]) -> str:
    return " ".join(
        INVESTOR_RELEVANCE[event_type]
        for event_type in event_types
        if event_type != "other"
    ) or INVESTOR_RELEVANCE["other"]


def _conflict_terms(title: str, ticker: str) -> set[str]:
    terms = set(WORD_PATTERN.findall(title.casefold()))
    ticker_terms = set(WORD_PATTERN.findall(ticker.casefold()))
    sentiment_terms = POSITIVE_TERMS | NEGATIVE_TERMS | UPWARD_MOVEMENT_TERMS | DOWNWARD_MOVEMENT_TERMS
    return terms - CONFLICT_STOP_WORDS - sentiment_terms - ticker_terms


def _find_conflicting_reports(
    articles: list[NewsArticle],
    ticker: str,
) -> list[ConflictingReportCandidate]:
    conflicts: list[ConflictingReportCandidate] = []
    for first_index, first in enumerate(articles):
        for second in articles[first_index + 1:]:
            shared_events = sorted((set(first.event_types) & set(second.event_types)) - {"other"})
            if not shared_events or {first.sentiment, second.sentiment} != {"positive", "negative"}:
                continue
            shared_terms = sorted(
                _conflict_terms(first.title, ticker) & _conflict_terms(second.title, ticker)
            )
            if len(shared_terms) < 2:
                continue
            conflicts.append(
                ConflictingReportCandidate(
                    first_title=first.title,
                    first_url=first.url,
                    first_published_at=first.published_at,
                    second_title=second.title,
                    second_url=second.url,
                    second_published_at=second.published_at,
                    event_types=shared_events,
                    shared_terms=shared_terms,
                    note=(
                        "These headlines share event and topic terms but have opposite "
                        "rule-based sentiment. This is a potential coverage conflict, "
                        "not confirmation that the reported facts contradict; compare "
                        "dates and verify original sources."
                    ),
                )
            )
    return conflicts


@cached("news")
def run_news_sentiment_analysis(
    ticker: str,
    market: str = "US",
    limit: int = 10,
) -> NewsSentimentResponse:
    if market not in ALLOWED_MARKETS:
        raise ValueError("Market must be US, NSE, or BSE")
    normalized_ticker = normalize_ticker(ticker, market)
    if not 1 <= limit <= 30:
        raise ValueError("Article limit must be between 1 and 30")

    search_ticker = normalized_ticker
    if market in {"NSE", "BSE"}:
        search_ticker = normalized_ticker.rsplit(".", 1)[0]
    search = _call_provider(
        f"retrieve news for {normalized_ticker}",
        lambda: yf.Search(
            search_ticker,
            max_results=0,
            news_count=limit,
            lists_count=0,
            include_cb=False,
        ),
    )

    articles: list[NewsArticle] = []
    seen_articles: set[str] = set()
    for raw_article in search.news:
        if not _article_matches_ticker(raw_article, normalized_ticker, market):
            continue
        title, summary, url, publisher, published_at = _article_fields(raw_article)
        if not title:
            continue
        deduplication_key = url or title.casefold()
        if deduplication_key in seen_articles:
            continue
        seen_articles.add(deduplication_key)
        article_text = f"{title} {summary or ''}"
        event_types = _event_types(article_text)
        sentiment_score = _score_text(article_text)
        articles.append(
            NewsArticle(
                title=title,
                summary=summary,
                url=url,
                publisher=publisher,
                published_at=published_at,
                sentiment_score=sentiment_score,
                sentiment=_sentiment_label(sentiment_score),
                event_types=event_types,
                investor_relevance=_investor_relevance(event_types),
                uncertainty_indicators=_uncertainty_indicators(article_text),
            )
        )
        if len(articles) == limit:
            break

    sentiment_score = (
        sum(article.sentiment_score for article in articles) / len(articles)
        if articles
        else None
    )
    positive_count = sum(article.sentiment == "positive" for article in articles)
    negative_count = sum(article.sentiment == "negative" for article in articles)
    neutral_count = len(articles) - positive_count - negative_count
    data_gaps = [] if articles else ["Yahoo Finance returned no recent news articles for this ticker."]

    return NewsSentimentResponse(
        ticker=normalized_ticker,
        market=market,
        articles=articles,
        article_count=len(articles),
        sentiment=_sentiment_label(sentiment_score),
        sentiment_score=sentiment_score,
        positive_count=positive_count,
        neutral_count=neutral_count,
        negative_count=negative_count,
        methodology=(
            "Rule-based word-list scoring of each headline and available summary. "
            "Scores range from -1 (negative) to +1 (positive); the overall score is the "
            "unweighted mean of article scores. Scores at or above +0.15 are positive, "
            "at or below -0.15 are negative, and values between them are neutral. "
            "Event types and uncertainty phrases use keyword rules. Potential conflicts "
            "require shared headline terms, a shared event type, and opposite sentiment; "
            "they are not fact-checks. This is a limited text signal, not a "
            "machine-learning model, market forecast, or investment recommendation."
        ),
        conflicting_reports=_find_conflicting_reports(articles, normalized_ticker),
        data_gaps=data_gaps,
        source=DataSourceInfo(
            provider=DATA_PROVIDER,
            url=f"https://finance.yahoo.com/quote/{normalized_ticker}/news/",
            retrieved_at=datetime.now(timezone.utc),
        ),
    )
