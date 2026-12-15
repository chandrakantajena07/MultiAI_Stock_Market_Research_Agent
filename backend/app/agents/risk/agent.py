"""Risk Analysis Agent: computed metrics + rule-based checks, with an optional LLM for wording only."""

from datetime import date, datetime, timezone
from statistics import median
from typing import Any

import pandas as pd

from app.schemas import OHLCVBar

from . import metrics as m
from .config import RiskSettings, risk_settings
from .narrative import (
    MAX_LLM_RETRIES,
    RiskLLMClient,
    apply_llm_scenarios,
    generate_llm_narrative,
    rule_executive_summary,
    rule_key_risks,
    rule_metric_explanations,
)
from .schemas import (
    BenchmarkRisk,
    ChartData,
    DistributionMetrics,
    DrawdownEpisodeOut,
    DrawdownMetric,
    Histogram,
    MonteCarloBands,
    MonteCarloSummary,
    ReturnsMetrics,
    RiskInput,
    RiskItem,
    RiskOutput,
    Scenario,
    StressTestOut,
    TailRisk,
    TextBlock,
    VolatilityMetric,
)
from .scoring import agent_stances, composite_score, risk_level_for, stance_conflicts


__all__ = ["MAX_LLM_RETRIES", "RiskLLMClient", "run_risk_agent"]

ELEVATED_VOLATILITY_PERCENT = 30.0
HIGH_VOLATILITY_PERCENT = 40.0
DRAWDOWN_ALERT_PERCENT = 30.0
SEVERE_DRAWDOWN_PERCENT = 50.0
HIGH_DEBT_TO_EQUITY_PERCENT = 200.0
ELEVATED_DEBT_TO_EQUITY_PERCENT = 100.0
MARGIN_DROP_ALERT_PP = 1.0
MARGIN_DROP_SEVERE_PP = 5.0


# ---------- helpers ----------

def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def _pct(value: float | None, digits: int = 2) -> float | None:
    value = m.finite_or_none(value)
    return None if value is None else round(value * 100, digits)


def _round(value: float | None, digits: int = 2) -> float | None:
    value = m.finite_or_none(value)
    return None if value is None else round(value, digits)


def _price_bars(data: RiskInput) -> list[OHLCVBar] | None:
    if data.ohlcv:
        return data.ohlcv
    if data.fundamental and data.fundamental.market_data.prices:
        return data.fundamental.market_data.prices
    return None


def _close_series(bars: list[OHLCVBar]) -> pd.Series:
    return pd.Series([bar.close for bar in bars], index=pd.to_datetime([bar.date for bar in bars]), dtype="float64").sort_index()


def _net_margins(data: RiskInput) -> list[tuple[str, float]]:
    """Net margin (%) per reported period, newest first."""
    if not data.fundamental:
        return []
    return [
        (p.period, p.net_income / p.revenue * 100)
        for p in data.fundamental.historical_financials
        if p.revenue and p.revenue > 0 and p.net_income is not None
    ]


# ---------- market metrics ----------

class _Computed:
    """Everything calculated from prices, filled group by group so one failure does not hide the rest."""

    def __init__(self) -> None:
        self.close: pd.Series | None = None
        self.last_price: float | None = None
        self.last_date: date | None = None
        self.volatility: VolatilityMetric | None = None
        self.drawdown: DrawdownMetric | None = None
        self.returns: ReturnsMetrics | None = None
        self.tail: TailRisk | None = None
        self.distribution: DistributionMetrics | None = None
        self.benchmark: BenchmarkRisk | None = None
        self.episodes: list[DrawdownEpisodeOut] = []
        self.stress: list[StressTestOut] = []
        self.monte_carlo: MonteCarloSummary | None = None
        self.mc_bands: MonteCarloBands = MonteCarloBands()
        self.chart: ChartData = ChartData()
        self.limitations: list[str] = []


def _compute_market_metrics(data: RiskInput, market: str, settings: RiskSettings, missing: list[RiskItem]) -> _Computed:
    out = _Computed()
    bars = _price_bars(data)
    if not bars:
        return out
    close = _close_series(bars)
    out.last_price = float(close.iloc[-1])
    out.last_date = close.index[-1].date()
    try:
        close = m.clean_close(close)
    except m.InsufficientDataError as exc:
        missing.append(RiskItem(description="Price history too short for risk metrics", severity="medium",
                                evidence=str(exc), source="risk"))
        return out
    out.close = close
    returns = m.daily_returns(close)
    observations = min(len(returns), m.TRADING_DAYS_PER_YEAR)

    vol = m.annualized_volatility(close)
    out.volatility = VolatilityMetric(
        annualized_percent=round(vol * 100, 2), window_days=m.TRADING_DAYS_PER_YEAR,
        observations=observations, label=f"{observations} daily returns",
    )
    if observations < m.TRADING_DAYS_PER_YEAR:
        out.limitations.append(
            f"Volatility is based on {observations} daily returns, fewer than a full trading year ({m.TRADING_DAYS_PER_YEAR})."
        )

    dd = m.max_drawdown(close)
    out.drawdown = DrawdownMetric(
        percent=round(dd.value * 100, 2),
        peak_date=datetime.combine(dd.peak_date, datetime.min.time()) if dd.peak_date else None,
        trough_date=datetime.combine(dd.trough_date, datetime.min.time()) if dd.trough_date else None,
        current_percent=round(m.current_drawdown(close) * 100, 2),
    )

    rf = settings.risk_free_rate(market)
    annual = m.annualized_return(close)
    out.returns = ReturnsMetrics(
        annualized_return_percent=_pct(annual),
        sharpe=_round(m.sharpe_ratio(returns, rf)),
        sortino=_round(m.sortino_ratio(returns, rf)),
        calmar=_round(m.calmar_ratio(annual, dd.value)),
        downside_deviation_percent=_pct(m.downside_deviation(returns, rf / m.TRADING_DAYS_PER_YEAR)),
        risk_free_rate_percent=round(rf * 100, 2),
        observations=len(returns),
    )
    out.tail = TailRisk(
        var_95_percent=_pct(m.historical_var(returns, 0.95)),
        var_99_percent=_pct(m.historical_var(returns, 0.99)),
        cvar_95_percent=_pct(m.historical_cvar(returns, 0.95)),
        cvar_99_percent=_pct(m.historical_cvar(returns, 0.99)),
        parametric_var_95_percent=_pct(m.parametric_var(returns, 0.95)),
        parametric_var_99_percent=_pct(m.parametric_var(returns, 0.99)),
    )
    dist = m.distribution_stats(returns)
    out.distribution = DistributionMetrics(
        skewness=_round(dist.skewness, 3), excess_kurtosis=_round(dist.excess_kurtosis, 3),
        best_day_percent=_pct(dist.best_day), worst_day_percent=_pct(dist.worst_day),
        positive_days_percent=_round(dist.positive_days_percent, 1), observations=dist.observations,
    )

    benchmark_ticker = data.benchmark_ticker or settings.benchmark_ticker(market)
    if data.benchmark_ohlcv:
        try:
            stats = m.benchmark_stats(close, _close_series(data.benchmark_ohlcv))
            out.benchmark = BenchmarkRisk(
                ticker=benchmark_ticker, beta=_round(stats.beta), correlation=_round(stats.correlation, 3),
                tracking_error_percent=_pct(stats.tracking_error), observations=stats.observations,
            )
        except m.InsufficientDataError as exc:
            missing.append(RiskItem(description="Benchmark comparison skipped", severity="medium",
                                    evidence=f"{benchmark_ticker}: {exc}", source="market_data"))
    else:
        missing.append(RiskItem(description="Benchmark data unavailable", severity="medium",
                                evidence=f"No {benchmark_ticker} prices were provided; beta, correlation and tracking error skipped",
                                source="market_data"))

    out.episodes = [
        DrawdownEpisodeOut(
            peak_date=e.peak_date, trough_date=e.trough_date, recovery_date=e.recovery_date,
            depth_percent=round(e.depth * 100, 2), days_to_recover=e.days_to_recover,
            duration_days=e.duration_days, recovered=e.recovery_date is not None,
        )
        for e in m.drawdown_episodes(close, top=3)
    ]
    out.stress = [
        StressTestOut(name=s.name, shock_percent=round(s.shock * 100, 2), price=round(s.price, 2))
        for s in m.stress_tests(close)
    ]

    mc = m.monte_carlo_gbm(close, settings.monte_carlo_paths, settings.monte_carlo_days, settings.monte_carlo_seed)
    out.monte_carlo = MonteCarloSummary(
        paths=mc.paths, days=mc.days, seed=mc.seed,
        bands={f"p{p}": round(float(series[-1]), 2) for p, series in mc.percentiles.items()},
        prob_loss=round(mc.prob_loss, 4), prob_drop_20=round(mc.prob_drop_20, 4),
    )
    out.chart = _chart_data(close, returns, mc, settings.max_chart_points)
    return out


def _chart_data(close: pd.Series, returns: pd.Series, mc: m.MonteCarloResult, max_points: int) -> ChartData:
    underwater = m.underwater_series(close)
    vol_30 = m.rolling_volatility(close, 30).reindex(close.index)
    vol_90 = m.rolling_volatility(close, 90).reindex(close.index)
    keep = m.downsample_indices(len(close), max_points)

    def series(values: pd.Series) -> list[float | None]:
        return [_round(v * 100) for v in values.to_numpy()[keep]]

    edges, counts = m.return_histogram(returns)
    mc_keep = m.downsample_indices(mc.days + 1, max_points)
    bands = {f"p{p}": [round(float(v), 2) for v in values[mc_keep]] for p, values in mc.percentiles.items()}
    return ChartData(
        dates=[close.index[i].date().isoformat() for i in keep],
        drawdown=series(underwater),
        rolling_vol_30=series(vol_30),
        rolling_vol_90=series(vol_90),
        return_histogram=Histogram(bins=[round(e * 100, 3) for e in edges], counts=counts),
        monte_carlo_bands=MonteCarloBands(days=[int(d) for d in mc_keep], **bands),
    )


# ---------- rule-based checks ----------

def _financial_risks(data: RiskInput, c: _Computed) -> list[RiskItem]:
    risks: list[RiskItem] = []
    metrics = data.fundamental.metrics if data.fundamental else None

    if metrics and metrics.debt_to_equity_percent is not None and metrics.debt_to_equity_percent > ELEVATED_DEBT_TO_EQUITY_PERCENT:
        de = metrics.debt_to_equity_percent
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

    financials = data.fundamental.historical_financials if data.fundamental else []
    if financials and financials[0].net_income is not None and financials[0].net_income < 0:
        risks.append(RiskItem(description="Negative earnings", severity="high",
                              evidence=f"Latest net income is {financials[0].net_income:,.0f} ({financials[0].period})",
                              source="fundamental"))
    elif metrics and metrics.profit_margin_percent is not None and metrics.profit_margin_percent < 0:
        risks.append(RiskItem(description="Negative earnings", severity="high",
                              evidence=f"Trailing profit margin is {metrics.profit_margin_percent:.1f}%", source="fundamental"))

    if c.volatility and c.volatility.annualized_percent > ELEVATED_VOLATILITY_PERCENT:
        risks.append(RiskItem(
            description="High price volatility",
            severity="high" if c.volatility.annualized_percent > HIGH_VOLATILITY_PERCENT else "medium",
            evidence=f"Annualized volatility is {c.volatility.annualized_percent:.1f}% over {c.volatility.label}",
            source="risk",
        ))

    dd = c.drawdown
    if dd and abs(dd.percent) > DRAWDOWN_ALERT_PERCENT:
        risks.append(RiskItem(
            description="Large historical drawdown",
            severity="high" if abs(dd.percent) > SEVERE_DRAWDOWN_PERCENT else "medium",
            evidence=f"Maximum drawdown {dd.percent:.1f}% from {dd.peak_date.date() if dd.peak_date else '?'} "
                     f"to {dd.trough_date.date() if dd.trough_date else '?'}",
            source="risk",
        ))
    if dd and dd.trough_date and c.last_date and dd.trough_date.date() == c.last_date:
        risks.append(RiskItem(
            description="Currently in drawdown",
            severity="high" if abs(dd.percent) > DRAWDOWN_ALERT_PERCENT else "medium",
            evidence=f"The latest price ({c.last_date}) is the lowest point of the period, {dd.percent:.1f}% below the "
                     f"{dd.peak_date.date() if dd.peak_date else '?'} peak",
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
        if peer_de and own_de is not None and median(peer_de) > 0 and own_de > 1.5 * median(peer_de):
            risks.append(RiskItem(description="Leverage well above industry peers", severity="medium",
                                  evidence=f"Debt/equity {own_de:.1f}% vs peer median {median(peer_de):.1f}% ({len(peer_de)} peers)",
                                  source="fundamental"))
        peer_margin = [p.profit_margin_percent for p in peers if p.profit_margin_percent is not None]
        own_margin = fundamental.metrics.profit_margin_percent
        if peer_margin and own_margin is not None and own_margin < median(peer_margin) - 5:
            risks.append(RiskItem(description="Profit margin below industry peers", severity="medium",
                                  evidence=f"Profit margin {own_margin:.1f}% vs peer median {median(peer_margin):.1f}% ({len(peer_margin)} peers)",
                                  source="fundamental"))
    if data.news:
        for article in data.news.articles:
            if "regulatory" in article.event_types:
                risks.append(RiskItem(description="Regulatory event reported in news", severity="medium",
                                      evidence=f"{article.title} ({article.publisher or 'unknown publisher'}, {article.url or 'no link'})",
                                      source="news"))
    return risks


def _news_report_conflicts(data: RiskInput) -> list[RiskItem]:
    if not data.news:
        return []
    return [
        RiskItem(description="News sources report the same event differently", severity="low",
                 evidence=f"'{r.first_title}' vs '{r.second_title}': {r.note}", source="news")
        for r in data.news.conflicting_reports
    ]


def _missing_or_outdated(data: RiskInput, settings: RiskSettings) -> list[RiskItem]:
    items: list[RiskItem] = []
    today = _utc(data.as_of).date()  # as_of defaults to now, so staleness is measured against today

    for name in ("fundamental", "technical", "news"):
        if getattr(data, name) is None:
            items.append(RiskItem(description=f"{name.capitalize()} analysis not available", severity="medium",
                                  evidence=f"No {name} agent output was provided", source=name))

    bars = _price_bars(data)
    if not bars:
        items.append(RiskItem(description="Price data not available", severity="high",
                              evidence="No OHLCV data was provided", source="market_data"))
    else:
        last = max(bar.date for bar in bars)
        age = (today - last).days
        if age > settings.stale_price_days:
            items.append(RiskItem(
                description="Price data is outdated", severity="medium",
                evidence=f"Latest price is from {last}, {age} days before today ({today}); limit {settings.stale_price_days} days",
                source="market_data",
            ))

    if data.fundamental is None or not data.fundamental.sector:
        items.append(RiskItem(description="Sector risk not assessed (no sector data)", severity="low",
                              evidence="The fundamental agent gave no sector, so sector-level risks could not be checked",
                              source="fundamental"))
    if data.fundamental:
        metrics = data.fundamental.metrics
        for field in ("debt_to_equity_percent", "profit_margin_percent", "net_income_growth_percent"):
            if getattr(metrics, field) is None:
                items.append(RiskItem(description=f"Fundamental field missing: {field}", severity="low",
                                      evidence=f"{field} is null", source="fundamental"))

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
            if age > settings.stale_news_days:
                items.append(RiskItem(
                    description="News is outdated", severity="medium",
                    evidence=f"Newest article is from {newest}, {age} days before today ({today}); limit {settings.stale_news_days} days",
                    source="news",
                ))

    for name in ("fundamental", "technical", "news"):
        output = getattr(data, name)
        for gap in (output.data_gaps if output else []):
            items.append(RiskItem(description="Data gap reported by agent", severity="low", evidence=gap, source=name))
    return items


# ---------- scenarios and limitations ----------

def _scenarios(c: _Computed) -> list[Scenario]:
    if c.last_price is None or c.volatility is None:
        note = "Not enough price history to size this scenario."
        return [Scenario(name=n, description=note) for n in ("bull", "base", "bear")]
    last, v = c.last_price, c.volatility.annualized_percent / 100
    base_price = c.monte_carlo.bands["p50"] if c.monte_carlo else last
    bear_text = f"Price falls one annualized standard deviation ({c.volatility.annualized_percent:.1f}%) to about {last * (1 - v):.2f} over ~1 year."
    if c.drawdown and c.drawdown.percent < 0:
        bear_text += f" A repeat of the historical maximum drawdown ({c.drawdown.percent:.1f}%) would mean about {last * (1 + c.drawdown.percent / 100):.2f}."

    def change(price: float) -> float:
        return round((price / last - 1) * 100, 2)

    return [
        Scenario(name="bull", price=round(last * (1 + v), 2), change_percent=change(last * (1 + v)),
                 description=f"Price rises one annualized standard deviation ({c.volatility.annualized_percent:.1f}%) to about {last * (1 + v):.2f} over ~1 year."),
        Scenario(name="base", price=round(base_price, 2), change_percent=change(base_price),
                 description=f"The median simulated path ends near {base_price:.2f} over ~1 year, from a last close of {last:.2f}."),
        Scenario(name="bear", price=round(last * (1 - v), 2), change_percent=change(last * (1 - v)), description=bear_text),
    ]


def _limitations(c: _Computed, missing: list[RiskItem], used_fallback_prices: bool) -> list[str]:
    notes = [
        "Volatility, drawdown, VaR and the other metrics are calculated from historical prices and do not predict future moves.",
        "Scenarios and the Monte Carlo simulation assume future daily moves look like past ones; they are not forecasts.",
        *c.limitations,
    ]
    if missing:
        notes.append(f"{len(missing)} input(s) are missing or outdated; conclusions are less reliable.")
    if used_fallback_prices:
        notes.append("OHLCV input was absent; prices were taken from the fundamental agent's market data.")
    return notes


# ---------- entry point ----------

def run_risk_agent(
    data: RiskInput,
    llm_client: RiskLLMClient | None = None,
    settings: RiskSettings = risk_settings,
) -> RiskOutput:
    market = data.market or (data.fundamental.market if data.fundamental else "US")
    missing = _missing_or_outdated(data, settings)
    c = _compute_market_metrics(data, market, settings, missing)
    financial = _financial_risks(data, c)
    sector = _sector_risks(data)
    stances = agent_stances(data, financial)
    conflicts = stance_conflicts(stances) + _news_report_conflicts(data)
    score, breakdown = composite_score(
        volatility_percent=c.volatility.annualized_percent if c.volatility else None,
        max_drawdown_percent=c.drawdown.percent if c.drawdown else None,
        cvar_95_percent=c.tail.cvar_95_percent if c.tail else None,
        data=data, financial_risks=financial, sector_risks=sector, missing=missing, settings=settings,
    )
    level = risk_level_for(score, c.drawdown.percent if c.drawdown else None,
                           c.volatility.annualized_percent if c.volatility else None, settings)
    scenarios = _scenarios(c)
    limitation_notes = [TextBlock(text=t) for t in _limitations(c, missing, not data.ohlcv and _price_bars(data) is not None)]

    facts: dict[str, Any] = {
        "ticker": data.ticker,
        "market": market,
        "as_of": _utc(data.as_of).date().isoformat(),
        "last_price": _round(c.last_price),
        "last_price_date": c.last_date.isoformat() if c.last_date else None,
        "risk_score": score,
        "risk_level": level,
        "observations": c.volatility.observations if c.volatility else 0,
        "volatility_percent": c.volatility.annualized_percent if c.volatility else None,
        "max_drawdown_percent": c.drawdown.percent if c.drawdown else None,
        "current_drawdown_percent": c.drawdown.current_percent if c.drawdown else None,
        "returns_metrics": c.returns.model_dump() if c.returns else None,
        "tail_risk": c.tail.model_dump() if c.tail else None,
        "benchmark": c.benchmark.model_dump() if c.benchmark else None,
        "monte_carlo": c.monte_carlo.model_dump() if c.monte_carlo else None,
        "stress_tests": [s.model_dump() for s in c.stress],
        "agent_stances": stances.model_dump(),
        "conflict_count": len(conflicts),
        "missing_count": len(missing),
        "risks": [r.model_dump() for r in conflicts + financial + sector],
        "missing_or_outdated": [r.model_dump() for r in missing],
        "rule_based_scenarios": [s.model_dump() for s in scenarios],
        "limitations": [n.text for n in limitation_notes],
        "metric_definitions": list(rule_metric_explanations()),
    }
    executive_summary = rule_executive_summary(facts)
    key_risks = rule_key_risks(conflicts + financial + sector)
    explanations = rule_metric_explanations()
    status = "complete"

    if llm_client is None:
        limitation_notes.append(TextBlock(text="No LLM configured; all text is calculated from the data."))
    else:
        narrative, error = generate_llm_narrative(llm_client, facts)
        if narrative:
            executive_summary = TextBlock(text=narrative.executive_summary, basis="ai_interpretation")
            key_risks = [TextBlock(text=t, basis="ai_interpretation") for t in narrative.key_risks]
            explanations = {**explanations, **{k: TextBlock(text=v, basis="ai_interpretation")
                                               for k, v in narrative.metric_explanations.items() if k in explanations}}
            scenarios = apply_llm_scenarios(scenarios, narrative)
            limitation_notes.append(TextBlock(text=narrative.limitations_summary, basis="ai_interpretation"))
        else:
            status = "partial"
            limitation_notes.append(TextBlock(
                text=f"AI narrative unavailable after {1 + MAX_LLM_RETRIES} attempts ({error}); all text is calculated."
            ))

    return RiskOutput(
        ticker=data.ticker,
        market=market,
        as_of=_utc(data.as_of),
        last_price=_round(c.last_price),
        last_price_date=c.last_date,
        volatility=c.volatility,
        max_drawdown=c.drawdown,
        returns_metrics=c.returns,
        tail_risk=c.tail,
        distribution=c.distribution,
        benchmark=c.benchmark,
        drawdown_episodes=c.episodes,
        stress_tests=c.stress,
        monte_carlo=c.monte_carlo,
        risk_score=score,
        score_breakdown=breakdown,
        agent_stances=stances,
        sector_assessed=bool(data.fundamental and data.fundamental.sector),
        financial_risks=financial,
        sector_risks=sector,
        conflicts=conflicts,
        missing_or_outdated=missing,
        scenarios=scenarios,
        executive_summary=executive_summary,
        key_risks=key_risks,
        metric_explanations=explanations,
        limitations=[n.text for n in limitation_notes],
        limitation_notes=limitation_notes,
        chart_data=c.chart,
        risk_level=level,
        status=status,
    )
