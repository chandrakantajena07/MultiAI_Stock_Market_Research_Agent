"""Deterministic risk metrics. Pure functions over pandas/numpy, no I/O, no LLM.

Conventions (documented so results can be checked by hand):
- Prices: a pd.Series of closes indexed by date. NaN, inf and non-positive values are dropped.
- Daily returns are simple returns (close_t / close_t-1 - 1) unless a function says "log".
- Annualization uses 252 trading days. Risk-free rates are annual decimals (0.065 = 6.5%).
- Losses (VaR, CVaR) are returned as positive fractions of value (0.03 = a 3% one-day loss).
"""

from dataclasses import dataclass
from datetime import date
from math import sqrt
from typing import NamedTuple

import numpy as np
import pandas as pd


MIN_DATA_POINTS = 30
TRADING_DAYS_PER_YEAR = 252
# Standard normal quantiles, so no scipy is needed.
_Z_SCORES = {0.95: -1.6448536269514722, 0.99: -2.3263478740408408}


class InsufficientDataError(ValueError):
    """Raised when a series is too short to compute a metric reliably."""


class DrawdownResult(NamedTuple):
    value: float  # fraction <= 0, e.g. -0.35 means a 35% fall from peak
    peak_date: date | None
    trough_date: date | None


@dataclass(frozen=True)
class DistributionStats:
    skewness: float
    excess_kurtosis: float
    best_day: float
    worst_day: float
    positive_days_percent: float
    observations: int


@dataclass(frozen=True)
class BenchmarkStats:
    beta: float
    correlation: float
    tracking_error: float  # annualized, fraction
    observations: int


@dataclass(frozen=True)
class DrawdownEpisode:
    peak_date: date | None
    trough_date: date | None
    recovery_date: date | None  # None while still under water
    depth: float  # fraction <= 0
    days_to_recover: int | None  # calendar days from trough to recovery
    duration_days: int  # calendar days from peak to recovery (or to the last price)


@dataclass(frozen=True)
class StressTest:
    name: str
    shock: float  # fraction, e.g. -0.10
    price: float


@dataclass(frozen=True)
class MonteCarloResult:
    percentiles: dict[int, np.ndarray]  # percentile -> price per day, index 0 is today
    prob_loss: float
    prob_drop_20: float
    paths: int
    days: int
    seed: int


# ---------- cleaning ----------

def _as_date(label: object) -> date | None:
    if isinstance(label, pd.Timestamp):
        return label.date()
    if isinstance(label, date):
        return label
    return None


def clean_close(close: pd.Series, min_points: int = MIN_DATA_POINTS) -> pd.Series:
    series = pd.to_numeric(pd.Series(close), errors="coerce")
    series = series.replace([np.inf, -np.inf], np.nan).dropna()
    series = series[series > 0].sort_index()
    if len(series) < min_points:
        raise InsufficientDataError(f"Need at least {min_points} valid closing prices, got {len(series)}")
    return series


def _clean_returns(returns: pd.Series, min_points: int = MIN_DATA_POINTS - 1) -> pd.Series:
    series = pd.to_numeric(pd.Series(returns), errors="coerce").replace([np.inf, -np.inf], np.nan).dropna()
    if len(series) < min_points:
        raise InsufficientDataError(f"Need at least {min_points} valid returns, got {len(series)}")
    return series


def daily_returns(close: pd.Series) -> pd.Series:
    series = clean_close(close)
    return (series / series.shift(1) - 1).dropna()


def daily_log_returns(close: pd.Series) -> pd.Series:
    series = clean_close(close)
    return np.log(series / series.shift(1)).dropna()


def finite_or_none(value: float | None) -> float | None:
    if value is None:
        return None
    value = float(value)
    return value if np.isfinite(value) else None


# ---------- volatility and drawdown (original API, unchanged) ----------

def annualized_volatility(close: pd.Series, window: int = TRADING_DAYS_PER_YEAR) -> float:
    """Annualized standard deviation of daily log returns over the last `window` returns."""
    if window < 2:
        raise ValueError("window must be at least 2")
    log_returns = daily_log_returns(close).tail(window)
    std = float(log_returns.std(ddof=1))
    if np.isnan(std):
        raise InsufficientDataError("Volatility is undefined for this series")
    return std * sqrt(TRADING_DAYS_PER_YEAR)


def max_drawdown(close: pd.Series) -> DrawdownResult:
    """Largest peak-to-trough fall in the series, with the dates it started and bottomed."""
    series = clean_close(close)
    drawdowns = series / series.cummax() - 1.0
    trough_pos = int(np.argmin(drawdowns.to_numpy()))
    value = float(drawdowns.iloc[trough_pos])
    if value >= 0:
        return DrawdownResult(0.0, None, None)
    peak_pos = int(np.argmax(series.iloc[: trough_pos + 1].to_numpy()))
    return DrawdownResult(value, _as_date(series.index[peak_pos]), _as_date(series.index[trough_pos]))


def rolling_volatility(close: pd.Series, window: int) -> pd.Series:
    """Annualized rolling volatility of daily log returns; NaN until `window` returns exist."""
    return daily_log_returns(close).rolling(window).std(ddof=1) * sqrt(TRADING_DAYS_PER_YEAR)


def underwater_series(close: pd.Series) -> pd.Series:
    """Fractional distance below the running peak at each date (0 at a new high)."""
    series = clean_close(close)
    return series / series.cummax() - 1.0


def current_drawdown(close: pd.Series) -> float:
    return float(underwater_series(close).iloc[-1])


def drawdown_episodes(close: pd.Series, top: int = 3) -> list[DrawdownEpisode]:
    """Separate peak -> trough -> recovery episodes, deepest first."""
    underwater = underwater_series(close)
    values = underwater.to_numpy()
    index = underwater.index
    episodes: list[DrawdownEpisode] = []
    start: int | None = None
    for i, value in enumerate(values):
        if value < 0 and start is None:
            start = i
        elif value >= 0 and start is not None:
            episodes.append(_episode(index, values, start, i))
            start = None
    if start is not None:
        episodes.append(_episode(index, values, start, None))
    episodes.sort(key=lambda episode: episode.depth)
    return episodes[:top]


def _episode(index: pd.Index, values: np.ndarray, start: int, recovery: int | None) -> DrawdownEpisode:
    end = recovery if recovery is not None else len(values)
    trough = start + int(np.argmin(values[start:end]))
    peak_date = _as_date(index[start - 1])
    trough_date = _as_date(index[trough])
    recovery_date = _as_date(index[recovery]) if recovery is not None else None
    last_date = recovery_date or _as_date(index[-1])
    return DrawdownEpisode(
        peak_date=peak_date,
        trough_date=trough_date,
        recovery_date=recovery_date,
        depth=float(values[trough]),
        days_to_recover=(recovery_date - trough_date).days if recovery_date and trough_date else None,
        duration_days=(last_date - peak_date).days if last_date and peak_date else 0,
    )


# ---------- return metrics ----------

def annualized_return(close: pd.Series) -> float:
    """Compound annual growth rate: (last / first) ** (252 / number_of_returns) - 1."""
    series = clean_close(close)
    periods = len(series) - 1
    return float((series.iloc[-1] / series.iloc[0]) ** (TRADING_DAYS_PER_YEAR / periods) - 1)


def downside_deviation(returns: pd.Series, target_daily: float = 0.0) -> float:
    """Annualized root-mean-square of returns below the daily target (0 when none are below)."""
    series = _clean_returns(returns)
    shortfall = np.minimum(series.to_numpy() - target_daily, 0.0)
    return float(np.sqrt(np.mean(shortfall**2)) * sqrt(TRADING_DAYS_PER_YEAR))


def sharpe_ratio(returns: pd.Series, risk_free_rate: float) -> float:
    """(mean daily excess return / sample std of daily excess return) * sqrt(252). NaN if std is 0."""
    excess = _clean_returns(returns) - risk_free_rate / TRADING_DAYS_PER_YEAR
    std = float(excess.std(ddof=1))
    return float("nan") if std == 0 else float(excess.mean() / std * sqrt(TRADING_DAYS_PER_YEAR))


def sortino_ratio(returns: pd.Series, risk_free_rate: float) -> float:
    """Annualized mean excess return / annualized downside deviation below the daily risk-free rate."""
    series = _clean_returns(returns)
    target = risk_free_rate / TRADING_DAYS_PER_YEAR
    downside = downside_deviation(series, target)
    if downside == 0:
        return float("nan")
    return float((series.mean() - target) * TRADING_DAYS_PER_YEAR / downside)


def calmar_ratio(annual_return: float, max_drawdown_value: float) -> float:
    """Annualized return divided by the size of the maximum drawdown. NaN when there was no drawdown."""
    return float("nan") if max_drawdown_value == 0 else float(annual_return / abs(max_drawdown_value))


# ---------- tail risk ----------

def historical_var(returns: pd.Series, confidence: float = 0.95) -> float:
    """One-day historical VaR: the loss at the (1 - confidence) quantile (linear interpolation)."""
    series = _clean_returns(returns)
    return float(-np.quantile(series.to_numpy(), 1 - confidence))


def historical_cvar(returns: pd.Series, confidence: float = 0.95) -> float:
    """One-day expected shortfall: average loss of the returns at or below the VaR quantile."""
    values = _clean_returns(returns).to_numpy()
    threshold = np.quantile(values, 1 - confidence)
    return float(-values[values <= threshold].mean())


def parametric_var(returns: pd.Series, confidence: float = 0.95) -> float:
    """One-day normal VaR: -(mean + z * std), with z the normal quantile for 1 - confidence."""
    if confidence not in _Z_SCORES:
        raise ValueError(f"confidence must be one of {sorted(_Z_SCORES)}")
    series = _clean_returns(returns)
    return float(-(series.mean() + _Z_SCORES[confidence] * series.std(ddof=1)))


# ---------- distribution ----------

def distribution_stats(returns: pd.Series) -> DistributionStats:
    series = _clean_returns(returns)
    return DistributionStats(
        skewness=float(series.skew()),
        excess_kurtosis=float(series.kurt()),
        best_day=float(series.max()),
        worst_day=float(series.min()),
        positive_days_percent=float((series > 0).mean() * 100),
        observations=len(series),
    )


def return_histogram(returns: pd.Series, bins: int = 30) -> tuple[list[float], list[int]]:
    """Bin edges (bins + 1 values) and counts of daily returns."""
    counts, edges = np.histogram(_clean_returns(returns).to_numpy(), bins=bins)
    return [float(edge) for edge in edges], [int(count) for count in counts]


# ---------- benchmark ----------

def benchmark_stats(close: pd.Series, benchmark_close: pd.Series) -> BenchmarkStats:
    """Beta, correlation and annualized tracking error of daily returns on dates both series traded."""
    stock = daily_returns(close)
    bench = daily_returns(benchmark_close)
    stock.index = pd.to_datetime(stock.index).normalize()
    bench.index = pd.to_datetime(bench.index).normalize()
    joined = pd.concat([stock.rename("s"), bench.rename("b")], axis=1, join="inner").dropna()
    if len(joined) < MIN_DATA_POINTS - 1:
        raise InsufficientDataError(f"Need at least {MIN_DATA_POINTS - 1} overlapping returns, got {len(joined)}")
    variance = float(joined["b"].var(ddof=1))
    if variance == 0:
        raise InsufficientDataError("Benchmark returns do not vary")
    return BenchmarkStats(
        beta=float(joined["s"].cov(joined["b"]) / variance),
        correlation=float(joined["s"].corr(joined["b"])),
        tracking_error=float((joined["s"] - joined["b"]).std(ddof=1) * sqrt(TRADING_DAYS_PER_YEAR)),
        observations=len(joined),
    )


# ---------- stress tests and simulation ----------

def worst_rolling_return(close: pd.Series, window: int = 20) -> float:
    """Worst return over any `window` consecutive trading days."""
    series = clean_close(close)
    if len(series) <= window:
        raise InsufficientDataError(f"Need more than {window} prices for a {window}-day window")
    return float((series / series.shift(window) - 1).min())


def stress_tests(close: pd.Series, crash_window: int = 20) -> list[StressTest]:
    last = float(clean_close(close).iloc[-1])
    crash = worst_rolling_return(close, crash_window)
    shocks = [("Price falls 10%", -0.10), ("Price falls 20%", -0.20), (f"Repeat of worst {crash_window}-day fall", crash)]
    return [StressTest(name=name, shock=shock, price=last * (1 + shock)) for name, shock in shocks]


def monte_carlo_gbm(
    close: pd.Series,
    paths: int = 1000,
    days: int = TRADING_DAYS_PER_YEAR,
    seed: int = 42,
    percentiles: tuple[int, ...] = (5, 25, 50, 75, 95),
) -> MonteCarloResult:
    """Geometric Brownian motion with daily log-return mean and std estimated from history.

    Each path is S0 * exp(cumulative sum of normal(mean, std) daily log returns). Same seed -> same result.
    """
    log_returns = daily_log_returns(close)
    start = float(clean_close(close).iloc[-1])
    mean, std = float(log_returns.mean()), float(log_returns.std(ddof=1))
    rng = np.random.default_rng(seed)
    steps = rng.normal(mean, std, size=(paths, days))
    prices = start * np.exp(np.cumsum(steps, axis=1))
    prices = np.hstack([np.full((paths, 1), start), prices])
    bands = {p: np.percentile(prices, p, axis=0) for p in percentiles}
    final = prices[:, -1]
    return MonteCarloResult(
        percentiles=bands,
        prob_loss=float(np.mean(final < start)),
        prob_drop_20=float(np.mean(final <= start * 0.8)),
        paths=paths,
        days=days,
        seed=seed,
    )


# ---------- charts ----------

def downsample_indices(length: int, max_points: int) -> np.ndarray:
    """Evenly spaced positions (always first and last) so a series has at most max_points values."""
    if length <= max_points:
        return np.arange(length)
    return np.unique(np.linspace(0, length - 1, max_points).round().astype(int))
