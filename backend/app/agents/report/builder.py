"""Deterministic report assembly from the agents' outputs. No LLM. Every figure is copied from an agent output or
the collected market data; a row or sentence is left out when its value is missing, never estimated."""

from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from typing import Any

from pydantic import BaseModel

from .schemas import (
    DISCLAIMER,
    SECTION_ORDER,
    Block,
    KeyMetric,
    MetricRow,
    ReportConflict,
    ReportSection,
    ResearchReport,
    Tag,
)
from .sources import SourceRegistry

USABLE = ("success", "partial")
LABELS = {"fundamental": "Fundamental", "technical": "Technical", "news": "News", "risk": "Risk"}
MAX_CHART_POINTS = 260
MAX_ARTICLES = 6
MAX_SIGNALS = 6


@dataclass
class ReportInputs:
    task_id: int
    ticker: str
    market: str
    period: str | None = None
    question: str | None = None
    results: dict[str, BaseModel | None] = field(default_factory=dict)
    statuses: dict[str, str] = field(default_factory=dict)
    errors: dict[str, str] = field(default_factory=dict)
    conflicts: list[dict[str, Any]] = field(default_factory=list)
    market_data: Any = None  # MarketDataResponse
    plan_notes: list[str] = field(default_factory=list)


# ---------- formatting ----------

def _num(value: float | int | None, decimals: int = 2) -> str | None:
    if value is None:
        return None
    if isinstance(value, int) and not isinstance(value, bool):
        return f"{value:,}"
    return f"{value:,.{decimals}f}"


def _pct(value: float | None, decimals: int = 2) -> str | None:
    text = _num(value, decimals)
    return f"{text}%" if text is not None else None


def _big(value: float | None, currency: str | None) -> str | None:
    if value is None:
        return None
    for limit, suffix in ((1e12, "T"), (1e9, "B"), (1e6, "M")):
        if abs(value) >= limit:
            return f"{value / limit:,.2f}{suffix}" + (f" {currency}" if currency else "")
    return f"{value:,.0f}" + (f" {currency}" if currency else "")


def _day(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    return str(value)[:10]


def _get(obj: Any, path: str) -> Any:
    for part in path.split("."):
        if obj is None:
            return None
        obj = getattr(obj, part, None)
    return obj


def _row(rows: list[MetricRow], label: str, raw: Any, value: str | None, tag: Tag, source: int | None,
         period: str | None = None, method: str | None = None) -> None:
    """Adds a table row only when the value exists."""
    if raw is None or value is None:
        return
    rows.append(MetricRow(label=label, value=value, raw=raw if isinstance(raw, (int, float, str)) else str(raw),
                          period=period, tag=tag, source_ids=[source] if source else [], method=method))


def _ids(*ids: int | None) -> list[int]:
    return [i for i in dict.fromkeys(ids) if i]


# ---------- builder ----------

class ReportBuilder:
    def __init__(self, inputs: ReportInputs) -> None:
        self.inputs = inputs
        self.results = {k: v for k, v in inputs.results.items() if v is not None}
        self.registry = SourceRegistry()
        self.limitations: list[str] = []
        self.unavailable: dict[str, str] = {}
        self.fundamental = self.results.get("fundamental")
        self.technical = self.results.get("technical")
        self.news = self.results.get("news")
        self.risk = self.results.get("risk")
        self.market_data = inputs.market_data or getattr(self.fundamental, "market_data", None)
        self.currency = (getattr(self.fundamental, "currency", None) or getattr(self.market_data, "currency", None)
                         or getattr(self.technical, "currency", None))
        self.company = (getattr(self.fundamental, "company_name", None) or getattr(self.market_data, "company_name", None)
                        or getattr(self.technical, "company_name", None))
        prices = getattr(self.market_data, "prices", None) or []
        self.prices = prices
        # source numbering follows first citation: market data, statements, then news
        self.src_market = self.registry.add_provider(
            "market_data", f"Daily price history for {inputs.ticker}", getattr(self.market_data, "source", None)
        ) or self.registry.add_provider("market_data", f"Daily price history for {inputs.ticker}",
                                        getattr(self.technical, "source", None))
        self.src_fund = self.registry.add_provider(
            "financial_statements", f"Company profile and financial statements for {inputs.ticker}",
            getattr(self.fundamental, "source", None))
        self.src_news = self.registry.add_provider(
            "news_provider", f"News feed for {inputs.ticker}", getattr(self.news, "source", None))

    # ----- availability -----

    def _unavailable_reason(self, agent: str) -> str | None:
        status = self.inputs.statuses.get(agent)
        if self.results.get(agent) is not None:
            return None
        error = self.inputs.errors.get(agent)
        if error:
            reason = error
        elif status == "skipped":
            reason = "the agent was not run for this task"
        elif status == "failed":
            reason = "the agent failed"
        else:
            reason = f"no output (status: {status or 'missing'})"
        return reason

    def _gate(self, key: str, agent: str, title: str) -> ReportSection | None:
        reason = self._unavailable_reason(agent)
        if reason is None:
            return None
        label = {"fundamental": "Fundamental analysis", "technical": "Technical analysis",
                 "news": "News analysis", "risk": "Risk analysis"}[agent]
        notice = f"{label} unavailable: {reason}"
        self.unavailable[key] = notice
        return ReportSection(key=key, title=title, available=False, notice=notice)

    # ----- sections -----

    def overview(self, title: str) -> ReportSection:
        f, ticker = self.fundamental, self.inputs.ticker
        blocks: list[Block] = []
        rows: list[MetricRow] = []
        if f is not None:
            details = [part for part in (f.sector and f"sector {f.sector}", f.industry and f"industry {f.industry}",
                                         f.exchange and f"listed on {f.exchange}") if part]
            text = f"{f.company_name} ({ticker}, {self.inputs.market})"
            text += f": {', '.join(details)}." if details else "."
            blocks.append(Block(text=text, tag="FACT", source_ids=_ids(self.src_fund)))
            _row(rows, "Market capitalisation", f.metrics.market_cap, _big(f.metrics.market_cap, self.currency), "FACT",
                 self.src_fund, "latest available")
            _row(rows, "Sector", f.sector, f.sector, "FACT", self.src_fund)
            _row(rows, "Industry", f.industry, f.industry, "FACT", self.src_fund)
            _row(rows, "Currency", self.currency, self.currency, "FACT", self.src_fund)
        elif self.company:
            blocks.append(Block(text=f"{self.company} ({ticker}, {self.inputs.market}).", tag="FACT",
                                source_ids=_ids(self.src_market)))
        if self.prices:
            first, last = self.prices[0], self.prices[-1]
            blocks.append(Block(
                text=(f"Price history covers {len(self.prices):,} daily sessions from {_day(first.date)} to "
                      f"{_day(last.date)}; the last close was {_num(last.close)}"
                      f"{' ' + self.currency if self.currency else ''} on {_day(last.date)}."),
                tag="FACT", source_ids=_ids(self.src_market)))
            _row(rows, "Last close", last.close, _num(last.close), "FACT", self.src_market, _day(last.date))
        return ReportSection(key="overview", title=title, blocks=blocks, table=rows,
                             available=bool(blocks), notice=None if blocks else "Company overview unavailable: no "
                             "company or price data was collected")

    def executive_summary(self) -> list[Block]:
        """Rule-based summary. Each sentence only uses figures that exist."""
        blocks: list[Block] = []
        name = self.company or self.inputs.ticker
        if self.prices:
            last = self.prices[-1]
            blocks.append(Block(text=f"{name} ({self.inputs.ticker}) last closed at {_num(last.close)}"
                                     f"{' ' + self.currency if self.currency else ''} on {_day(last.date)}.",
                                tag="FACT", source_ids=_ids(self.src_market)))
        if self.fundamental is not None:
            m = self.fundamental.metrics
            parts = [p for p in (
                m.trailing_pe is not None and f"trailing P/E {_num(m.trailing_pe)}",
                m.return_on_equity_percent is not None and f"return on equity {_pct(m.return_on_equity_percent)}",
                m.revenue_growth_percent is not None and f"revenue growth {_pct(m.revenue_growth_percent)}",
                m.profit_margin_percent is not None and f"profit margin {_pct(m.profit_margin_percent)}",
            ) if p]
            if parts:
                blocks.append(Block(text=f"Reported fundamentals: {', '.join(parts)}.", tag="FACT",
                                    source_ids=_ids(self.src_fund)))
        if self.technical is not None:
            t = self.technical
            text = f"The rule-based technical trend is {t.trend}"
            if t.score is not None:
                text += f" (score {_num(t.score)})"
            if t.indicators.rsi_14 is not None:
                text += f", with RSI(14) at {_num(t.indicators.rsi_14)}"
            blocks.append(Block(text=text + ".", tag="CALCULATED", source_ids=_ids(self.src_market),
                                method="Technical agent rules over daily closes"))
        if self.news is not None:
            n = self.news
            blocks.append(Block(text=f"News sentiment is {n.sentiment.replace('_', ' ')} across {n.article_count} "
                                     f"article{'s' if n.article_count != 1 else ''}.",
                                tag="CALCULATED", source_ids=_ids(self.src_news),
                                method="Average of article sentiment scores"))
        if self.risk is not None:
            r = self.risk
            text = f"Risk is rated {r.risk_level}"
            if r.risk_score is not None:
                text += f" with a composite score of {_num(r.risk_score, 1)} out of 100"
            extra = []
            if r.volatility is not None:
                extra.append(f"annualized volatility {_pct(r.volatility.annualized_percent)}")
            if r.max_drawdown is not None:
                extra.append(f"maximum drawdown {_pct(r.max_drawdown.percent)}")
            text += f" ({', '.join(extra)})." if extra else "."
            blocks.append(Block(text=text, tag="CALCULATED", source_ids=_ids(self.src_market),
                                method="Risk agent: weighted 0-100 score"))
        if self.inputs.conflicts:
            count = len(self.inputs.conflicts)
            blocks.append(Block(text=f"The agents disagree in {count} place{'s' if count != 1 else ''}; see "
                                     f"Conflicting findings.", tag="CALCULATED",
                                method="Supervisor stance and cross-checks"))
        return blocks

    def fundamental_section(self, title: str) -> ReportSection:
        gated = self._gate("fundamental", "fundamental", title)
        if gated:
            return gated
        f = self.fundamental
        m, s = f.metrics, self.src_fund  # type: ignore[union-attr]
        rows: list[MetricRow] = []
        latest = "latest available"
        _row(rows, "Current price", m.current_price, _num(m.current_price), "FACT", s, latest)
        _row(rows, "Market capitalisation", m.market_cap, _big(m.market_cap, self.currency), "FACT", s, latest)
        _row(rows, "Trailing P/E", m.trailing_pe, _num(m.trailing_pe), "FACT", s, "trailing twelve months")
        _row(rows, "Price / book", m.price_to_book, _num(m.price_to_book), "FACT", s, latest)
        _row(rows, "Return on equity", m.return_on_equity_percent, _pct(m.return_on_equity_percent), "FACT", s, latest)
        _row(rows, "Profit margin", m.profit_margin_percent, _pct(m.profit_margin_percent), "FACT", s, latest)
        _row(rows, "Operating margin", m.operating_margin_percent, _pct(m.operating_margin_percent), "FACT", s, latest)
        _row(rows, "Debt / equity", m.debt_to_equity_percent, _pct(m.debt_to_equity_percent), "FACT", s, latest)
        _row(rows, "Current ratio", m.current_ratio, _num(m.current_ratio), "FACT", s, latest)
        _row(rows, "Net debt", m.net_debt, _big(m.net_debt, self.currency), "FACT", s, latest)
        periods = [p.period for p in f.historical_financials]  # type: ignore[union-attr]
        growth_period = f"{periods[0]} vs {periods[1]}" if len(periods) >= 2 else latest
        _row(rows, "Revenue growth", m.revenue_growth_percent, _pct(m.revenue_growth_percent), "FACT", s, growth_period)
        _row(rows, "Net income growth", m.net_income_growth_percent, _pct(m.net_income_growth_percent), "FACT", s,
             growth_period)
        blocks = [Block(text=finding, tag="CALCULATED", source_ids=_ids(s), method="Fundamental agent rule")
                  for finding in f.findings]  # type: ignore[union-attr]
        peers = [p.ticker for p in f.peer_comparisons]  # type: ignore[union-attr]
        if peers:
            blocks.append(Block(text=f"Peer group used for comparison: {', '.join(peers)}.", tag="FACT",
                                source_ids=_ids(s)))
        if not rows and not blocks:
            blocks.append(Block(text="The fundamental agent returned no reported metrics.", tag="FACT",
                                source_ids=_ids(s)))
        return ReportSection(key="fundamental", title=title, blocks=blocks, table=rows)

    def technical_section(self, title: str) -> ReportSection:
        gated = self._gate("technical", "technical", title)
        if gated:
            return gated
        t = self.technical
        i, s = t.indicators, self.src_market  # type: ignore[union-attr]
        day = _day(self.prices[-1].date) if self.prices else (_day(t.series[-1].date) if t.series else None)  # type: ignore[union-attr]
        rows: list[MetricRow] = []
        _row(rows, "Close", i.close, _num(i.close), "FACT", s, day)
        sma = "Simple moving average of daily closes, {} sessions"
        _row(rows, "SMA 20", i.sma_20, _num(i.sma_20), "CALCULATED", s, day, sma.format(20))
        _row(rows, "SMA 50", i.sma_50, _num(i.sma_50), "CALCULATED", s, day, sma.format(50))
        _row(rows, "SMA 200", i.sma_200, _num(i.sma_200), "CALCULATED", s, day, sma.format(200))
        ema = "Exponential moving average of daily closes, {} sessions"
        _row(rows, "EMA 12", i.ema_12, _num(i.ema_12), "CALCULATED", s, day, ema.format(12))
        _row(rows, "EMA 26", i.ema_26, _num(i.ema_26), "CALCULATED", s, day, ema.format(26))
        _row(rows, "RSI 14", i.rsi_14, _num(i.rsi_14), "CALCULATED", s, day, "Relative strength index, 14 sessions")
        _row(rows, "MACD", i.macd, _num(i.macd), "CALCULATED", s, day, "EMA 12 minus EMA 26")
        _row(rows, "MACD signal", i.macd_signal, _num(i.macd_signal), "CALCULATED", s, day, "EMA 9 of MACD")
        _row(rows, "ATR 14", getattr(i, "atr_14", None), _num(getattr(i, "atr_14", None)), "CALCULATED", s, day,
             "Average true range, 14 sessions")
        _row(rows, "Volatility (20 sessions)", i.volatility_20d_percent, _pct(i.volatility_20d_percent), "CALCULATED", s,
             day, "Annualized standard deviation of daily returns, 20 sessions")
        _row(rows, "Volatility (1 year)", i.volatility_1y_percent, _pct(i.volatility_1y_percent), "CALCULATED", s, day,
             "Annualized standard deviation of daily returns, 252 sessions")
        _row(rows, "Trend", t.trend, t.trend, "CALCULATED", s, day, "Technical agent rules")  # type: ignore[union-attr]
        _row(rows, "Technical score", t.score, _num(t.score), "CALCULATED", s, day, "Sum of weighted rule signals")  # type: ignore[union-attr]
        _row(rows, "Confidence", t.confidence_percent, _pct(t.confidence_percent, 0), "CALCULATED", s, day,  # type: ignore[union-attr]
             "Share of rule weight agreeing with the trend")
        blocks: list[Block] = []
        if t.summary:  # type: ignore[union-attr]
            blocks.append(Block(text=t.summary, tag="CALCULATED", source_ids=_ids(s), method="Technical agent rules"))  # type: ignore[union-attr]
        for signal in t.signals[:MAX_SIGNALS]:  # type: ignore[union-attr]
            blocks.append(Block(text=f"{signal.name} ({signal.direction}): {signal.detail}", tag="CALCULATED",
                                source_ids=_ids(s), method="Technical agent rule"))
        return ReportSection(key="technical", title=title, blocks=blocks, table=rows, charts=["price", "momentum"])

    def news_section(self, title: str) -> ReportSection:
        gated = self._gate("news", "news", title)
        if gated:
            return gated
        n, s = self.news, self.src_news
        rows: list[MetricRow] = []
        method = "News agent: lexicon sentiment score per article, averaged"
        _row(rows, "Sentiment", n.sentiment, n.sentiment.replace("_", " "), "CALCULATED", s, None, method)  # type: ignore[union-attr]
        _row(rows, "Sentiment score", n.sentiment_score, _num(n.sentiment_score), "CALCULATED", s, None, method)  # type: ignore[union-attr]
        _row(rows, "Articles analysed", n.article_count, _num(n.article_count), "FACT", s)  # type: ignore[union-attr]
        _row(rows, "Positive", n.positive_count, _num(n.positive_count), "CALCULATED", s, None, method)  # type: ignore[union-attr]
        _row(rows, "Neutral", n.neutral_count, _num(n.neutral_count), "CALCULATED", s, None, method)  # type: ignore[union-attr]
        _row(rows, "Negative", n.negative_count, _num(n.negative_count), "CALCULATED", s, None, method)  # type: ignore[union-attr]
        blocks: list[Block] = []
        notice = None
        if n.sentiment == "insufficient_data":  # type: ignore[union-attr]
            notice = "Too few articles to measure sentiment reliably; headlines are listed as found."
        for article in n.articles[:MAX_ARTICLES]:  # type: ignore[union-attr]
            sid = self.registry.add("news_article", article.title, url=article.url, provider=article.publisher,
                                    published_at=article.published_at,
                                    retrieved_at=getattr(n.source, "retrieved_at", None))  # type: ignore[union-attr]
            meta = ", ".join(p for p in (article.publisher, _day(article.published_at)) if p)
            blocks.append(Block(text=f"Headline: \"{article.title}\"" + (f" ({meta})." if meta else "."), tag="FACT",
                                source_ids=[sid]))
        for report in n.conflicting_reports:  # type: ignore[union-attr]
            first = self.registry.add("news_article", report.first_title, url=report.first_url,
                                      published_at=report.first_published_at)
            second = self.registry.add("news_article", report.second_title, url=report.second_url,
                                       published_at=report.second_published_at)
            blocks.append(Block(text=f"Possibly conflicting reports: {report.note}", tag="CALCULATED",
                                source_ids=[first, second], method="News agent: shared terms, opposite sentiment"))
        if not n.articles:  # type: ignore[union-attr]
            blocks.append(Block(text="The news feed returned no articles for this ticker.", tag="FACT", source_ids=_ids(s)))
        return ReportSection(key="news", title=title, blocks=blocks, table=rows, notice=notice, charts=["sentiment"])

    def risk_section(self, title: str) -> ReportSection:
        gated = self._gate("risk", "risk", title)
        if gated:
            return gated
        r, s = self.risk, self.src_market
        rows: list[MetricRow] = []
        vol, dd, ret, tail = r.volatility, r.max_drawdown, r.returns_metrics, r.tail_risk  # type: ignore[union-attr]
        _row(rows, "Risk score", r.risk_score, _num(r.risk_score, 1), "CALCULATED", s, None,  # type: ignore[union-attr]
             "Weighted 0-100 blend of volatility, drawdown, tail risk, fundamentals, news and data quality")
        _row(rows, "Risk level", r.risk_level, r.risk_level, "CALCULATED", s, None, "Risk score bands")  # type: ignore[union-attr]
        if vol is not None:
            _row(rows, "Annualized volatility", vol.annualized_percent, _pct(vol.annualized_percent), "CALCULATED", s,
                 vol.label or f"{vol.observations} daily returns", "Std dev of daily returns x sqrt(252)")
        if dd is not None:
            window = " to ".join(p for p in (_day(dd.peak_date), _day(dd.trough_date)) if p) or None
            _row(rows, "Maximum drawdown", dd.percent, _pct(dd.percent), "CALCULATED", s, window,
                 "Largest peak-to-trough fall of the close")
            _row(rows, "Current drawdown", dd.current_percent, _pct(dd.current_percent), "CALCULATED", s,
                 _day(r.last_price_date), "Last close vs highest close in the period")  # type: ignore[union-attr]
        if ret is not None:
            obs = f"{ret.observations} daily returns"
            _row(rows, "Annualized return", ret.annualized_return_percent, _pct(ret.annualized_return_percent),
                 "CALCULATED", s, obs, "Geometric mean daily return, annualized")
            _row(rows, "Sharpe ratio", ret.sharpe, _num(ret.sharpe), "CALCULATED", s, obs,
                 f"(Return - {_pct(ret.risk_free_rate_percent)} risk-free) / volatility")
            _row(rows, "Sortino ratio", ret.sortino, _num(ret.sortino), "CALCULATED", s, obs,
                 "(Return - risk-free) / downside deviation")
        if tail is not None:
            _row(rows, "VaR 95%", tail.var_95_percent, _pct(tail.var_95_percent), "CALCULATED", s, tail.horizon,
                 "Historical 5th percentile of daily returns")
            _row(rows, "CVaR 95%", tail.cvar_95_percent, _pct(tail.cvar_95_percent), "CALCULATED", s, tail.horizon,
                 "Mean of daily returns below the 95% VaR")
        if r.benchmark is not None:  # type: ignore[union-attr]
            b = r.benchmark  # type: ignore[union-attr]
            _row(rows, f"Beta vs {b.ticker}", b.beta, _num(b.beta), "CALCULATED", s, f"{b.observations} daily returns",
                 "Covariance with benchmark returns / benchmark variance")
        blocks: list[Block] = []
        if r.executive_summary is not None:  # type: ignore[union-attr]
            blocks.append(_text_block(r.executive_summary, s))  # type: ignore[union-attr]
        for item in [*r.financial_risks, *r.sector_risks]:  # type: ignore[union-attr]
            blocks.append(Block(text=f"{item.description} ({item.severity}): {item.evidence}", tag="CALCULATED",
                                source_ids=_ids(s), method=f"Risk agent rule ({item.source})"))
        return ReportSection(key="risk", title=title, blocks=blocks, table=rows, charts=["drawdown"])

    def conflicts_section(self, title: str) -> tuple[ReportSection, list[ReportConflict]]:
        conflicts: list[ReportConflict] = []
        blocks: list[Block] = []
        for item in self.inputs.conflicts:
            resolution = item.get("resolution")
            if isinstance(resolution, dict):
                resolution = resolution.get("summary")
            agents = [str(a) for a in item.get("agents") or []]
            conflict = ReportConflict(agents=agents, severity=item.get("severity"),
                                      title=str(item.get("title") or "Agents disagree"),
                                      explanation=item.get("explanation"), resolution=resolution)
            conflicts.append(conflict)
            text = f"{conflict.title} (agents: {', '.join(agents) or 'unknown'})."
            if conflict.explanation:
                text += f" {conflict.explanation}"
            blocks.append(Block(text=text, tag="CALCULATED", method="Supervisor stance comparison and cross-checks"))
        if not conflicts:
            blocks.append(Block(text="No disagreements were detected between the agents.", tag="CALCULATED",
                                method="Supervisor stance comparison and cross-checks"))
        return ReportSection(key="conflicts", title=title, blocks=blocks), conflicts

    def scenarios_section(self, title: str) -> ReportSection:
        gated = self._gate("scenarios", "risk", title)
        if gated:
            return gated
        r, s = self.risk, self.src_market
        rows: list[MetricRow] = []
        blocks: list[Block] = []
        for scenario in r.scenarios:  # type: ignore[union-attr]
            tag: Tag = "AI" if scenario.basis == "ai_interpretation" else "CALCULATED"
            value = " / ".join(v for v in (_num(scenario.price), _pct(scenario.change_percent)) if v)
            _row(rows, f"{scenario.name.capitalize()} case", scenario.price if scenario.price is not None
                 else scenario.change_percent, value or None, "CALCULATED", s, "1 year",
                 "Risk agent scenario from historical return distribution")
            blocks.append(Block(text=f"{scenario.name.capitalize()} case: {scenario.description}", tag=tag,
                                source_ids=_ids(s), method=None if tag == "AI" else "Risk agent scenario"))
        for stress in r.stress_tests:  # type: ignore[union-attr]
            _row(rows, f"Stress: {stress.name}", stress.price, f"{_num(stress.price)} ({_pct(stress.shock_percent, 1)})",
                 "CALCULATED", s, None, "Last close x (1 + shock)")
        if r.monte_carlo is not None:  # type: ignore[union-attr]
            mc = r.monte_carlo  # type: ignore[union-attr]
            blocks.append(Block(text=f"In {mc.paths:,} simulated paths over {mc.days} sessions, "
                                     f"{_pct(mc.prob_loss * 100, 1)} ended below the last close.",
                                tag="CALCULATED", source_ids=_ids(s),
                                method=f"Bootstrap Monte Carlo of daily returns, seed {mc.seed}"))
        if not rows and not blocks:
            blocks.append(Block(text="The risk agent produced no scenarios for this period.", tag="CALCULATED",
                                source_ids=_ids(s), method="Risk agent"))
        return ReportSection(key="scenarios", title=title, blocks=blocks, table=rows)

    def collect_limitations(self) -> list[str]:
        items: list[str] = []
        for agent in ("fundamental", "technical", "news"):
            output = self.results.get(agent)
            for gap in getattr(output, "data_gaps", None) or []:
                items.append(f"{LABELS[agent]}: {gap}")
        if self.risk is not None:
            for item in self.risk.missing_or_outdated:
                items.append(f"Risk: {item.description}")
            for text in self.risk.limitations:
                items.append(f"Risk: {text}")
        for note in self.inputs.plan_notes:
            items.append(f"Supervisor: {note}")
        for notice in self.unavailable.values():
            items.append(notice)
        if len(self.prices) and len(self.prices) < 200:
            items.append(f"Only {len(self.prices)} daily prices were available; long-window indicators may be empty.")
        items.append("All metrics are computed from historical data; past behaviour does not predict future prices.")
        return list(dict.fromkeys(items))

    def charts(self) -> dict[str, Any]:
        charts: dict[str, Any] = {}
        if self.technical is not None:
            series = self.technical.chart_data or self.technical.series
            keep = ("close", "sma_20", "sma_50", "sma_200", "ema_12", "ema_26", "rsi_14", "macd", "macd_signal",
                    "macd_histogram")
            charts["price"] = [{"date": _day(p.date), **{k: getattr(p, k, None) for k in keep}}
                               for p in series[-MAX_CHART_POINTS:]]
        elif self.prices:
            charts["price"] = [{"date": _day(p.date), "close": p.close} for p in self.prices[-MAX_CHART_POINTS:]]
        if self.risk is not None and self.risk.chart_data.dates:
            data = self.risk.chart_data
            charts["drawdown"] = [{"date": d, "drawdown": v} for d, v in
                                  list(zip(data.dates, data.drawdown))[-MAX_CHART_POINTS:]]
        if self.news is not None:
            charts["sentiment"] = {"positive": self.news.positive_count, "neutral": self.news.neutral_count,
                                   "negative": self.news.negative_count}
        return charts

    def key_metrics(self) -> list[KeyMetric]:
        f, t, r = self.fundamental, self.technical, self.risk
        price = self.prices[-1].close if self.prices else (t.indicators.close if t else None)
        items = [
            KeyMetric(label="Price", value=_num(price), tag="FACT", source_ids=_ids(self.src_market)),
            KeyMetric(label="P/E", value=_num(f.metrics.trailing_pe) if f else None, tag="FACT",
                      source_ids=_ids(self.src_fund)),
            KeyMetric(label="ROE", value=_pct(f.metrics.return_on_equity_percent) if f else None, tag="FACT",
                      source_ids=_ids(self.src_fund)),
            KeyMetric(label="RSI 14", value=_num(t.indicators.rsi_14) if t else None, tag="CALCULATED",
                      source_ids=_ids(self.src_market)),
            KeyMetric(label="Volatility", value=_pct(r.volatility.annualized_percent) if r and r.volatility else None,
                      tag="CALCULATED", source_ids=_ids(self.src_market)),
            KeyMetric(label="Max drawdown", value=_pct(r.max_drawdown.percent) if r and r.max_drawdown else None,
                      tag="CALCULATED", source_ids=_ids(self.src_market)),
            KeyMetric(label="Risk level", value=r.risk_level if r else None, tag="CALCULATED",
                      source_ids=_ids(self.src_market)),
        ]
        return items

    def build(self) -> ResearchReport:
        titles = dict(SECTION_ORDER)
        summary = self.executive_summary()
        sections: dict[str, ReportSection] = {
            "overview": self.overview(titles["overview"]),
            "executive_summary": ReportSection(key="executive_summary", title=titles["executive_summary"],
                                               blocks=summary),
            "fundamental": self.fundamental_section(titles["fundamental"]),
            "technical": self.technical_section(titles["technical"]),
            "news": self.news_section(titles["news"]),
            "risk": self.risk_section(titles["risk"]),
        }
        sections["conflicts"], conflicts = self.conflicts_section(titles["conflicts"])
        sections["scenarios"] = self.scenarios_section(titles["scenarios"])
        limitations = self.collect_limitations()
        sections["limitations"] = ReportSection(
            key="limitations", title=titles["limitations"],
            blocks=[Block(text=text, tag="CALCULATED", method="Data checks by the agents and supervisor")
                    for text in limitations])
        sources = self.registry.sources
        sections["sources"] = ReportSection(
            key="sources", title=titles["sources"],
            blocks=[Block(text=f"{ref.title}" + (f", {ref.provider}" if ref.provider else "")
                          + (f", published {_day(ref.published_at)}" if ref.published_at else "")
                          + (f", retrieved {_day(ref.retrieved_at)}" if ref.retrieved_at else "") + ".",
                          tag="FACT", source_ids=[ref.id]) for ref in sources])
        sections["disclaimer"] = ReportSection(key="disclaimer", title=titles["disclaimer"], notice=DISCLAIMER)
        as_of = _day(self.prices[-1].date) if self.prices else (
            _day(self.risk.last_price_date) if self.risk is not None and self.risk.last_price_date else None)
        return ResearchReport(
            task_id=self.inputs.task_id, ticker=self.inputs.ticker, company_name=self.company,
            market=self.inputs.market, period=self.inputs.period, question=self.inputs.question, as_of=as_of,
            generated_at=datetime.now(timezone.utc), status="complete", executive_summary=summary,
            key_metrics=self.key_metrics(), sections=[sections[key] for key, _ in SECTION_ORDER],
            conflicts=conflicts, sources=sources, limitations=limitations, unavailable=dict(self.unavailable),
            charts=self.charts(),
        )


def _text_block(block: Any, source: int | None) -> Block:
    tag: Tag = "AI" if getattr(block, "basis", "calculated") == "ai_interpretation" else "CALCULATED"
    return Block(text=block.text, tag=tag, source_ids=_ids(source), method=None if tag == "AI" else "Risk agent rules")


def build_report(inputs: ReportInputs) -> ResearchReport:
    return ReportBuilder(inputs).build()
