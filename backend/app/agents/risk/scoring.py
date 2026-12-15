"""Agent stance matrix, cross-agent conflicts and the composite 0-100 risk score. Deterministic rules only."""

from .config import RiskSettings
from .schemas import AgentStance, AgentStances, RiskInput, RiskItem, RiskLevel, ScoreComponent


SEVERITY_POINTS = {"high": 40.0, "medium": 20.0, "low": 10.0}
DATA_GAP_POINTS = {"high": 30.0, "medium": 15.0, "low": 5.0}
NEWS_SCORES = {"negative": 80.0, "neutral": 40.0, "positive": 20.0, "insufficient_data": 50.0}
UNKNOWN_SCORE = 50.0


# ---------- stances ----------

def fundamental_stance(data: RiskInput, financial_risks: list[RiskItem]) -> AgentStance:
    if data.fundamental is None:
        return AgentStance(agent="fundamental", stance="unavailable", reasons=["No fundamental output"])
    metrics = data.fundamental.metrics
    points = 0
    reasons: list[str] = []
    if metrics.net_income_growth_percent is not None:
        if metrics.net_income_growth_percent > 0:
            points += 1
            reasons.append(f"Net income growth {metrics.net_income_growth_percent:.1f}%")
        elif metrics.net_income_growth_percent < 0:
            points -= 1
            reasons.append(f"Net income growth {metrics.net_income_growth_percent:.1f}%")
    if metrics.revenue_growth_percent is not None:
        if metrics.revenue_growth_percent > 0:
            points += 1
        elif metrics.revenue_growth_percent < 0:
            points -= 1
        reasons.append(f"Revenue growth {metrics.revenue_growth_percent:.1f}%")
    for risk in financial_risks:
        if risk.source == "fundamental":
            points -= 2 if risk.severity == "high" else 1
            reasons.append(risk.evidence)
    stance = "bullish" if points >= 1 else "bearish" if points <= -1 else "neutral"
    return AgentStance(agent="fundamental", stance=stance, reasons=reasons or ["No decisive fundamental signal"])


def technical_stance(data: RiskInput) -> AgentStance:
    if data.technical is None:
        return AgentStance(agent="technical", stance="unavailable", reasons=["No technical output"])
    stance = {"upward": "bullish", "downward": "bearish"}.get(data.technical.trend, "neutral")
    reasons = [f"Trend: {data.technical.trend}"]
    if data.technical.score is not None:
        reasons.append(f"Technical score {data.technical.score:.1f}")
    return AgentStance(agent="technical", stance=stance, reasons=reasons)


def news_stance(data: RiskInput) -> AgentStance:
    if data.news is None or data.news.sentiment == "insufficient_data":
        return AgentStance(agent="news", stance="unavailable", reasons=["No usable news sentiment"])
    stance = {"positive": "bullish", "negative": "bearish"}.get(data.news.sentiment, "neutral")
    score = data.news.sentiment_score
    reasons = [f"Sentiment {data.news.sentiment}" + (f" (score {score:.2f})" if score is not None else ""),
               f"{data.news.article_count} articles"]
    return AgentStance(agent="news", stance=stance, reasons=reasons)


def agent_stances(data: RiskInput, financial_risks: list[RiskItem]) -> AgentStances:
    return AgentStances(
        fundamental=fundamental_stance(data, financial_risks),
        technical=technical_stance(data),
        news=news_stance(data),
    )


def stance_conflicts(stances: AgentStances) -> list[RiskItem]:
    """Flag every pair of agents where one is bullish and the other bearish. Disagreement is reported, not resolved."""
    conflicts: list[RiskItem] = []
    pairs = [("technical", "fundamental"), ("news", "technical"), ("news", "fundamental")]
    for first, second in pairs:
        a: AgentStance = getattr(stances, first)
        b: AgentStance = getattr(stances, second)
        if {a.stance, b.stance} != {"bullish", "bearish"}:
            continue
        conflicts.append(RiskItem(
            description=f"{first.capitalize()} view is {a.stance} while {second} view is {b.stance}",
            severity="high" if {first, second} == {"technical", "fundamental"} else "medium",
            evidence=f"{first.capitalize()}: {'; '.join(a.reasons)}. {second.capitalize()}: {'; '.join(b.reasons)}.",
            source=f"{first} vs {second}",
        ))
    return conflicts


# ---------- composite score ----------

def _scale(value: float, low: float, high: float) -> float:
    return max(0.0, min(100.0, (value - low) / (high - low) * 100))


def composite_score(
    *,
    volatility_percent: float | None,
    max_drawdown_percent: float | None,
    cvar_95_percent: float | None,
    data: RiskInput,
    financial_risks: list[RiskItem],
    sector_risks: list[RiskItem],
    missing: list[RiskItem],
    settings: RiskSettings,
) -> tuple[float, list[ScoreComponent]]:
    raw: dict[str, tuple[float, str]] = {}

    raw["volatility"] = (
        (_scale(volatility_percent, 10, 60), f"Annualized volatility {volatility_percent:.1f}% (10% scores 0, 60% scores 100)")
        if volatility_percent is not None else (UNKNOWN_SCORE, "Volatility unavailable; neutral 50 used")
    )
    raw["drawdown"] = (
        (_scale(abs(max_drawdown_percent), 0, 60), f"Maximum drawdown {max_drawdown_percent:.1f}% (0% scores 0, -60% scores 100)")
        if max_drawdown_percent is not None else (UNKNOWN_SCORE, "Drawdown unavailable; neutral 50 used")
    )
    raw["tail_risk"] = (
        (_scale(cvar_95_percent, 1, 6), f"1-day CVaR 95% {cvar_95_percent:.2f}% (1% scores 0, 6% scores 100)")
        if cvar_95_percent is not None else (UNKNOWN_SCORE, "Tail risk unavailable; neutral 50 used")
    )
    if data.fundamental is None:
        raw["fundamental"] = (UNKNOWN_SCORE, "Fundamental output unavailable; neutral 50 used")
    else:
        flagged = [r for r in financial_risks + sector_risks if r.source == "fundamental"]
        points = min(100.0, sum(SEVERITY_POINTS[r.severity] for r in flagged))
        raw["fundamental"] = (points, f"{len(flagged)} fundamental risk flag(s): high 40, medium 20, low 10 points each")
    if data.news is None:
        raw["news"] = (UNKNOWN_SCORE, "News output unavailable; neutral 50 used")
    else:
        raw["news"] = (NEWS_SCORES[data.news.sentiment], f"News sentiment {data.news.sentiment}")
    gap_points = min(100.0, sum(DATA_GAP_POINTS[m.severity] for m in missing))
    raw["data_quality"] = (gap_points, f"{len(missing)} missing or outdated input(s): high 30, medium 15, low 5 points each")

    weights = settings.score_weights
    total_weight = sum(weights.get(name, 0.0) for name in raw) or 1.0
    components = [
        ScoreComponent(
            name=name,
            score=round(score, 1),
            weight=weights.get(name, 0.0),
            contribution=round(score * weights.get(name, 0.0) / total_weight, 1),
            explanation=explanation,
        )
        for name, (score, explanation) in raw.items()
    ]
    total = round(sum(score * weights.get(name, 0.0) for name, (score, _) in raw.items()) / total_weight, 1)
    return total, components


def risk_level_for(
    score: float,
    max_drawdown_percent: float | None,
    volatility_percent: float | None,
    settings: RiskSettings,
) -> RiskLevel:
    if (
        score >= settings.high_score_threshold
        or (max_drawdown_percent is not None and max_drawdown_percent < -settings.high_drawdown_percent)
        or (volatility_percent is not None and volatility_percent > settings.high_volatility_percent)
    ):
        return "high"
    return "medium" if score >= settings.medium_score_threshold else "low"
