"""Risk Analysis Agent: computed metrics + rule-based checks, with an optional LLM for wording only."""

import json
import logging
import re
from datetime import date, datetime, timezone
from statistics import median
from typing import Any, Protocol

import pandas as pd
from pydantic import BaseModel

from app.schemas import OHLCVBar

from .metrics import InsufficientDataError, annualized_volatility, max_drawdown
from .schemas import (
    DrawdownMetric,
    LLMNarrative,
    RiskInput,
    RiskItem,
    RiskLevel,
    RiskOutput,
    Scenario,
    VolatilityMetric,
)


logger = logging.getLogger(__name__)

MAX_LLM_RETRIES = 2
NEWS_STALE_DAYS = 30
PRICE_STALE_DAYS = 5
HIGH_VOLATILITY_PERCENT = 40.0
ELEVATED_VOLATILITY_PERCENT = 30.0
DRAWDOWN_ALERT_PERCENT = 30.0
SEVERE_DRAWDOWN_PERCENT = 50.0
HIGH_DEBT_TO_EQUITY_PERCENT = 200.0
ELEVATED_DEBT_TO_EQUITY_PERCENT = 100.0
MARGIN_DROP_ALERT_PP = 1.0
MARGIN_DROP_SEVERE_PP = 5.0


class RiskLLMClient(Protocol):
    """Any client that returns structured output matching `schema` (a model instance or a dict)."""

    def generate_structured(self, prompt: str, schema: type[BaseModel]) -> BaseModel | dict[str, Any]: ...


# ---------- helpers ----------

def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def _as_of_date(data: RiskInput) -> date:
    return _utc(data.as_of).date()


def _price_bars(data: RiskInput) -> list[OHLCVBar] | None:
    if data.ohlcv:
        return data.ohlcv
    if data.fundamental and data.fundamental.market_data.prices:
        return data.fundamental.market_data.prices
    return None


def _close_series(bars: list[OHLCVBar]) -> pd.Series:
    return pd.Series(
        [bar.close for bar in bars],
        index=pd.to_datetime([bar.date for bar in bars]),
        dtype="float64",
    )


def _net_margins(data: RiskInput) -> list[tuple[str, float]]:
    """Net margin (%) per reported period, newest first."""
    if not data.fundamental:
        return []
    margins = []
    for period in data.fundamental.historical_financials:
        if period.revenue and period.revenue > 0 and period.net_income is not None:
            margins.append((period.period, period.net_income / period.revenue * 100))
    return margins


# ---------- metrics ----------

def _compute_metrics(
    data: RiskInput, missing: list[RiskItem]
) -> tuple[VolatilityMetric | None, DrawdownMetric | None, float | None]:
    bars = _price_bars(data)
    if not bars:
        return None, None, None
    close = _close_series(bars)
    last_close = float(close.sort_index().iloc[-1])
    try:
        vol = annualized_volatility(close)
        dd = max_drawdown(close)
    except InsufficientDataError as exc:
        missing.append(RiskItem(
            description="Price history too short for volatility and drawdown",
            severity="medium",
            evidence=str(exc),
            source="risk",
        ))
        return None, None, last_close
    observations = min(len(close) - 1, 252)
    volatility = VolatilityMetric(annualized_percent=round(vol * 100, 2), window_days=252, observations=observations)
    drawdown = DrawdownMetric(
        percent=round(dd.value * 100, 2),
        peak_date=datetime.combine(dd.peak_date, datetime.min.time()) if dd.peak_date else None,
        trough_date=datetime.combine(dd.trough_date, datetime.min.time()) if dd.trough_date else None,
    )
    return volatility, drawdown, last_close


# ---------- rule-based checks ----------

def _financial_risks(
    data: RiskInput, volatility: VolatilityMetric | None, drawdown: DrawdownMetric | None
) -> list[RiskItem]:
    risks: list[RiskItem] = []
    metrics = data.fundamental.metrics if data.fundamental else None

    if metrics and metrics.debt_to_equity_percent is not None:
        de = metrics.debt_to_equity_percent
        if de > ELEVATED_DEBT_TO_EQUITY_PERCENT:
            risks.append(RiskItem(
                description="High leverage (debt to equity)",
                severity="high" if de > HIGH_DEBT_TO_EQUITY_PERCENT else "medium",
                evidence=f"Debt/equity is {de:.1f}% (alert above {ELEVATED_DEBT_TO_EQUITY_PERCENT:.0f}%)",
                source="fundamental",
            ))

    margins = _net_margins(data)
    if len(margins) >= 2:
        (latest_label, latest), (prior_label, prior) = margins[0], margins[1]
        drop = prior - latest
        if drop > MARGIN_DROP_ALERT_PP:
            risks.append(RiskItem(
                description="Falling profit margins",
                severity="high" if drop > MARGIN_DROP_SEVERE_PP else "medium",
                evidence=f"Net margin fell from {prior:.1f}% ({prior_label}) to {latest:.1f}% ({latest_label})",
                source="fundamental",
            ))

    latest_income = None
    if data.fundamental and data.fundamental.historical_financials:
        latest_income = data.fundamental.historical_financials[0].net_income
    if latest_income is not None and latest_income < 0:
        risks.append(RiskItem(
            description="Negative earnings",
            severity="high",
            evidence=f"Latest net income is {latest_income:,.0f} ({data.fundamental.historical_financials[0].period})",
            source="fundamental",
        ))
    elif metrics and metrics.profit_margin_percent is not None and metrics.profit_margin_percent < 0:
        risks.append(RiskItem(
            description="Negative earnings",
            severity="high",
            evidence=f"Trailing profit margin is {metrics.profit_margin_percent:.1f}%",
            source="fundamental",
        ))

    if volatility and volatility.annualized_percent > ELEVATED_VOLATILITY_PERCENT:
        risks.append(RiskItem(
            description="High price volatility",
            severity="high" if volatility.annualized_percent > HIGH_VOLATILITY_PERCENT else "medium",
            evidence=f"Annualized volatility is {volatility.annualized_percent:.1f}% over {volatility.observations} daily returns",
            source="risk",
        ))

    if drawdown and abs(drawdown.percent) > DRAWDOWN_ALERT_PERCENT:
        peak = drawdown.peak_date.date() if drawdown.peak_date else "?"
        trough = drawdown.trough_date.date() if drawdown.trough_date else "?"
        risks.append(RiskItem(
            description="Large historical drawdown",
            severity="high" if abs(drawdown.percent) > SEVERE_DRAWDOWN_PERCENT else "medium",
            evidence=f"Maximum drawdown {drawdown.percent:.1f}% from {peak} to {trough}",
            source="risk",
        ))
    return risks


def _sector_risks(data: RiskInput) -> list[RiskItem]:
    risks: list[RiskItem] = []
    fundamental = data.fundamental
    if fundamental and fundamental.peer_comparisons:
        peers = [p for p in fundamental.peer_comparisons if p.ticker.upper() != data.ticker.upper()]
        peer_de = [p.debt_to_equity_percent for p in peers if p.debt_to_equity_percent is not None]
        own_de = fundamental.metrics.debt_to_equity_percent
        if peer_de and own_de is not None and own_de > 1.5 * median(peer_de) and median(peer_de) > 0:
            risks.append(RiskItem(
                description="Leverage well above industry peers",
                severity="medium",
                evidence=f"Debt/equity {own_de:.1f}% vs peer median {median(peer_de):.1f}% ({len(peer_de)} peers)",
                source="fundamental",
            ))
        peer_margin = [p.profit_margin_percent for p in peers if p.profit_margin_percent is not None]
        own_margin = fundamental.metrics.profit_margin_percent
        if peer_margin and own_margin is not None and own_margin < median(peer_margin) - 5:
            risks.append(RiskItem(
                description="Profit margin below industry peers",
                severity="medium",
                evidence=f"Profit margin {own_margin:.1f}% vs peer median {median(peer_margin):.1f}% ({len(peer_margin)} peers)",
                source="fundamental",
            ))
    if data.news:
        for article in data.news.articles:
            if "regulatory" in article.event_types:
                risks.append(RiskItem(
                    description="Regulatory event reported in news",
                    severity="medium",
                    evidence=f"{article.title} ({article.publisher or 'unknown publisher'}, {article.url or 'no link'})",
                    source="news",
                ))
    return risks


def _detect_conflicts(data: RiskInput, financial_risks: list[RiskItem]) -> list[RiskItem]:
    conflicts: list[RiskItem] = []
    trend = data.technical.trend if data.technical else None
    profitability_flags = [r for r in financial_risks if r.description in {"Falling profit margins", "Negative earnings"}]
    growth = data.fundamental.metrics.net_income_growth_percent if data.fundamental else None

    if trend == "upward" and (profitability_flags or (growth is not None and growth < 0)):
        evidence = "; ".join(r.evidence for r in profitability_flags)
        if growth is not None and growth < 0:
            evidence = f"{evidence}; net income growth {growth:.1f}%".lstrip("; ")
        conflicts.append(RiskItem(
            description="Technical trend is bullish while fundamentals show declining profitability",
            severity="high",
            evidence=f"Technical trend: upward. Fundamental: {evidence}",
            source="technical vs fundamental",
        ))

    sentiment = data.news.sentiment if data.news else None
    if sentiment == "positive" and trend == "downward":
        conflicts.append(RiskItem(
            description="News sentiment is positive while the technical trend is bearish",
            severity="medium",
            evidence=f"News sentiment positive (score {data.news.sentiment_score}); technical trend downward",
            source="news vs technical",
        ))
    elif sentiment == "negative" and trend == "upward":
        conflicts.append(RiskItem(
            description="News sentiment is negative while the technical trend is bullish",
            severity="medium",
            evidence=f"News sentiment negative (score {data.news.sentiment_score}); technical trend upward",
            source="news vs technical",
        ))

    if data.news:
        for report in data.news.conflicting_reports:
            conflicts.append(RiskItem(
                description="News sources report the same event differently",
                severity="low",
                evidence=f"'{report.first_title}' vs '{report.second_title}': {report.note}",
                source="news",
            ))
    return conflicts


def _missing_or_outdated(data: RiskInput) -> list[RiskItem]:
    items: list[RiskItem] = []
    today = _as_of_date(data)

    for name in ("fundamental", "technical", "news"):
        if getattr(data, name) is None:
            items.append(RiskItem(
                description=f"{name.capitalize()} analysis not available",
                severity="medium",
                evidence=f"No {name} agent output was provided",
                source=name,
            ))

    bars = _price_bars(data)
    if not bars:
        items.append(RiskItem(description="Price data not available", severity="high",
                              evidence="No OHLCV data was provided", source="market_data"))
    else:
        last = max(bar.date for bar in bars)
        age = (today - last).days
        if age > PRICE_STALE_DAYS:
            items.append(RiskItem(
                description="Price data is outdated",
                severity="medium",
                evidence=f"Latest price bar is {last} ({age} days before {today}; limit {PRICE_STALE_DAYS})",
                source="market_data",
            ))

    if data.fundamental:
        metrics = data.fundamental.metrics
        for field in ("debt_to_equity_percent", "profit_margin_percent", "net_income_growth_percent"):
            if getattr(metrics, field) is None:
                items.append(RiskItem(description=f"Fundamental field missing: {field}", severity="low",
                                      evidence=f"{field} is null", source="fundamental"))
        if not data.fundamental.sector:
            items.append(RiskItem(description="Sector unknown", severity="low",
                                  evidence="sector is null; sector risks may be incomplete", source="fundamental"))

    if data.news:
        dated = [_utc(a.published_at) for a in data.news.articles if a.published_at]
        if not data.news.articles:
            items.append(RiskItem(description="No news articles found", severity="medium",
                                  evidence="News agent returned 0 articles", source="news"))
        elif not dated:
            items.append(RiskItem(description="News articles have no publish dates", severity="low",
                                  evidence=f"{len(data.news.articles)} articles without published_at", source="news"))
        else:
            newest = max(dated).date()
            age = (today - newest).days
            if age > NEWS_STALE_DAYS:
                items.append(RiskItem(
                    description="News is outdated",
                    severity="medium",
                    evidence=f"Newest article is from {newest} ({age} days before {today}; limit {NEWS_STALE_DAYS})",
                    source="news",
                ))

    for name in ("fundamental", "technical", "news"):
        output = getattr(data, name)
        for gap in (output.data_gaps if output else []):
            items.append(RiskItem(description="Data gap reported by agent", severity="low", evidence=gap, source=name))
    return items


# ---------- scenarios, limitations, level ----------

def _rule_scenarios(last_close: float | None, volatility: VolatilityMetric | None,
                    drawdown: DrawdownMetric | None) -> list[Scenario]:
    if last_close is None or volatility is None:
        note = "Not enough price history to size this scenario."
        return [Scenario(name=n, description=note) for n in ("bull", "base", "bear")]
    v = volatility.annualized_percent / 100
    bear = f"Price falls one annualized standard deviation ({volatility.annualized_percent:.1f}%) to about {last_close * (1 - v):.2f}."
    if drawdown and drawdown.percent < 0:
        bear += f" A repeat of the historical maximum drawdown ({drawdown.percent:.1f}%) would mean about {last_close * (1 + drawdown.percent / 100):.2f}."
    return [
        Scenario(name="bull", description=f"Price rises one annualized standard deviation ({volatility.annualized_percent:.1f}%) to about {last_close * (1 + v):.2f}."),
        Scenario(name="base", description=f"Price stays near the last close of {last_close:.2f}; the listed risks persist."),
        Scenario(name="bear", description=bear),
    ]


def _rule_limitations(missing: list[RiskItem], used_fallback_prices: bool) -> list[str]:
    notes = [
        "Volatility and drawdown are calculated from historical prices and do not predict future moves.",
        "Scenarios are one-standard-deviation ranges from historical volatility, not forecasts.",
    ]
    if missing:
        notes.append(f"{len(missing)} input(s) are missing or outdated; conclusions are less reliable.")
    if used_fallback_prices:
        notes.append("OHLCV input was absent; prices were taken from the fundamental agent's market data.")
    return notes


def _risk_level(items: list[RiskItem], conflicts: list[RiskItem]) -> RiskLevel:
    if any(i.severity == "high" for i in items):
        return "high"
    if any(i.severity == "medium" for i in items) or conflicts:
        return "medium"
    return "low"


# ---------- LLM narrative ----------

_NUMBER = re.compile(r"-?\d+(?:,\d{3})*(?:\.\d+)?")


def _numbers(text: str) -> set[str]:
    return {n.replace(",", "").lstrip("-") for n in _NUMBER.findall(text)}


def _allowed_numbers(facts_text: str) -> set[str]:
    """Numbers in the facts, plus their 0/1/2-decimal roundings (so 34.567 allows 34.57, 34.6, 35)."""
    allowed: set[str] = set()
    for n in _numbers(facts_text):
        value = float(n)
        allowed.update({n, f"{value:.0f}", f"{value:.1f}", f"{value:.2f}"})
    return allowed


def _validate_narrative(raw: BaseModel | dict[str, Any], facts_text: str) -> LLMNarrative:
    narrative = LLMNarrative.model_validate(raw.model_dump() if isinstance(raw, BaseModel) else raw)
    if sorted(s.name for s in narrative.scenarios) != ["base", "bear", "bull"]:
        raise ValueError("LLM must return exactly one bull, base and bear scenario")
    allowed = _allowed_numbers(facts_text)
    produced = _numbers(" ".join(s.description for s in narrative.scenarios) + " " + narrative.limitations_summary)
    invented = {n for n in produced if n not in allowed and len(n.replace(".", "")) > 1}
    if invented:
        raise ValueError(f"LLM output contains numbers not present in the facts: {sorted(invented)}")
    return narrative.model_copy(update={"scenarios": [s.model_copy(update={"basis": "llm"}) for s in narrative.scenarios]})


def _build_prompt(facts_text: str) -> str:
    return (
        "You are the risk analysis writer for a stock research report. Using ONLY the facts below, "
        "write a bull, base and bear scenario (one short paragraph each) and a limitations summary "
        "explaining uncertainty. Do not introduce any number, date, event or source that is not in the facts. "
        "If facts are missing, say so instead of guessing. Report conflicts between agents; do not resolve them.\n\n"
        f"FACTS (JSON):\n{facts_text}"
    )


def _generate_narrative(client: RiskLLMClient, facts: dict[str, Any]) -> tuple[LLMNarrative | None, str | None]:
    facts_text = json.dumps(facts, default=str, indent=2)
    prompt = _build_prompt(facts_text)
    last_error: str | None = None
    for attempt in range(1 + MAX_LLM_RETRIES):
        try:
            return _validate_narrative(client.generate_structured(prompt, LLMNarrative), facts_text), None
        except Exception as exc:  # noqa: BLE001 - any client or validation failure falls back
            last_error = f"attempt {attempt + 1}: {type(exc).__name__}: {exc}"
            logger.warning("Risk LLM narrative failed (%s)", last_error)
    return None, last_error


# ---------- entry point ----------

def run_risk_agent(data: RiskInput, llm_client: RiskLLMClient | None = None) -> RiskOutput:
    missing = _missing_or_outdated(data)
    volatility, drawdown, last_close = _compute_metrics(data, missing)
    financial = _financial_risks(data, volatility, drawdown)
    sector = _sector_risks(data)
    conflicts = _detect_conflicts(data, financial)
    scenarios = _rule_scenarios(last_close, volatility, drawdown)
    limitations = _rule_limitations(missing, used_fallback_prices=not data.ohlcv and _price_bars(data) is not None)
    level = _risk_level(financial + sector + conflicts, conflicts)
    status = "complete"

    if llm_client is not None:
        facts = {
            "ticker": data.ticker,
            "as_of": _utc(data.as_of).isoformat(),
            "last_close": round(last_close, 2) if last_close is not None else None,
            "volatility": volatility.model_dump() if volatility else None,
            "max_drawdown": drawdown.model_dump() if drawdown else None,
            "risk_level": level,
            "financial_risks": [r.model_dump() for r in financial],
            "sector_risks": [r.model_dump() for r in sector],
            "conflicts": [r.model_dump() for r in conflicts],
            "missing_or_outdated": [r.model_dump() for r in missing],
            "rule_based_scenarios": [s.model_dump() for s in scenarios],
            "limitations": limitations,
        }
        narrative, error = _generate_narrative(llm_client, facts)
        if narrative:
            scenarios = narrative.scenarios
            limitations = [*limitations, narrative.limitations_summary]
        else:
            status = "partial"
            limitations = [*limitations, f"AI narrative unavailable after {1 + MAX_LLM_RETRIES} attempts ({error}); scenarios are rule-based."]
    else:
        limitations = [*limitations, "No LLM configured; scenarios are rule-based."]

    return RiskOutput(
        ticker=data.ticker,
        volatility=volatility,
        max_drawdown=drawdown,
        financial_risks=financial,
        sector_risks=sector,
        conflicts=conflicts,
        missing_or_outdated=missing,
        scenarios=scenarios,
        limitations=limitations,
        risk_level=level,
        status=status,
    )
