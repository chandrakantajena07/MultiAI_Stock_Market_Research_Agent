"""Text for the risk report. Rule-based text is built from computed facts ("calculated");
an optional injected LLM may reword it ("ai_interpretation") but may not add numbers."""

import json
import logging
import re
from typing import Any, Protocol

from pydantic import BaseModel

from .schemas import LLMNarrative, RiskItem, Scenario, TextBlock


logger = logging.getLogger(__name__)

MAX_LLM_RETRIES = 2

METRIC_DEFINITIONS: dict[str, str] = {
    "volatility": "How much the daily price moves, scaled to a year. Higher means bigger and more frequent swings.",
    "max_drawdown": "The largest fall from a previous high to a later low in the period.",
    "current_drawdown": "How far the latest price is below its highest price in the period.",
    "sharpe": "Return earned above the risk-free rate for each unit of total volatility. Higher is better.",
    "sortino": "Like Sharpe, but only counts downside swings as risk. Higher is better.",
    "calmar": "Annual return divided by the size of the maximum drawdown. Higher is better.",
    "var_95": "On 95% of past days the one-day loss was smaller than this. On the worst 5% it was larger.",
    "cvar_95": "The average one-day loss on the worst 5% of past days.",
    "beta": "How strongly the stock moved with the market index. Above 1 means it moved more than the market.",
    "tracking_error": "How much the stock's returns differed from the index's, scaled to a year.",
    "risk_score": "A 0 to 100 blend of volatility, drawdown, tail risk, fundamentals, news and data quality. Higher is riskier.",
    "monte_carlo": "Simulated one-year price paths that assume future daily moves look like past ones.",
}

_SEVERITY_ORDER = {"high": 0, "medium": 1, "low": 2}


class RiskLLMClient(Protocol):
    """Any client that returns structured output matching `schema` (a model instance or a dict)."""

    def generate_structured(self, prompt: str, schema: type[BaseModel]) -> BaseModel | dict[str, Any]: ...


# ---------- rule-based ("calculated") text ----------

def rule_executive_summary(facts: dict[str, Any]) -> TextBlock:
    sentences = []
    score, level = facts.get("risk_score"), facts["risk_level"]
    sentences.append(
        f"{facts['ticker']} scores {score:.0f} out of 100 on the composite risk scale, which is {level} risk."
        if score is not None else f"{facts['ticker']} is rated {level} risk."
    )
    vol, dd = facts.get("volatility_percent"), facts.get("max_drawdown_percent")
    if vol is not None and dd is not None:
        current = facts.get("current_drawdown_percent")
        tail = f", and the price is {abs(current):.1f}% below its peak" if current is not None and current < 0 else ""
        sentences.append(
            f"Over {facts['observations']} daily returns, volatility was {vol:.1f}% a year and the largest fall was {dd:.1f}%{tail}."
        )
    else:
        sentences.append("There was not enough price history to measure volatility and drawdown.")
    conflicts, missing = facts["conflict_count"], facts["missing_count"]
    sentences.append(
        f"The agents disagree in {conflicts} place(s), and {missing} input(s) are missing or outdated."
        if conflicts else f"The agents' views do not conflict, and {missing} input(s) are missing or outdated."
    )
    return TextBlock(text=" ".join(sentences), basis="calculated")


def rule_key_risks(items: list[RiskItem]) -> list[TextBlock]:
    ranked = sorted(items, key=lambda item: _SEVERITY_ORDER[item.severity])[:3]
    return [TextBlock(text=f"{item.description}: {item.evidence}", basis="calculated") for item in ranked]


def rule_metric_explanations() -> dict[str, TextBlock]:
    return {key: TextBlock(text=text, basis="calculated") for key, text in METRIC_DEFINITIONS.items()}


# ---------- LLM ("ai_interpretation") text ----------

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
    text = " ".join([
        narrative.executive_summary,
        narrative.limitations_summary,
        *narrative.key_risks,
        *narrative.metric_explanations.values(),
        *(s.description for s in narrative.scenarios),
    ])
    invented = {n for n in _numbers(text) if n not in _allowed_numbers(facts_text) and len(n.replace(".", "")) > 1}
    if invented:
        raise ValueError(f"LLM output contains numbers not present in the facts: {sorted(invented)}")
    return narrative


def build_prompt(facts_text: str) -> str:
    return (
        "You are the risk analysis writer for a stock research report. Using ONLY the facts below, write: "
        "an executive summary of exactly 3 sentences; the top 3 key risks; a plain-English explanation for each "
        "metric key in metric_definitions; one short bull, base and bear scenario over about one year; and a "
        "limitations summary explaining uncertainty. Do not introduce any number, date, event or source that is "
        "not in the facts. If facts are missing, say so. Report conflicts between agents; do not resolve them.\n\n"
        f"FACTS (JSON):\n{facts_text}"
    )


def generate_llm_narrative(client: RiskLLMClient, facts: dict[str, Any]) -> tuple[LLMNarrative | None, str | None]:
    """One structured call, retried at most MAX_LLM_RETRIES times. Returns (narrative, None) or (None, last error)."""
    facts_text = json.dumps(facts, default=str, indent=2)
    prompt = build_prompt(facts_text)
    last_error: str | None = None
    for attempt in range(1 + MAX_LLM_RETRIES):
        try:
            return _validate_narrative(client.generate_structured(prompt, LLMNarrative), facts_text), None
        except Exception as exc:  # noqa: BLE001 - any client or validation failure falls back
            last_error = f"attempt {attempt + 1}: {type(exc).__name__}: {exc}"
            logger.warning("Risk LLM narrative failed (%s)", last_error)
    return None, last_error


def apply_llm_scenarios(scenarios: list[Scenario], narrative: LLMNarrative) -> list[Scenario]:
    """Keep computed prices and percentages; replace only the wording."""
    wording = {s.name: s.description for s in narrative.scenarios}
    return [s.model_copy(update={"description": wording[s.name], "basis": "ai_interpretation"}) for s in scenarios]
