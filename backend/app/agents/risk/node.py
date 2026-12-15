"""LangGraph node wrapper. Plain function over a dict state, so it needs no langgraph import.

Usage in a graph: graph.add_node("risk", functools.partial(risk_node, llm_client=client)).
"""

import logging
from collections.abc import Callable, MutableMapping
from typing import Any

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.models import AgentResult

from .agent import RiskLLMClient, run_risk_agent
from .schemas import RiskInput, RiskOutput


logger = logging.getLogger(__name__)

AGENT_NAME = "risk"


def _prices(value: Any) -> Any:
    if value is None:
        return None
    return value.get("prices") if isinstance(value, dict) else getattr(value, "prices", None)


def _prices_from_state(state: MutableMapping[str, Any]) -> Any:
    if state.get("ohlcv") is not None:
        return state["ohlcv"]
    return _prices(state.get("market_data"))


def _benchmark_from_state(state: MutableMapping[str, Any]) -> Any:
    if state.get("benchmark_ohlcv") is not None:
        return state["benchmark_ohlcv"]
    return _prices(state.get("benchmark"))


def _default_session() -> Session:
    from app.db import SessionLocal  # lazy: avoid touching the DB engine at import time

    return SessionLocal()


def _save_result(
    session_factory: Callable[[], Session],
    state: MutableMapping[str, Any],
    output: RiskOutput | None,
    status: str,
    error_message: str | None,
) -> None:
    session = session_factory()
    try:
        session.add(AgentResult(
            task_id=state.get("task_id"),
            agent_name=AGENT_NAME,
            ticker=str(state.get("ticker", "")),
            status=status,
            output_json=output.model_dump(mode="json") if output else None,
            error_message=error_message[:500] if error_message else None,
        ))
        session.commit()
    except SQLAlchemyError:
        session.rollback()
        logger.exception("Could not save risk agent result")
    finally:
        session.close()


def risk_node(
    state: MutableMapping[str, Any],
    *,
    llm_client: RiskLLMClient | None = None,
    session_factory: Callable[[], Session] | None = None,
) -> dict[str, Any]:
    """Read other agents' results from state, run the risk agent, persist it, and write state["risk"]."""
    factory = session_factory or _default_session
    try:
        data = RiskInput(
            ticker=state["ticker"],
            market=state.get("market"),
            ohlcv=_prices_from_state(state),
            benchmark_ticker=state.get("benchmark_ticker"),
            benchmark_ohlcv=_benchmark_from_state(state),
            fundamental=state.get("fundamental"),
            technical=state.get("technical"),
            news=state.get("news"),
            **({"as_of": state["as_of"]} if state.get("as_of") else {}),
        )
        output = run_risk_agent(data, llm_client=llm_client)
    except Exception as exc:  # noqa: BLE001 - report failure instead of crashing the graph
        logger.exception("Risk agent failed")
        message = f"{type(exc).__name__}: {exc}"
        _save_result(factory, state, None, "failed", message)
        state["risk"] = None
        return {"risk": None, "risk_error": message}

    _save_result(factory, state, output, output.status, None)
    state["risk"] = output
    return {"risk": output}
