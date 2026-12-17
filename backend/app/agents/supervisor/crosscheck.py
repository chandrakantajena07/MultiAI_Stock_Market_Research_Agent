"""Compare figures that two agents both compute. Reports mismatches; never changes either agent's numbers."""

from typing import Any

from pydantic import BaseModel

# Relative tolerances: |a - b| / max(|a|, |b|).
# Volatility: both agents use the sample std of simple daily returns, annualized with 252 days, but over windows
# that can differ by a few returns, so 10% is allowed before calling it a mismatch.
VOLATILITY_TOLERANCE = 0.10
# Prices: both should be the same last daily close, so only rounding noise (0.5%) is allowed.
PRICE_TOLERANCE = 0.005


def _relative_gap(a: float, b: float) -> float:
    scale = max(abs(a), abs(b))
    return 0.0 if scale == 0 else abs(a - b) / scale


def _get(obj: Any, path: str) -> Any:
    for part in path.split("."):
        if obj is None:
            return None
        obj = obj.get(part) if isinstance(obj, dict) else getattr(obj, part, None)
    return obj


def _compare(
    check: str,
    left: tuple[str, str, Any],
    right: tuple[str, str, Any],
    tolerance: float,
    note: str = "",
) -> dict[str, Any]:
    """left/right = (agent, field path, source object)."""
    (left_agent, left_field, left_obj), (right_agent, right_field, right_obj) = left, right
    left_value, right_value = _get(left_obj, left_field), _get(right_obj, right_field)
    item: dict[str, Any] = {
        "check": check,
        "agents": [left_agent, right_agent],
        "fields": [f"{left_agent}.{left_field}", f"{right_agent}.{right_field}"],
        "values": [left_value, right_value],
        "tolerance_percent": round(tolerance * 100, 2),
    }
    missing = [f"{agent}.{field}" for agent, field, value in
               ((left_agent, left_field, left_value), (right_agent, right_field, right_value)) if value is None]
    if missing:
        return {**item, "status": "not_compared", "note": f"Not compared: {', '.join(missing)} is missing"}
    gap = _relative_gap(float(left_value), float(right_value))
    status = "mismatch" if gap > tolerance else "matched"
    detail = (f"{left_agent}.{left_field} = {left_value:.2f} vs {right_agent}.{right_field} = {right_value:.2f} "
              f"({gap * 100:.1f}% apart, tolerance {tolerance * 100:g}%)")
    return {**item, "status": status, "gap_percent": round(gap * 100, 2), "note": f"{detail}. {note}".strip()}


def cross_checks(
    market_data: BaseModel | None,
    technical: BaseModel | None,
    risk: BaseModel | None,
) -> list[dict[str, Any]]:
    prices = getattr(market_data, "prices", None) or []
    collected = {"last_close": prices[-1].close if prices else None}
    risk_window = _get(risk, "volatility.label") or "risk window unknown"
    return [
        _compare("volatility",
                 ("technical", "indicators.volatility_1y_percent", technical),
                 ("risk", "volatility.annualized_percent", risk),
                 VOLATILITY_TOLERANCE,
                 f"Windows: technical uses the last 252 returns, risk uses {risk_window}."),
        _compare("last_price", ("collect", "last_close", collected), ("risk", "last_price", risk), PRICE_TOLERANCE),
        _compare("last_price", ("collect", "last_close", collected), ("technical", "indicators.close", technical),
                 PRICE_TOLERANCE),
    ]


def mismatch_conflicts(checks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Turn mismatched checks into workflow conflict items."""
    return [
        {
            "type": "mismatch",
            "agents": check["agents"],
            "severity": "medium",
            "title": f"{check['agents'][0].capitalize()} and {check['agents'][1]} disagree on {check['check'].replace('_', ' ')}",
            # only the two copied values here; the gap and tolerance stay on the cross-check record
            "explanation": (f"{check['fields'][0]} = {check['values'][0]} vs {check['fields'][1]} = "
                            f"{check['values'][1]}, further apart than the documented tolerance. "
                            f"Neither agent's number was changed."),
            "values": dict(zip(check["fields"], check["values"])),
        }
        for check in checks if check["status"] == "mismatch"
    ]
