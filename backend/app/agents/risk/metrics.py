"""Deterministic risk metrics. Pure functions, no I/O, no LLM."""

from datetime import date
from math import sqrt
from typing import NamedTuple

import numpy as np
import pandas as pd


MIN_DATA_POINTS = 30
TRADING_DAYS_PER_YEAR = 252


class InsufficientDataError(ValueError):
    """Raised when a price series is too short to compute a metric reliably."""


class DrawdownResult(NamedTuple):
    value: float  # fraction <= 0, e.g. -0.35 means a 35% fall from peak
    peak_date: date | None
    trough_date: date | None


def _clean_close(close: pd.Series) -> pd.Series:
    series = pd.to_numeric(pd.Series(close), errors="coerce")
    series = series.replace([np.inf, -np.inf], np.nan).dropna()
    series = series[series > 0]
    if len(series) < MIN_DATA_POINTS:
        raise InsufficientDataError(
            f"Need at least {MIN_DATA_POINTS} valid closing prices, got {len(series)}"
        )
    return series.sort_index()


def _as_date(label: object) -> date | None:
    if isinstance(label, pd.Timestamp):
        return label.date()
    if isinstance(label, date):
        return label
    return None


def annualized_volatility(close: pd.Series, window: int = TRADING_DAYS_PER_YEAR) -> float:
    """Annualized standard deviation of daily log returns over the last `window` returns."""
    if window < 2:
        raise ValueError("window must be at least 2")
    series = _clean_close(close)
    log_returns = np.log(series / series.shift(1)).dropna().tail(window)
    std = float(log_returns.std(ddof=1))
    if np.isnan(std):
        raise InsufficientDataError("Volatility is undefined for this series")
    return std * sqrt(TRADING_DAYS_PER_YEAR)


def max_drawdown(close: pd.Series) -> DrawdownResult:
    """Largest peak-to-trough fall in the series, with the dates it started and bottomed."""
    series = _clean_close(close)
    running_peak = series.cummax()
    drawdowns = series / running_peak - 1.0
    trough_pos = int(np.argmin(drawdowns.to_numpy()))
    value = float(drawdowns.iloc[trough_pos])
    if value >= 0:
        return DrawdownResult(0.0, None, None)
    peak_pos = int(np.argmax(series.iloc[: trough_pos + 1].to_numpy()))
    return DrawdownResult(value, _as_date(series.index[peak_pos]), _as_date(series.index[trough_pos]))
