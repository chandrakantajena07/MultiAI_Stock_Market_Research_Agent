"""Rule-based consolidated report. Every figure is copied from an agent output or the collected market data;
a figure is left out when its source is missing. No LLM, no recommendation."""

import re
from datetime import date, datetime
from typing import Any

from pydantic import BaseModel

DISCLAIMER = "Informational only, built from the agents' historical data. Not investment advice."
ANALYSES = ("fundamental", "technical", "news", "risk")

FIGURES: dict[str, dict[str, str]] = {  # report label -> attribute path on the agent output
    "fundamental": {
        "company_name": "company_name", "sector": "sector", "industry": "industry", "currency": "currency",
        "market_cap": "metrics.market_cap", "current_price": "metrics.current_price",
        "trailing_pe": "metrics.trailing_pe", "price_to_book": "metrics.price_to_book",
        "revenue_growth_percent": "metrics.revenue_growth_percent",
        "net_income_growth_percent": "metrics.net_income_growth_percent",
        "profit_margin_percent": "metrics.profit_margin_percent",
        "operating_margin_percent": "metrics.operating_margin_percent",
        "return_on_equity_percent": "metrics.return_on_equity_percent",
        "debt_to_equity_percent": "metrics.debt_to_equity_percent", "current_ratio": "metrics.current_ratio",
    },
    "technical": {
        "trend": "trend", "score": "score", "confidence_percent": "confidence_percent",
        "close": "indicators.close", "rsi_14": "indicators.rsi_14", "sma_20": "indicators.sma_20",
        "sma_50": "indicators.sma_50", "sma_200": "indicators.sma_200", "macd": "indicators.macd",
        "volatility_20d_percent": "indicators.volatility_20d_percent",
        "volatility_1y_percent": "indicators.volatility_1y_percent",
    },
    "news": {
        "sentiment": "sentiment", "sentiment_score": "sentiment_score", "article_count": "article_count",
        "positive_count": "positive_count", "neutral_count": "neutral_count", "negative_count": "negative_count",
    },
    "risk": {
        "risk_score": "risk_score", "risk_level": "risk_level", "last_price": "last_price",
        "last_price_date": "last_price_date", "volatility_percent": "volatility.annualized_percent",
        "volatility_window": "volatility.label", "max_drawdown_percent": "max_drawdown.percent",
        "current_drawdown_percent": "max_drawdown.current_percent",
        "annualized_return_percent": "returns_metrics.annualized_return_percent",
        "sharpe": "returns_metrics.sharpe", "var_95_percent": "tail_risk.var_95_percent",
        "cvar_95_percent": "tail_risk.cvar_95_percent", "beta": "benchmark.beta",
        "benchmark": "benchmark.ticker",
    },
}

QUESTION_TOPICS: dict[str, tuple[str, ...]] = {
    "risk": ("risk", "risky", "volatil", "drawdown", "downside", "var", "safe", "loss"),
    "technical": ("trend", "technical", "momentum", "rsi", "moving average", "sma", "chart"),
    "news": ("news", "sentiment", "headline", "media", "press"),
    "fundamental": ("fundamental", "valuation", "pe", "p/e", "earnings", "revenue", "profit", "margin",
                    "growth", "debt", "income", "roe", "sales"),
}
ADVICE_WORDS = ("buy", "sell", "hold", "invest", "should i", "recommend", "target price", "worth buying")


def _get(obj: Any, path: str) -> Any:
    for part in path.split("."):
        if obj is None:
            return None
        obj = getattr(obj, part, None)
    return obj


def _plain(value: Any) -> Any:
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    return value


def figures(agent: str, output: BaseModel | None) -> dict[str, Any]:
    if output is None:
        return {}
    values = {label: _plain(_get(output, path)) for label, path in FIGURES[agent].items()}
    return {label: value for label, value in values.items() if value is not None}


def _fmt(value: float, decimals: int = 1) -> str:
    return f"{value:.{decimals}f}"


# ---------- sentences, each built only from figures that exist ----------

def _risk_sentence(f: dict[str, Any]) -> str | None:
    if "risk_score" not in f:
        return None
    text = f"The risk agent scores it {_fmt(f['risk_score'])} ({f.get('risk_level', 'level unknown')} risk)"
    extra = []
    if "volatility_percent" in f:
        extra.append(f"annualized volatility {_fmt(f['volatility_percent'])}%")
    if "max_drawdown_percent" in f:
        extra.append(f"maximum drawdown {_fmt(f['max_drawdown_percent'])}%")
    return text + (f", with {' and '.join(extra)}." if extra else ".")


def _technical_sentence(f: dict[str, Any]) -> str | None:
    if "trend" not in f:
        return None
    text = f"The technical trend is {f['trend']}"
    if "score" in f:
        text += f" (technical score {_fmt(f['score'])})"
    if "rsi_14" in f:
        text += f", RSI at {_fmt(f['rsi_14'])}"
    return text + "."


def _news_sentence(f: dict[str, Any]) -> str | None:
    if "sentiment" not in f:
        return None
    text = f"News sentiment is {f['sentiment']}"
    if "article_count" in f:
        text += f" across {f['article_count']} article{'s' if f['article_count'] != 1 else ''}"
    return text + "."


def _fundamental_sentence(f: dict[str, Any]) -> str | None:
    parts = []
    if "revenue_growth_percent" in f:
        parts.append(f"revenue growth {_fmt(f['revenue_growth_percent'])}%")
    if "net_income_growth_percent" in f:
        parts.append(f"net income growth {_fmt(f['net_income_growth_percent'])}%")
    if "profit_margin_percent" in f:
        parts.append(f"profit margin {_fmt(f['profit_margin_percent'])}%")
    return f"Fundamentals show {', '.join(parts)}." if parts else None


SENTENCES = {"risk": _risk_sentence, "technical": _technical_sentence, "news": _news_sentence,
             "fundamental": _fundamental_sentence}


def default_overview(ticker: str, market: str, period: str, sections: dict[str, dict[str, Any]]) -> str:
    name = sections["fundamental"]["figures"].get("company_name", ticker)
    lines = [f"{name} ({ticker}, {market}, period {period})."]
    for agent in ("risk", "technical", "news", "fundamental"):
        sentence = SENTENCES[agent](sections[agent]["figures"])
        lines.append(sentence or f"The {agent} analysis is unavailable.")
    return " ".join(lines)


def _mentions(question: str, words: tuple[str, ...]) -> bool:
    lowered = question.lower()
    return any(re.search(rf"\b{re.escape(word)}", lowered) for word in words)


def answer_question(question: str, ticker: str, sections: dict[str, dict[str, Any]]) -> str:
    """One paragraph answering the question from collected figures only, naming what cannot be answered."""
    parts: list[str] = []
    topics = [topic for topic, words in QUESTION_TOPICS.items() if _mentions(question, words)]
    for topic in topics:
        sentence = SENTENCES[topic](sections[topic]["figures"])
        parts.append(sentence or f"The {topic} part of the question cannot be answered because the {topic} "
                                 f"analysis is unavailable.")
    if _mentions(question, ADVICE_WORDS):
        parts.append("Whether to buy, sell or hold cannot be answered here: this report gives no investment advice.")
    if not topics:
        parts.append(f"The question does not map to the risk, technical, news or fundamental figures collected for "
                     f"{ticker}, so it cannot be answered directly.")
        for agent in ("risk", "technical", "news", "fundamental"):
            sentence = SENTENCES[agent](sections[agent]["figures"])
            if sentence:
                parts.append(sentence)
    return f"On \"{question}\": " + " ".join(parts)


def build_report(
    *,
    ticker: str,
    market: str,
    period: str,
    question: str | None,
    results: dict[str, BaseModel | None],
    statuses: dict[str, str],
    errors: dict[str, str],
    conflicts: list[dict[str, Any]],
    market_data: BaseModel | None,
) -> dict[str, Any]:
    """Plan notes and cross-check tolerances stay on the workflow snapshot: they hold supervisor constants, and the
    report carries only figures copied from agents or collected market data."""
    sections: dict[str, dict[str, Any]] = {}
    for agent in ANALYSES:
        output = results.get(agent)
        sections[agent] = {
            "source": agent,
            "status": statuses.get(agent, "pending"),
            "figures": figures(agent, output),
            "data_gaps": list(getattr(output, "data_gaps", None) or []),
        }
    risk = results.get("risk")
    if risk is not None:
        sections["risk"]["data_gaps"] = [item.description for item in risk.missing_or_outdated]
    prices = getattr(market_data, "prices", None) or []
    sections["market_data"] = {
        "source": "collect",
        "status": "success" if prices else "unavailable",
        "figures": {"first_date": _plain(prices[0].date), "last_date": _plain(prices[-1].date),
                    "last_close": prices[-1].close} if prices else {},
        "data_gaps": [],
    }
    agent_issues = [
        {"agent": agent, "status": statuses.get(agent), "error": errors.get(agent)}
        for agent in ANALYSES if statuses.get(agent) in ("failed", "skipped", "partial")
    ]
    overview = (answer_question(question, ticker, sections) if question
                else default_overview(ticker, market, period, sections))
    return {
        "status": "generated",
        "generated": True,
        "ticker": ticker,
        "market": market,
        "period": period,
        "question": question,
        "overview": overview,
        "sections": sections,
        "conflicts": conflicts,
        "data_gaps": {agent: section["data_gaps"] for agent, section in sections.items() if section["data_gaps"]},
        "agent_issues": agent_issues,
        "disclaimer": DISCLAIMER,
    }
