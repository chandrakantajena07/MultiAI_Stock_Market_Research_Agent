import logging
import math
import re
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from datetime import date, datetime, timezone
from typing import Any, TypeVar
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import yfinance as yf

from .config import settings
from .data_cache import cached

from .schemas import (
    BenchmarkComparisonResponse,
    BenchmarkHorizonReturn,
    BenchmarkPoint,
    DataSourceInfo,
    MarketDataResponse,
    MarketInterval,
    OHLCVBar,
    QuoteResponse,
    StockSearchResponse,
    StockSearchResult,
    DataQualityReport,
)

logger = logging.getLogger(__name__)
Result = TypeVar("Result")
DATA_PROVIDER = "Yahoo Finance via yfinance"
ALLOWED_PERIODS = {"1d", "5d", "1mo", "3mo", "6mo", "1y", "2y", "5y", "10y", "ytd", "max"}
ALLOWED_INTERVALS = {"1m", "2m", "5m", "15m", "30m", "60m", "90m", "1h", "1d", "5d", "1wk", "1mo", "3mo"}
ALLOWED_MARKETS = {"US", "NSE", "BSE"}
TICKER_PATTERN = re.compile(r"^[A-Za-z0-9.^=&_-]{1,30}$")


class YFinanceError(RuntimeError):
    pass


def _call_provider(action: str, operation: Callable[[], Result]) -> Result:
    """Call Yahoo Finance with a timeout and bounded retries (backoff 1s, 2s...). Never invents data on failure."""
    attempts = 1 + max(0, settings.provider_retries)
    last_error: Exception | None = None
    for attempt in range(1, attempts + 1):
        pool = ThreadPoolExecutor(max_workers=1)
        future = pool.submit(operation)
        try:
            return future.result(timeout=settings.provider_timeout_seconds)
        except FutureTimeout:
            last_error = TimeoutError(f"no response within {settings.provider_timeout_seconds:g}s")
        except Exception as error:  # noqa: BLE001 - provider errors are reported as YFinanceError
            last_error = error
        finally:
            pool.shutdown(wait=False, cancel_futures=True)
        if attempt < attempts:
            time.sleep(2 ** (attempt - 1))
    logger.warning("Yahoo Finance failed while %s after %s attempt(s): %s", action, attempts,
                   type(last_error).__name__)
    if isinstance(last_error, TimeoutError):
        raise YFinanceError(f"Yahoo Finance did not respond in time while trying to {action}. Please try again.") \
            from last_error
    raise YFinanceError(f"Yahoo Finance could not {action}. Please try again later.") from last_error


def _source(ticker: str, retrieved_at: datetime) -> DataSourceInfo:
    return DataSourceInfo(
        provider=DATA_PROVIDER,
        url=f"https://finance.yahoo.com/quote/{ticker}/",
        retrieved_at=retrieved_at,
    )


def normalize_ticker(ticker: str, market: str) -> str:
    normalized_ticker = ticker.strip().upper()
    if not TICKER_PATTERN.fullmatch(normalized_ticker):
        raise ValueError("Enter a valid stock ticker symbol")
    if market not in ALLOWED_MARKETS:
        raise ValueError("Market must be US, NSE, or BSE")

    if market == "NSE":
        if normalized_ticker.endswith(".BO"):
            raise ValueError("A BSE ticker cannot be used with the NSE market")
        if not normalized_ticker.endswith(".NS"):
            normalized_ticker = f"{normalized_ticker}.NS"
    elif market == "BSE":
        if normalized_ticker.endswith(".NS"):
            raise ValueError("An NSE ticker cannot be used with the BSE market")
        if not normalized_ticker.endswith(".BO"):
            normalized_ticker = f"{normalized_ticker}.BO"
    elif normalized_ticker.endswith((".NS", ".BO")):
        raise ValueError("Select NSE or BSE for this ticker")

    return normalized_ticker


def _belongs_to_market(ticker: str, exchange: str | None, market: str) -> bool:
    symbol = ticker.upper()
    normalized_exchange = (exchange or "").upper()
    if market == "NSE":
        return symbol.endswith(".NS") or normalized_exchange in {"NSI", "NSE"}
    if market == "BSE":
        return symbol.endswith(".BO") or normalized_exchange in {"BSE", "BOM"}
    return not symbol.endswith((".NS", ".BO"))


@cached("search")
def search_stocks(query: str, market: str = "US", limit: int = 8) -> StockSearchResponse:
    normalized_query = query.strip()
    if len(normalized_query) < 2:
        raise ValueError("Search query must contain at least two characters")
    if market not in ALLOWED_MARKETS:
        raise ValueError("Market must be US, NSE, or BSE")

    search = _call_provider(
        "search for stocks",
        lambda: yf.Search(
            normalized_query,
            max_results=limit * 4 if market != "US" else limit,
            news_count=0,
            lists_count=0,
        ),
    )
    results: list[StockSearchResult] = []
    seen_tickers: set[str] = set()
    for quote in search.quotes:
        ticker = quote.get("symbol")
        if (
            not ticker
            or ticker in seen_tickers
            or not _belongs_to_market(ticker, quote.get("exchange"), market)
        ):
            continue
        seen_tickers.add(ticker)
        results.append(
            StockSearchResult(
                ticker=ticker,
                name=quote.get("shortname") or quote.get("longname") or ticker,
                exchange=quote.get("exchange"),
                quote_type=quote.get("quoteType"),
            )
        )
        if len(results) >= limit:
            break

    return StockSearchResponse(
        results=results,
        market=market,
        source=DATA_PROVIDER,
        retrieved_at=datetime.now(timezone.utc),
    )


def _number(value: Any) -> float | None:
    if value is None or isinstance(value, (str, bytes, bool)):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def _date(value: Any) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    date_method = getattr(value, "date", None)
    if date_method:
        parsed = date_method()
        if isinstance(parsed, date):
            return parsed
    return None


def _timestamp(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value
    converter = getattr(value, "to_pydatetime", None)
    if callable(converter):
        parsed = converter()
        return parsed if isinstance(parsed, datetime) else None
    return None


def build_market_data(
    ticker: str,
    info: dict[str, Any],
    period: str,
    history: Any,
    market: str = "US",
    interval: str = "1d",
) -> MarketDataResponse:
    if period not in ALLOWED_PERIODS:
        raise ValueError(f"Period must be one of: {', '.join(sorted(ALLOWED_PERIODS))}")
    if interval not in ALLOWED_INTERVALS:
        raise ValueError(f"Interval must be one of: {', '.join(sorted(ALLOWED_INTERVALS))}")
    if history is None or history.empty:
        raise YFinanceError(f"Yahoo Finance returned no historical price data for {ticker}.")

    warnings: list[str] = []
    duplicate_count = int(history.index.duplicated().sum())
    if duplicate_count:
        history = history[~history.index.duplicated(keep="last")]
        warnings.append(f"Removed {duplicate_count} duplicate price date(s).")

    bars: list[OHLCVBar] = []
    invalid_rows = 0
    missing_volume_rows = 0
    for index, row in history.sort_index().iterrows():
        day = _date(index)
        open_price = _number(row.get("Open"))
        high = _number(row.get("High"))
        low = _number(row.get("Low"))
        close = _number(row.get("Close"))
        if (
            day is None
            or open_price is None
            or high is None
            or low is None
            or close is None
            or low > high
            or low > min(open_price, close)
            or high < max(open_price, close)
        ):
            invalid_rows += 1
            continue

        volume_value = _number(row.get("Volume"))
        if volume_value is None:
            missing_volume_rows += 1
        elif volume_value < 0:
            invalid_rows += 1
            continue

        bars.append(
            OHLCVBar(
                date=day,
                timestamp=_timestamp(index),
                open=open_price,
                high=high,
                low=low,
                close=close,
                volume=int(volume_value) if volume_value is not None else None,
            )
        )

    if invalid_rows:
        warnings.append(f"Excluded {invalid_rows} invalid OHLCV row(s).")
    if missing_volume_rows:
        warnings.append(f"{missing_volume_rows} price row(s) had no volume value.")
    if not bars:
        raise YFinanceError(f"Yahoo Finance returned no valid historical price data for {ticker}.")

    retrieved_at = datetime.now(timezone.utc)
    return MarketDataResponse(
        ticker=ticker,
        market=market,
        company_name=info.get("shortName") or info.get("longName") or ticker,
        currency=info.get("currency"),
        exchange=info.get("exchangeName") or info.get("fullExchangeName"),
        period=period,
        interval=interval,
        prices=bars,
        warnings=warnings,
        source=_source(ticker, retrieved_at),
    )


@cached(lambda interval="1d", **_: "prices" if interval in ("1d", "5d", "1wk", "1mo", "3mo") else "intraday")
def fetch_market_data(
    ticker: str,
    period: str = "1y",
    market: str = "US",
    interval: MarketInterval = "1d",
) -> MarketDataResponse:
    normalized_ticker = normalize_ticker(ticker, market)
    if period not in ALLOWED_PERIODS:
        raise ValueError(f"Period must be one of: {', '.join(sorted(ALLOWED_PERIODS))}")
    if interval not in ALLOWED_INTERVALS:
        raise ValueError(f"Interval must be one of: {', '.join(sorted(ALLOWED_INTERVALS))}")

    stock = yf.Ticker(normalized_ticker)
    info = _call_provider(
        f"retrieve company information for {normalized_ticker}",
        stock.get_info,
    )
    if not isinstance(info, dict):
        info = {}
    history = _call_provider(
        f"retrieve historical prices for {normalized_ticker}",
        lambda: stock.history(
            period=period,
            auto_adjust=False,
            **({"interval": interval} if interval != "1d" else {}),
        ),
    )
    return build_market_data(normalized_ticker, info, period, history, market, interval)


@cached("quote")
def fetch_stock_quote(ticker: str, market: str = "US") -> QuoteResponse:
    normalized_ticker = normalize_ticker(ticker, market)
    stock = yf.Ticker(normalized_ticker)
    issues: list[str] = []
    field_reasons: dict[str, str] = {}
    cleaning_actions: list[str] = []

    try:
        info = _call_provider(
            f"retrieve quote information for {normalized_ticker}",
            stock.get_info,
        )
    except YFinanceError:
        info = {}
        issues.append("Quote/profile details could not be retrieved from Yahoo Finance.")
    if not isinstance(info, dict):
        info = {}
        issues.append("Yahoo Finance returned an invalid quote/profile response.")

    try:
        history = _call_provider(
            f"retrieve daily prices for {normalized_ticker}",
            lambda: stock.history(period="1y", auto_adjust=False),
        )
        if history is None or history.empty:
            history = None
    except YFinanceError:
        history = None
        issues.append("Daily price history is unavailable; derived volume and 52-week values may be missing.")

    sorted_history = history.sort_index() if history is not None else None
    latest = sorted_history.iloc[-1] if sorted_history is not None and not sorted_history.empty else None
    market_timezone = "America/New_York" if market == "US" else "Asia/Kolkata"
    complete_history = sorted_history
    market_state = info.get("marketState")
    if market_state == "REGULAR" and sorted_history is not None and not sorted_history.empty:
        try:
            local_date = datetime.now(ZoneInfo(market_timezone)).date()
            if _date(sorted_history.index[-1]) == local_date:
                complete_history = sorted_history.iloc[:-1]
                issues.append("The current session is open; live volume may be partial.")
        except ZoneInfoNotFoundError:
            logger.exception("Could not resolve exchange timezone %s while checking partial candles", market_timezone)

    last_price = _number(info.get("currentPrice")) or _number(info.get("regularMarketPrice"))
    previous_close = _number(info.get("regularMarketPreviousClose")) or _number(info.get("previousClose"))
    if last_price is None and latest is not None:
        last_price = _number(latest.get("Close"))
    if previous_close is None and sorted_history is not None and len(sorted_history) > 1:
        previous_close = _number(sorted_history.iloc[-2].get("Close"))

    day_change = _number(info.get("regularMarketChange"))
    if day_change is None and last_price is not None and previous_close is not None:
        day_change = last_price - previous_close
    day_change_percent = _number(info.get("regularMarketChangePercent"))
    if (
        day_change_percent is None
        and day_change is not None
        and previous_close is not None
        and previous_close != 0
    ):
        day_change_percent = day_change / previous_close * 100

    def quote_or_latest(*keys: str, history_key: str | None = None) -> float | None:
        for key in keys:
            value = _number(info.get(key))
            if value is not None:
                return value
        return _number(latest.get(history_key)) if latest is not None and history_key else None

    day_open = quote_or_latest("regularMarketOpen", "open", history_key="Open")
    day_high = quote_or_latest("regularMarketDayHigh", "dayHigh", history_key="High")
    day_low = quote_or_latest("regularMarketDayLow", "dayLow", history_key="Low")
    current_volume = quote_or_latest("regularMarketVolume", "volume", history_key="Volume")
    volume = int(current_volume) if current_volume is not None and current_volume >= 0 else None

    average_volume_20d: float | None = None
    history_high: float | None = None
    history_low: float | None = None
    if complete_history is not None and not complete_history.empty:
        if "Volume" in complete_history:
            volumes = complete_history["Volume"].dropna().tail(20)
            if len(volumes) == 20:
                average_volume_20d = float(volumes.mean())
                cleaning_actions.append("Calculated the 20-session average from the latest 20 daily volume records.")
        if "High" in complete_history:
            values = [_number(value) for value in complete_history["High"].dropna()]
            valid_values = [value for value in values if value is not None]
            history_high = max(valid_values) if valid_values else None
        if "Low" in complete_history:
            values = [_number(value) for value in complete_history["Low"].dropna()]
            valid_values = [value for value in values if value is not None]
            history_low = min(valid_values) if valid_values else None

    week_high = _number(info.get("fiftyTwoWeekHigh"))
    week_low = _number(info.get("fiftyTwoWeekLow"))
    if week_high is None and history_high is not None:
        week_high = history_high
        cleaning_actions.append("Used the high from returned one-year daily history because the quote omitted it.")
    if week_low is None and history_low is not None:
        week_low = history_low
        cleaning_actions.append("Used the low from returned one-year daily history because the quote omitted it.")

    week_position: float | None = None
    if last_price is not None and week_high is not None and week_low is not None and week_high > week_low:
        week_position = min(100.0, max(0.0, (last_price - week_low) / (week_high - week_low) * 100))
    volume_vs_average: float | None = None
    if volume is not None and average_volume_20d is not None and average_volume_20d > 0:
        volume_vs_average = (volume / average_volume_20d - 1) * 100

    retrieved_at = datetime.now(timezone.utc)
    try:
        exchange_local_time = datetime.now(ZoneInfo(market_timezone))
    except ZoneInfoNotFoundError:
        logger.exception("Could not resolve exchange timezone %s", market_timezone)
        exchange_local_time = None
        issues.append("Exchange-local time is unavailable because its timezone could not be resolved.")

    fields = {
        "company_name": (info.get("shortName") or info.get("longName"), "Company name was not provided by Yahoo Finance."),
        "exchange": (info.get("exchangeName") or info.get("fullExchangeName"), "Exchange name was not provided by Yahoo Finance."),
        "sector": (info.get("sector"), "Sector was not provided by Yahoo Finance."),
        "industry": (info.get("industry"), "Industry was not provided by Yahoo Finance."),
        "currency": (info.get("currency"), "Currency was not provided by Yahoo Finance."),
        "market_status": (info.get("marketState"), "Market status was not provided by Yahoo Finance."),
        "last_price": (last_price, "Current and historical price data were unavailable."),
        "day_change": (day_change, "Day change was not provided and could not be derived from available prices."),
        "day_change_percent": (day_change_percent, "Day-change percentage was not provided and could not be derived."),
        "previous_close": (previous_close, "Previous close was not provided by Yahoo Finance."),
        "open": (day_open, "Today's open was not provided by Yahoo Finance."),
        "day_high": (day_high, "Today's high was not provided by Yahoo Finance."),
        "day_low": (day_low, "Today's low was not provided by Yahoo Finance."),
        "fifty_two_week_high": (week_high, "A 52-week high was not available from quote data or one-year history."),
        "fifty_two_week_low": (week_low, "A 52-week low was not available from quote data or one-year history."),
        "volume": (volume, "Today's volume was not provided by Yahoo Finance."),
        "average_volume_20d": (average_volume_20d, "At least 20 daily volume records were not available."),
        "market_cap": (_number(info.get("marketCap")), "Market capitalization was not provided by Yahoo Finance."),
        "beta": (_number(info.get("beta")), "Beta was not provided by Yahoo Finance."),
    }
    for field_name, (value, reason) in fields.items():
        if value is None:
            field_reasons[field_name] = reason
    if week_position is None:
        field_reasons["fifty_two_week_position_percent"] = (
            "The current price and a valid 52-week range are required to calculate this position."
        )
    if volume_vs_average is None:
        field_reasons["volume_vs_average_percent"] = (
            "Current volume and a positive 20-session average are required for comparison."
        )
    market_status = {
        "REGULAR": "Open",
        "PRE": "Pre-market",
        "POST": "After-hours",
        "CLOSED": "Closed",
    }.get(market_state, market_state)
    if field_reasons:
        issues.append(f"{len(field_reasons)} quote field(s) are unavailable.")

    return QuoteResponse(
        ticker=normalized_ticker,
        market=market,
        company_name=fields["company_name"][0],
        exchange=fields["exchange"][0],
        sector=fields["sector"][0],
        industry=fields["industry"][0],
        currency=fields["currency"][0],
        market_status=market_status,
        exchange_local_time=exchange_local_time,
        last_price=last_price,
        day_change=day_change,
        day_change_percent=day_change_percent,
        previous_close=previous_close,
        open=day_open,
        day_high=day_high,
        day_low=day_low,
        fifty_two_week_high=week_high,
        fifty_two_week_low=week_low,
        fifty_two_week_position_percent=week_position,
        volume=volume,
        average_volume_20d=average_volume_20d,
        volume_vs_average_percent=volume_vs_average,
        market_cap=_number(info.get("marketCap")),
        beta=_number(info.get("beta")),
        data_quality=DataQualityReport(
            status="warnings" if issues else "ok",
            issues=issues,
            cleaning_actions=cleaning_actions,
            field_reasons=field_reasons,
        ),
        source=_source(normalized_ticker, retrieved_at),
    )


def build_benchmark_comparison(
    stock_data: MarketDataResponse,
    benchmark_data: MarketDataResponse,
) -> BenchmarkComparisonResponse:
    stock_closes = {bar.date: bar.close for bar in stock_data.prices}
    benchmark_closes = {bar.date: bar.close for bar in benchmark_data.prices}
    common_dates = sorted(stock_closes.keys() & benchmark_closes.keys())
    if not common_dates:
        raise YFinanceError("No matching trading dates were available for the stock and benchmark.")

    initial_stock = stock_closes[common_dates[0]]
    initial_benchmark = benchmark_closes[common_dates[0]]
    if initial_stock <= 0 or initial_benchmark <= 0:
        raise YFinanceError("Benchmark rebasing requires positive starting prices.")
    points = [
        BenchmarkPoint(
            date=day,
            stock_rebased=stock_closes[day] / initial_stock * 100,
            benchmark_rebased=benchmark_closes[day] / initial_benchmark * 100,
        )
        for day in common_dates
    ]

    returns: list[BenchmarkHorizonReturn] = []
    gaps: list[str] = []
    for horizon, sessions in (("1mo", 21), ("3mo", 63), ("6mo", 126), ("1y", 252)):
        if len(common_dates) <= sessions:
            reason = f"Requires at least {sessions + 1} aligned closes; {len(common_dates)} were available."
            returns.append(BenchmarkHorizonReturn(horizon=horizon, reason=reason))
            gaps.append(f"{horizon} relative return unavailable: {reason}")
            continue
        start = common_dates[-sessions - 1]
        stock_return = (stock_closes[common_dates[-1]] / stock_closes[start] - 1) * 100
        benchmark_return = (benchmark_closes[common_dates[-1]] / benchmark_closes[start] - 1) * 100
        returns.append(
            BenchmarkHorizonReturn(
                horizon=horizon,
                stock_return_percent=stock_return,
                benchmark_return_percent=benchmark_return,
                relative_strength_percent=stock_return - benchmark_return,
            )
        )

    benchmark_name = "Nifty 50" if stock_data.market in {"NSE", "BSE"} else "S&P 500"
    return BenchmarkComparisonResponse(
        ticker=stock_data.ticker,
        market=stock_data.market,
        benchmark_ticker=benchmark_data.ticker,
        benchmark_name=benchmark_name,
        period=stock_data.period,
        currency=stock_data.currency,
        points=points,
        returns=returns,
        data_gaps=gaps,
        sources=[stock_data.source, benchmark_data.source],
    )


def fetch_benchmark_comparison(
    ticker: str,
    period: str = "1y",
    market: str = "US",
) -> BenchmarkComparisonResponse:
    normalized_ticker = normalize_ticker(ticker, market)
    if period not in ALLOWED_PERIODS:
        raise ValueError(f"Period must be one of: {', '.join(sorted(ALLOWED_PERIODS))}")
    stock_data = fetch_market_data(normalized_ticker, period, market)
    benchmark_ticker = "^GSPC" if market == "US" else "^NSEI"
    return build_benchmark_comparison(stock_data, fetch_benchmark_prices(benchmark_ticker, period, market))


@cached("benchmark")
def fetch_benchmark_prices(benchmark_ticker: str, period: str = "1y", market: str = "US") -> MarketDataResponse:
    """Daily history for an index such as ^GSPC or ^NSEI (no exchange suffix is added)."""
    if period not in ALLOWED_PERIODS:
        raise ValueError(f"Period must be one of: {', '.join(sorted(ALLOWED_PERIODS))}")
    benchmark = yf.Ticker(benchmark_ticker)
    benchmark_history = _call_provider(
        f"retrieve benchmark history for {benchmark_ticker}",
        lambda: benchmark.history(period=period, auto_adjust=False),
    )
    return build_market_data(benchmark_ticker, {}, period, benchmark_history, market)
