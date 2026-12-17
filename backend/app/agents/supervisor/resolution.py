"""Add a rule-based resolution to each bullish-vs-bearish conflict. The conflict itself is kept as it is.

Only data already on the agent outputs is used. No buy, sell or hold recommendation is made.
"""

from typing import Any

from pydantic import BaseModel

KEY_FUNDAMENTAL_METRICS = {
    "revenue_growth_percent": "revenue growth",
    "net_income_growth_percent": "net income growth",
    "profit_margin_percent": "profit margin",
    "return_on_equity_percent": "return on equity",
    "debt_to_equity_percent": "debt to equity",
}
FEW_ARTICLES = 5  # fewer news articles than this makes the news stance weak
WEAK_TECHNICAL_SCORE = 1.0  # |score| at or below this is a weak technical signal


def weaknesses(agent: str, output: BaseModel | None, status: str | None) -> list[str]:
    reasons: list[str] = []
    if output is None:
        return ["its output is unavailable"]
    if status == "partial":
        reasons.append("its output is partial")
    if agent == "news":
        if getattr(output, "sentiment", None) == "insufficient_data":
            reasons.append("its sentiment is insufficient_data")
        count = getattr(output, "article_count", None)
        if count is not None and count < FEW_ARTICLES:
            reasons.append(f"it is based on only {count} article{'s' if count != 1 else ''}")
    elif agent == "fundamental":
        metrics = getattr(output, "metrics", None)
        missing = [label for name, label in KEY_FUNDAMENTAL_METRICS.items() if getattr(metrics, name, None) is None]
        if len(missing) >= 2:
            reasons.append(f"key metrics are missing ({', '.join(missing)})")
    elif agent == "technical":
        score = getattr(output, "score", None)
        if score is None:
            reasons.append("it has no technical score")
        elif abs(score) <= WEAK_TECHNICAL_SCORE:
            reasons.append(f"its technical score is only {score:g}")
    return reasons


def _stance_of(stances: Any, agent: str) -> str | None:
    stance = getattr(stances, agent, None) if stances is not None else None
    return getattr(stance, "stance", None)


def resolve_conflict(
    conflict: dict[str, Any],
    results: dict[str, BaseModel | None],
    statuses: dict[str, str],
    stances: Any,
) -> dict[str, Any]:
    first, second = conflict["agents"][:2]
    weak = {agent: weaknesses(agent, results.get(agent), statuses.get(agent)) for agent in (first, second)}
    if len(weak[first]) != len(weak[second]):
        weaker = first if len(weak[first]) > len(weak[second]) else second
        weaker_text = f"The {weaker} view is weaker: {'; '.join(weak[weaker])}."
    else:
        weaker = None
        weaker_text = "Neither view is clearly weaker on the data available."

    risk = results.get("risk")
    score, level = getattr(risk, "risk_score", None), getattr(risk, "risk_level", None)
    bullish = next((a for a in (first, second) if _stance_of(stances, a) == "bullish"), None)
    bearish = next((a for a in (first, second) if _stance_of(stances, a) == "bearish"), None)
    closer: str | None = None
    if score is None or level is None:
        score_text = "There is no composite risk score, so the conflict is unresolved."
    else:
        score_text = f"The composite risk score {score:g} ({level}) is the risk agent's score"
        closer = {"high": bearish, "low": bullish}.get(level)
        if closer:
            side = "bearish" if closer == bearish else "bullish"
            score_text += f"; a {level} risk level sits closer to the {side} {closer} view."
        else:
            score_text += "; a medium risk level does not sit closer to either view, so the conflict is unresolved."
    return {
        "status": "resolved" if closer else "unresolved",
        "weaker_side": weaker,
        "weaker_reasons": weak,
        "closer_to": closer,
        "summary": f"{weaker_text} {score_text} This is not a buy, sell or hold recommendation.",
    }
