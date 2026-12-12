import { useEffect, useRef, useState } from "react";
import { formatMoney, formatNumber, formatPercent, formatPrice } from "./format.js";
import { request } from "./api.js";

export const researchTabs = [
  { id: "overview", label: "Overview" },
  { id: "technical", label: "Technical" },
  { id: "fundamentals", label: "Fundamentals" },
  { id: "news", label: "News & Sentiment" },
  { id: "risk", label: "Risk" },
  { id: "report", label: "Report" },
  { id: "sources", label: "Sources" },
];

export function NewsSentimentPanel({ ticker, market }) {
  const [analysis, setAnalysis] = useState(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);
  const [refreshKey, setRefreshKey] = useState(0);

  useEffect(() => {
    let active = true;
    setLoading(true);
    setError("");
    setAnalysis(null);
    request("/api/research/news", {
      method: "POST",
      body: JSON.stringify({ ticker, market, limit: 10 }),
    })
      .then((result) => { if (active) setAnalysis(result); })
      .catch((requestError) => { if (active) setError(requestError.message); })
      .finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, [ticker, market, refreshKey]);

  const score = analysis?.sentiment_score;
  const sentimentLabel = analysis?.sentiment === "insufficient_data"
    ? "Insufficient data"
    : analysis?.sentiment;

  return (
    <section id="research-panel-news" role="tabpanel" aria-labelledby="research-tab-news" className="news-dashboard">
      <div className="result-card news-summary">
        <div>
          <p className="eyebrow">NEWS & SENTIMENT</p>
          <h3>{ticker} recent headlines</h3>
          <p className="muted">Headline and summary wording is scored with a small, explainable word list.</p>
        </div>
        <button
          className="ghost-button"
          type="button"
          disabled={loading}
          onClick={() => setRefreshKey((key) => key + 1)}
        >
          {loading ? "Loading..." : "Refresh news"}
        </button>
        {analysis && (
          <div className="news-sentiment-overview" aria-live="polite">
            <span className={`sentiment-badge ${analysis.sentiment}`}>
              {sentimentLabel}
            </span>
            <strong>{score == null ? "—" : `${Math.round(score * 100)} / 100`}</strong>
            <span>{analysis.article_count} article{analysis.article_count === 1 ? "" : "s"}</span>
            <span>Positive {analysis.positive_count} · Neutral {analysis.neutral_count} · Negative {analysis.negative_count}</span>
          </div>
        )}
      </div>

      {loading && <p className="muted" role="status">Retrieving recent news...</p>}
      {error && <p className="error" role="alert">News analysis could not be loaded: {error}</p>}
      {analysis?.data_gaps.map((gap) => <p className="muted" key={gap}>{gap}</p>)}
      {analysis?.conflicting_reports?.length > 0 && (
        <section className="result-card news-conflicts" aria-label="Potentially conflicting news coverage">
          <h3>Potentially conflicting coverage</h3>
          <ul>
            {analysis.conflicting_reports.map((conflict, index) => (
              <li key={`${conflict.first_title}-${conflict.second_title}-${index}`}>
                <div className="news-conflict-headlines">
                  <span className="news-conflict-item">
                    {conflict.first_url
                      ? <a href={conflict.first_url} target="_blank" rel="noreferrer">{conflict.first_title}</a>
                      : conflict.first_title}
                    <time dateTime={conflict.first_published_at || undefined}>
                      {conflict.first_published_at
                        ? `Published ${new Date(conflict.first_published_at).toLocaleString()}`
                        : "Publication date unavailable"}
                    </time>
                  </span>
                  <span aria-hidden="true"> ↔ </span>
                  <span className="news-conflict-item">
                    {conflict.second_url
                      ? <a href={conflict.second_url} target="_blank" rel="noreferrer">{conflict.second_title}</a>
                      : conflict.second_title}
                    <time dateTime={conflict.second_published_at || undefined}>
                      {conflict.second_published_at
                        ? `Published ${new Date(conflict.second_published_at).toLocaleString()}`
                        : "Publication date unavailable"}
                    </time>
                  </span>
                </div>
                <small>Shared terms: {conflict.shared_terms.join(", ")}</small>
                <p>{conflict.note}</p>
              </li>
            ))}
          </ul>
        </section>
      )}
      {analysis?.articles.length > 0 && (
        <div className="news-article-list">
          {analysis.articles.map((article, index) => (
            <article className="result-card news-article" key={article.url || `${article.title}-${index}`}>
              <div className="news-article-heading">
                <span className={`sentiment-badge ${article.sentiment}`}>{article.sentiment}</span>
                {(article.event_types || []).map((eventType) => (
                  <span className="event-type-badge" key={eventType}>{eventType}</span>
                ))}
                <span>{article.publisher || "Publisher unavailable"}</span>
                <time dateTime={article.published_at || undefined}>
                  {article.published_at ? new Date(article.published_at).toLocaleString() : "Publication time unavailable"}
                </time>
              </div>
              <h4>
                {article.url
                  ? <a href={article.url} target="_blank" rel="noreferrer">{article.title}</a>
                  : article.title}
              </h4>
              <p>{article.summary || "The source did not provide a summary; open the linked article for details."}</p>
              {article.investor_relevance && (
                <p className="news-investor-relevance"><strong>Why it may matter:</strong> {article.investor_relevance}</p>
              )}
              {article.uncertainty_indicators?.length > 0 && (
                <p className="news-uncertainty">
                  <strong>Uncertainty language:</strong> {article.uncertainty_indicators.join(", ")}.
                  {" "}These are wording cues, not confirmation that a claim is unverified.
                </p>
              )}
              <small>Article tone score: {Math.round(article.sentiment_score * 100)} / 100</small>
            </article>
          ))}
        </div>
      )}
      {analysis && (
        <p className="source-note">
          Source: <a href={analysis.source.url} target="_blank" rel="noreferrer">{analysis.source.provider}</a>.
          Retrieved {new Date(analysis.source.retrieved_at).toLocaleString()}.
          {" "}{analysis.methodology}
        </p>
      )}
    </section>
  );
}

const severityBadge = { high: "negative", medium: "neutral", low: "" };
const levelBadge = { high: "negative", medium: "neutral", low: "positive" };

function RiskItemList({ title, items, empty }) {
  return (
    <section className="result-card risk-list" aria-label={title}>
      <h3>{title} <span className="muted">({items.length})</span></h3>
      {items.length === 0 ? <p className="muted">{empty}</p> : (
        <ul>
          {items.map((item, index) => (
            <li key={`${item.description}-${index}`}>
              <div className="risk-item-heading">
                <span className={`sentiment-badge ${severityBadge[item.severity]}`}>{item.severity}</span>
                <strong>{item.description}</strong>
                <span className="event-type-badge">{item.source}</span>
              </div>
              <p>{item.evidence}</p>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

export function RiskPanel({ ticker, market }) {
  const [analysis, setAnalysis] = useState(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);
  const [refreshKey, setRefreshKey] = useState(0);

  useEffect(() => {
    let active = true;
    setLoading(true);
    setError("");
    setAnalysis(null);
    request("/api/research/risk", {
      method: "POST",
      body: JSON.stringify({ ticker, market, period: "1y" }),
    })
      .then((result) => { if (active) setAnalysis(result); })
      .catch((requestError) => { if (active) setError(requestError.message); })
      .finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, [ticker, market, refreshKey]);

  const vol = analysis?.volatility;
  const dd = analysis?.max_drawdown;
  const day = (value) => (value ? new Date(value).toLocaleDateString() : "—");

  return (
    <section id="research-panel-risk" role="tabpanel" aria-labelledby="research-tab-risk" className="news-dashboard">
      <div className="result-card news-summary">
        <div>
          <p className="eyebrow">RISK ANALYSIS</p>
          <h3>{ticker} risk assessment</h3>
          <p className="muted">Volatility and drawdown are calculated in code; risks and conflicts come from fixed rules over the other agents' results.</p>
        </div>
        <button className="ghost-button" type="button" disabled={loading} onClick={() => setRefreshKey((key) => key + 1)}>
          {loading ? "Loading..." : "Refresh risk"}
        </button>
        {analysis && (
          <div className="news-sentiment-overview" aria-live="polite">
            <span className={`sentiment-badge ${levelBadge[analysis.risk_level]}`}>{analysis.risk_level} risk</span>
            <span>Volatility (1y) <strong>{vol ? `${vol.annualized_percent.toFixed(1)}%` : "—"}</strong></span>
            <span>Max drawdown <strong>{dd ? `${dd.percent.toFixed(1)}%` : "—"}</strong></span>
            {dd?.peak_date && <span>{day(dd.peak_date)} → {day(dd.trough_date)}</span>}
            {analysis.status !== "complete" && <span className="sentiment-badge neutral">{analysis.status}</span>}
          </div>
        )}
      </div>

      {loading && <p className="muted" role="status">Running fundamental, technical and news agents, then the risk agent...</p>}
      {error && <p className="error" role="alert">Risk analysis could not be loaded: {error}</p>}
      {analysis && (
        <>
          <RiskItemList title="Conflicting findings" items={analysis.conflicts} empty="The agents' findings do not contradict each other." />
          <RiskItemList title="Financial risks" items={analysis.financial_risks} empty="No financial risk rule was triggered." />
          <RiskItemList title="Sector risks" items={analysis.sector_risks} empty="No sector risk rule was triggered." />
          <RiskItemList title="Missing or outdated information" items={analysis.missing_or_outdated} empty="All inputs were present and current." />
          <section className="result-card risk-list" aria-label="Scenarios">
            <h3>Scenarios</h3>
            <ul>
              {analysis.scenarios.map((scenario) => (
                <li key={scenario.name}>
                  <div className="risk-item-heading">
                    <span className={`sentiment-badge ${{ bull: "positive", base: "", bear: "negative" }[scenario.name]}`}>{scenario.name}</span>
                    <span className="event-type-badge">{scenario.basis === "llm" ? "AI-written" : "rule-based"}</span>
                  </div>
                  <p>{scenario.description}</p>
                </li>
              ))}
            </ul>
          </section>
          <section className="result-card risk-list" aria-label="Limitations">
            <h3>Uncertainty and limitations</h3>
            <ul>{analysis.limitations.map((note) => <li key={note}><p>{note}</p></li>)}</ul>
          </section>
          <p className="source-note">Generated {new Date(analysis.generated_at).toLocaleString()}.</p>
        </>
      )}
    </section>
  );
}

const peerColumns = [
  { key: "market_cap", label: "Market cap", format: (value, analysis) => formatMoney(value, analysis.currency, analysis.market) },
  { key: "trailing_pe", label: "P/E", format: (value, analysis) => formatNumber(value, analysis.market) },
  { key: "price_to_book", label: "P/B", format: (value, analysis) => formatNumber(value, analysis.market) },
  { key: "return_on_equity_percent", label: "ROE", format: (value, analysis) => formatPercent(value, false, analysis.market) },
  { key: "profit_margin_percent", label: "Profit margin", format: (value, analysis) => formatPercent(value, false, analysis.market) },
  { key: "debt_to_equity_percent", label: "Debt/equity", format: (value, analysis) => formatPercent(value, false, analysis.market) },
];

function median(values) {
  const sorted = values.filter(Number.isFinite).sort((a, b) => a - b);
  if (!sorted.length) return null;
  const middle = Math.floor(sorted.length / 2);
  return sorted.length % 2 ? sorted[middle] : (sorted[middle - 1] + sorted[middle]) / 2;
}
export function PeerComparisonTable({ analysis }) {
  const [sort, setSort] = useState({ key: "market_cap", direction: "desc" });
  const selected = {
    ticker: analysis.ticker,
    company_name: analysis.company_name,
    ...analysis.metrics,
  };
  const peers = analysis.peer_comparisons || [];

  if (!peers.length) {
    return <p className="muted">Peer data unavailable. See the data gaps above for provider limitations.</p>;
  }

  const sortedPeers = [...peers].sort((a, b) => {
    const first = a[sort.key];
    const second = b[sort.key];
    if (!Number.isFinite(first)) return Number.isFinite(second) ? 1 : 0;
    if (!Number.isFinite(second)) return -1;
    return (first - second) * (sort.direction === "asc" ? 1 : -1);
  });
  const medianRow = Object.fromEntries(
    peerColumns.map(({ key }) => [key, median(peers.map((peer) => peer[key]))]),
  );
  const extrema = Object.fromEntries(peerColumns.map(({ key }) => {
    const present = peers.map((peer) => peer[key]).filter(Number.isFinite);
    return [key, {
      low: present.length ? Math.min(...present) : null,
      high: present.length ? Math.max(...present) : null,
    }];
  }));
  const updateSort = (key) => setSort((current) => ({
    key,
    direction: current.key === key && current.direction === "asc" ? "desc" : "asc",
  }));

  const renderCells = (row) => peerColumns.map((column) => {
    const value = row[column.key];
    const edge = extrema[column.key];
    const className = Number.isFinite(value)
      ? value === edge.low ? "peer-value-low" : value === edge.high ? "peer-value-high" : ""
      : "";
    return (
      <td
        key={column.key}
        className={className}
        title={Number.isFinite(value) ? undefined : "Provider did not return this value."}
      >
        {column.format(value, analysis)}
      </td>
    );
  });

  return (
    <>
      <p className="peer-median-note">
        Column extremes are highlighted for comparison, not as investment recommendations.
        The median uses returned peers only; it is not a provider-reported sector median.
      </p>
      <div className="table-scroll">
        <table>
          <thead>
            <tr>
              <th scope="col">Company</th>
              {peerColumns.map((column) => (
                <th
                  key={column.key}
                  scope="col"
                  aria-sort={sort.key === column.key ? (sort.direction === "asc" ? "ascending" : "descending") : "none"}
                >
                  <button
                    className="peer-sort-button"
                    type="button"
                    onClick={() => updateSort(column.key)}
                    aria-label={`Sort by ${column.label}`}
                  >
                    {column.label}{sort.key === column.key ? (sort.direction === "asc" ? " ↑" : " ↓") : ""}
                  </button>
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            <tr className="subject-company" aria-label="Selected company, pinned">
              <td>{selected.company_name} ({selected.ticker})</td>
              {renderCells(selected)}
            </tr>
            {sortedPeers.map((peer) => (
              <tr key={peer.ticker}>
                <td>{peer.company_name} ({peer.ticker})</td>
                {renderCells(peer)}
              </tr>
            ))}
            <tr className="peer-median-row">
              <th scope="row">Returned-peer median</th>
              {renderCells(medianRow)}
            </tr>
          </tbody>
        </table>
      </div>
    </>
  );
}

function missingReason(quote, field, fallback) {
  return quote?.data_quality?.field_reasons?.[field] || fallback || "Provider did not return this value.";
}

function HeaderValue({ value, reason }) {
  return <span title={reason || undefined}>{value ?? "—"}</span>;
}

function exchangeTime(value, market) {
  if (!value) return "—";
  return new Intl.DateTimeFormat(undefined, {
    timeZone: market === "US" ? "America/New_York" : "Asia/Kolkata",
    dateStyle: "medium",
    timeStyle: "medium",
  }).format(new Date(value));
}

export function StockHeader({
  analysis,
  quote,
  quoteLoading,
  quoteError,
  watchlistNames,
  watchlistName,
  onWatchlistNameChange,
  onSave,
  onRefresh,
  onExport,
  onPrint,
  onCompare,
  onToggleQuality,
  showDataQuality,
  busy,
}) {
  const currency = quote?.currency || analysis.currency;
  const market = analysis.market;
  const reason = (field) => missingReason(quote, field);
  const statusLabels = {
    REGULAR: "Open",
    PRE: "Pre-market",
    POST: "After-hours",
    CLOSED: "Closed",
  };
  const status = statusLabels[quote?.market_status] || quote?.market_status;
  const rangePosition = quote?.fifty_two_week_position_percent;

  return (
    <header className="stock-header">
      <div className="stock-heading">
        <div>
          <p className="eyebrow">{quote?.exchange || analysis.exchange || market} · {analysis.ticker}</p>
          <h2>{quote?.company_name || analysis.company_name || analysis.ticker}</h2>
          <p className="stock-classification">
            {[quote?.sector || analysis.sector, quote?.industry || analysis.industry, currency]
              .filter(Boolean).join(" · ") || "Company classification unavailable"}
          </p>
        </div>
        <div className="stock-header-actions">
          <span className={`market-status ${status ? "available" : "unavailable"}`} title={reason("market_status")}>
            {status || "Market status unavailable"}
          </span>
          <span className="exchange-clock">
            {quote?.exchange_local_time
              ? `Exchange local time: ${exchangeTime(quote.exchange_local_time, market)}`
              : "Exchange time unavailable"}
          </span>
          <button className="ghost-button" type="button" disabled={quoteLoading} onClick={onRefresh}>
            {quoteLoading ? "Refreshing..." : "Refresh"}
          </button>
          <button className="ghost-button" type="button" onClick={onExport}>Export Markdown</button>
          <button className="ghost-button" type="button" onClick={onPrint}>Print / PDF</button>
          <button className="ghost-button" type="button" onClick={onCompare}>Compare peers</button>
        </div>
      </div>

      {quoteError && <p className="partial-failure" role="status">Quote unavailable: {quoteError}</p>}
      {quoteLoading && !quote && <p className="muted" role="status">Loading quote snapshot...</p>}

      <div className="quote-grid" aria-label="Stock quote snapshot">
        <div className="quote-primary">
          <span>Last price</span>
          <strong><HeaderValue value={formatPrice(quote?.last_price, currency, market)} reason={reason("last_price")} /></strong>
          <small className={quote?.day_change > 0 ? "positive" : quote?.day_change < 0 ? "negative" : ""}>
            {quote?.day_change > 0 ? "Up" : quote?.day_change < 0 ? "Down" : "Change"}
            {" "}
            <HeaderValue value={quote?.day_change == null ? "—" : formatPrice(quote.day_change, currency, market)} reason={reason("day_change")} />
            {" · "}
            <HeaderValue value={formatPercent(quote?.day_change_percent, true, market)} reason={reason("day_change_percent")} />
          </small>
        </div>
        <QuoteMetric label="Previous close" value={formatPrice(quote?.previous_close, currency, market)} reason={reason("previous_close")} />
        <QuoteMetric label="Open" value={formatPrice(quote?.open, currency, market)} reason={reason("open")} />
        <QuoteMetric label="Day high / low" value={`${quote?.day_high == null ? "—" : formatPrice(quote.day_high, currency, market)} / ${quote?.day_low == null ? "—" : formatPrice(quote.day_low, currency, market)}`} reason={`${reason("day_high")} ${reason("day_low")}`} />
        <div className="quote-range" title={`${reason("fifty_two_week_low")} ${reason("fifty_two_week_high")}`}>
          <div className="quote-metric-label">
            <span>52-week range</span>
            <span>{quote?.fifty_two_week_low == null ? "—" : formatPrice(quote.fifty_two_week_low, currency, market)} – {quote?.fifty_two_week_high == null ? "—" : formatPrice(quote.fifty_two_week_high, currency, market)}</span>
          </div>
          <div
            className="range-track"
            role="img"
            aria-label={rangePosition == null ? "52-week range position unavailable" : `Price is at ${formatPercent(rangePosition, false, market)} of the reported 52-week range`}
            title={reason("fifty_two_week_position_percent")}
          >
            {rangePosition != null && <span style={{ left: `${rangePosition}%` }} />}
          </div>
          <small>{rangePosition == null ? "Position unavailable" : `${formatPercent(rangePosition, false, market)} of range`}</small>
        </div>
        <QuoteMetric label="Volume / 20-day avg." value={`${quote?.volume == null ? "—" : formatNumber(quote.volume, market, 0)} / ${quote?.average_volume_20d == null ? "—" : formatNumber(quote.average_volume_20d, market, 0)}`} reason={`${reason("volume")} ${reason("average_volume_20d")}`} />
        <QuoteMetric label="Volume vs average" value={formatPercent(quote?.volume_vs_average_percent, true, market)} reason={reason("volume_vs_average_percent")} />
        <QuoteMetric label="Market cap" value={formatMoney(quote?.market_cap, currency, market)} reason={reason("market_cap")} />
        <QuoteMetric label="Beta" value={formatNumber(quote?.beta, market)} reason={reason("beta")} />
      </div>

      <div className="stock-header-footer">
        <label>
          Watchlist
          <select value={watchlistName} onChange={(event) => onWatchlistNameChange(event.target.value)} aria-label="Select watchlist">
            <option value="My Watchlist">My Watchlist</option>
            {watchlistNames.filter((name) => name !== "My Watchlist").map((name) => (
              <option key={name} value={name}>{name}</option>
            ))}
          </select>
        </label>
        <button className="ghost-button" type="button" disabled={busy} onClick={onSave}>Save to watchlist</button>
        <span className="header-timestamp">
          As of {quote?.source?.retrieved_at
            ? new Date(quote.source.retrieved_at).toLocaleString()
            : new Date(analysis.source.retrieved_at).toLocaleString()}
          {" · "}{quote?.source?.provider || analysis.source.provider}
        </span>
        <button
          className={`quality-badge ${quote?.data_quality?.status === "warnings" || quoteError ? "warning" : ""}`}
          type="button"
          aria-expanded={showDataQuality}
          title="Open data-quality report"
          onClick={onToggleQuality}
        >
          Data quality: {quote?.data_quality?.status === "warnings" || quoteError
            ? `Warnings (${quote?.data_quality?.issues?.length || 1})`
            : quoteLoading ? "Loading" : quote ? "OK" : "Unavailable"}
        </button>
      </div>
    </header>
  );
}

function QuoteMetric({ label, value, reason }) {
  return (
    <div className="quote-metric">
      <span>{label}</span>
      <strong><HeaderValue value={value} reason={reason} /></strong>
    </div>
  );
}

export function DataQualityDrawer({ quote, open, onClose }) {
  if (!open) return null;
  const issues = quote?.data_quality?.issues || [];
  const fieldReasons = Object.entries(quote?.data_quality?.field_reasons || {});
  const actions = quote?.data_quality?.cleaning_actions || [];
  return (
    <aside className="quality-drawer" aria-label="Data quality report">
      <div className="section-heading">
        <div><p className="eyebrow">DATA QUALITY</p><h3>Quote report</h3></div>
        <button className="ghost-button" type="button" onClick={onClose}>Close</button>
      </div>
      {issues.length ? <ul>{issues.map((item) => <li key={item}>{item}</li>)}</ul> : <p>No quote-quality issues were reported.</p>}
      {fieldReasons.length > 0 && (
        <details>
          <summary>Unavailable fields and reasons</summary>
          <ul>{fieldReasons.map(([field, detail]) => <li key={field}><strong>{field}:</strong> {detail}</li>)}</ul>
        </details>
      )}
      {actions.length > 0 && (
        <div><h4>Cleaning and derivations applied</h4><ul>{actions.map((item) => <li key={item}>{item}</li>)}</ul></div>
      )}
      {quote?.source && <p className="source-note">Retrieved {new Date(quote.source.retrieved_at).toLocaleString()} from <a href={quote.source.url} target="_blank" rel="noreferrer">{quote.source.provider}</a>.</p>}
    </aside>
  );
}

export function ResearchOverview({ analysis, analysisType, quote, onSelectTab }) {
  const takeaways = [];
  if (quote?.day_change_percent != null) {
    takeaways.push({
      tag: "Calculated",
      metric: "Quote · day_change_percent",
      text: `The reported day change is ${formatPercent(quote.day_change_percent, true, analysis.market)}.`,
    });
  }
  if (analysisType === "technical") {
    takeaways.push({
      tag: "Calculated",
      metric: "Technical rules · weighted score",
      text: `${analysis.trend[0].toUpperCase()}${analysis.trend.slice(1)} trend from ${analysis.score_breakdown?.length || 0} evaluated rules; agreement confidence ${formatPercent(analysis.confidence_percent, false, analysis.market)}.`,
    });
    (analysis.signals || []).slice(0, 3).forEach((signal) => takeaways.push({
      tag: "Calculated",
      metric: signal.rule_id || signal.name,
      text: `${signal.name}: ${signal.direction}. ${signal.detail}`,
    }));
  } else {
    (analysis.findings || []).slice(0, Math.max(0, 5 - takeaways.length)).forEach((finding) => takeaways.push({
      tag: "Calculated",
      metric: "Fundamental findings",
      text: finding,
    }));
  }

  return (
    <div className="overview-content">
      <div className="metric-grid overview-snapshots">
        <SnapshotCard
          title="Technical trend"
          available={analysisType === "technical"}
          primary={analysisType === "technical" ? `${analysis.trend} · ${formatPercent(analysis.confidence_percent, false, analysis.market)} confidence` : "Not run"}
          detail={analysisType === "technical" ? `${analysis.score_breakdown?.length || 0} evaluated rules` : "Run Technical analysis to populate this summary."}
          onOpen={() => onSelectTab("technical")}
        />
        <SnapshotCard
          title="Fundamental health"
          available={analysisType === "fundamental"}
          primary={analysisType === "fundamental" ? "Available metrics shown in Fundamentals" : "Not run"}
          detail={analysisType === "fundamental" ? `${analysis.peer_comparisons?.length || 0} same-industry peers with returned data` : "Run Fundamentals to populate this summary."}
          onOpen={() => onSelectTab("fundamentals")}
        />
        <SnapshotCard
          title="52-week position"
          available={quote?.fifty_two_week_position_percent != null}
          primary={quote?.fifty_two_week_position_percent == null ? "—" : formatPercent(quote.fifty_two_week_position_percent, false, analysis.market)}
          detail={quote?.fifty_two_week_low != null && quote?.fifty_two_week_high != null
            ? `${formatPrice(quote.fifty_two_week_low, quote.currency, analysis.market)} – ${formatPrice(quote.fifty_two_week_high, quote.currency, analysis.market)}`
            : missingReason(quote, "fifty_two_week_position_percent")}
        />
        <SnapshotCard
          title="20-period volatility"
          available={analysisType === "technical" && analysis.indicators.volatility_20d_percent != null}
          primary={analysisType === "technical" ? formatPercent(analysis.indicators.volatility_20d_percent, false, analysis.market) : "—"}
          detail="Annualized historical close-to-close volatility; not a forecast."
          onOpen={() => onSelectTab("technical")}
        />
      </div>

      <section className="result-card agreement-panel">
        <h3>Technical and fundamental agreement</h3>
        <p>
          {analysisType === "technical"
            ? "Only technical evidence is available in this report. Fundamental agreement cannot be assessed until a fundamental analysis is run."
            : "Only fundamental evidence is available in this report. Technical agreement cannot be assessed until a technical analysis is run."}
        </p>
        <button type="button" className="ghost-button" onClick={() => onSelectTab(analysisType === "technical" ? "fundamentals" : "technical")}>
          Run the other analysis
        </button>
      </section>

      <section className="result-card">
        <h3>Key takeaways</h3>
        {takeaways.length ? (
          <ul className="takeaway-list">
            {takeaways.slice(0, 6).map((item, index) => (
              <li key={`${item.metric}-${index}`}>
                <span className="takeaway-tag">{item.tag}</span>
                <span>{item.text}</span>
                <small>Evidence: {item.metric}</small>
              </li>
            ))}
          </ul>
        ) : <p>No takeaways can be shown because provider metrics were unavailable.</p>}
      </section>

      <p className="dashboard-disclaimer">
        Technical indicators describe historical market conditions and are not guaranteed predictions. Not financial advice.
      </p>
    </div>
  );
}

function SnapshotCard({ title, primary, detail, available, onOpen }) {
  return (
    <button className={`metric-card snapshot-card ${available ? "" : "unavailable"}`} type="button" onClick={onOpen}>
      <span>{title}</span>
      <strong>{primary}</strong>
      <small>{detail}</small>
    </button>
  );
}

function readTechnicalSettings(analysis) {
  const defaults = {
    period: analysis.period || "1y",
    interval: analysis.interval || "1d",
    chartType: "candlestick",
    logScale: false,
    overlays: { sma20: true, sma50: true, sma200: false, ema12: false, ema26: false, bollinger: true, volume: true },
    explanationMode: "plain",
  };
  try {
    const saved = JSON.parse(localStorage.getItem("stockResearchTechnicalSettings") || "null");
    return saved ? {
      ...defaults,
      ...saved,
      period: defaults.period,
      interval: defaults.interval,
      overlays: { ...defaults.overlays, ...saved.overlays },
    } : defaults;
  } catch {
    return defaults;
  }
}

export function TechnicalDashboard({ analysis, busy, onRunAnalysis }) {
  const [settings, setSettings] = useState(() => readTechnicalSettings(analysis));
  const [chartError, setChartError] = useState("");
  const [settingsError, setSettingsError] = useState("");
  const data = analysis.chart_data?.length ? analysis.chart_data : analysis.series;
  const indicators = analysis.indicators;

  useEffect(() => {
    try {
      localStorage.setItem("stockResearchTechnicalSettings", JSON.stringify(settings));
    } catch (error) {
      setSettingsError(`Chart settings could not be saved in this browser: ${error.message}`);
    }
  }, [settings]);

  function updateSetting(name, value) {
    setSettings((current) => ({ ...current, [name]: value }));
  }

  function toggleOverlay(name) {
    setSettings((current) => ({
      ...current,
      overlays: { ...current.overlays, [name]: !current.overlays[name] },
    }));
  }

  function changePeriod(nextPeriod) {
    setSettings((current) => {
      const intradayIntervals = ["1m", "2m", "5m", "15m", "30m", "60m", "90m", "1h"];
      const usingIntraday = intradayIntervals.includes(current.interval);
      const interval = nextPeriod === "1d" && !usingIntraday
        ? "5m"
        : !["1d", "5d"].includes(nextPeriod) && usingIntraday
          ? "1d"
          : current.interval;
      return { ...current, period: nextPeriod, interval };
    });
  }

  function distanceFromPrice(value) {
    if (value == null || !indicators.close) return "—";
    return formatPercent((indicators.close / value - 1) * 100, true, analysis.market);
  }
  const rsiZone = indicators.rsi_14 == null
    ? "Unavailable"
    : indicators.rsi_14 >= 70 ? "Overbought (>= 70)" : indicators.rsi_14 <= 30 ? "Oversold (<= 30)" : "Neutral zone";

  return (
    <div className="technical-dashboard">
      <section className="result-card technical-controls" aria-label="Technical chart controls">
        <div className="technical-control-row">
          <label>Timeframe
            <select value={settings.period} onChange={(event) => changePeriod(event.target.value)}>
              <option value="1d">1D</option><option value="5d">1W</option><option value="1mo">1M</option>
              <option value="3mo">3M</option><option value="6mo">6M</option><option value="1y">1Y</option>
              <option value="5y">5Y</option><option value="max">Max</option>
            </select>
          </label>
          <label>Interval
            <select value={settings.interval} onChange={(event) => updateSetting("interval", event.target.value)}>
              <option value="1m">1 minute</option><option value="2m">2 minutes</option>
              <option value="5m">5 minutes</option><option value="15m">15 minutes</option><option value="1h">1 hour</option>
              <option value="1d">Daily</option><option value="1wk">Weekly</option><option value="1mo">Monthly</option>
            </select>
          </label>
          <label>Chart type
            <select value={settings.chartType} onChange={(event) => updateSetting("chartType", event.target.value)}>
              <option value="candlestick">Candlestick</option><option value="line">Line</option>
            </select>
          </label>
          <label className="checkbox-control">
            <input type="checkbox" checked={settings.logScale} onChange={(event) => updateSetting("logScale", event.target.checked)} />
            Log scale
          </label>
          <button
            className="primary-button"
            type="button"
            disabled={busy}
            onClick={() => onRunAnalysis(analysis.ticker, analysis.market, "technical", settings.period, settings.interval)}
          >
            {busy ? "Updating..." : "Update chart"}
          </button>
        </div>
        <fieldset className="overlay-controls">
          <legend>Overlays</legend>
          {[
            ["sma20", "SMA 20"], ["sma50", "SMA 50"], ["sma200", "SMA 200"],
            ["ema12", "EMA 12"], ["ema26", "EMA 26"], ["bollinger", "Bollinger Bands"], ["volume", "Volume"],
          ].map(([key, label]) => (
            <label key={key}><input type="checkbox" checked={settings.overlays[key]} onChange={() => toggleOverlay(key)} />{label}</label>
          ))}
          <label title="No deterministic support/resistance levels are currently returned by the backend.">
            <input type="checkbox" disabled />Support/resistance unavailable
          </label>
        </fieldset>
        <p className="control-hint">Some providers restrict intraday history. Unsupported period/interval combinations return an explicit error.</p>
      </section>

      <section className="result-card technical-overview">
        <div className={`trend-badge ${analysis.trend}`}>{analysis.trend} trend</div>
        <p>{analysis.summary}</p>
        <p className="muted">Rule-agreement confidence describes evaluated-rule consistency, not a probability or forecast.</p>
      </section>

      <TechnicalPlot data={data} settings={settings} analysis={analysis} onError={setChartError} />
      {chartError && <p className="partial-failure" role="status">{chartError}</p>}
      {settingsError && <p className="partial-failure" role="status">{settingsError}</p>}
      <BenchmarkPanel analysis={analysis} />

      <div className="metric-grid technical-metrics">
        <TechnicalMetric label="Latest close" value={formatPrice(indicators.close, analysis.currency, analysis.market)} />
        {[20, 50, 200].map((period) => {
          const value = indicators[`sma_${period}`];
          return <TechnicalMetric key={period} label={`SMA ${period}`} value={formatPrice(value, analysis.currency, analysis.market)} detail={`${distanceFromPrice(value)} from price`} />;
        })}
        <TechnicalMetric label="EMA 12 / EMA 26" value={`${formatPrice(indicators.ema_12, analysis.currency, analysis.market)} / ${formatPrice(indicators.ema_26, analysis.currency, analysis.market)}`} />
        <TechnicalMetric label="RSI 14" value={indicators.rsi_14 == null ? "—" : formatNumber(indicators.rsi_14, analysis.market)} detail={rsiZone} />
        <TechnicalMetric label="MACD / signal / histogram" value={`${formatNumber(indicators.macd, analysis.market)} / ${formatNumber(indicators.macd_signal, analysis.market)} / ${formatNumber(indicators.macd_histogram, analysis.market)}`} />
        <TechnicalMetric label="Bollinger %B / bandwidth" value={`${formatNumber(indicators.bollinger_percent_b, analysis.market)} / ${formatPercent(indicators.bollinger_bandwidth_percent, false, analysis.market)}`} />
        <TechnicalMetric label="ATR 14" value={formatPrice(indicators.atr_14, analysis.currency, analysis.market)} />
        <TechnicalMetric label="20-period annualized volatility" value={formatPercent(indicators.volatility_20d_percent, false, analysis.market)} />
        <TechnicalMetric label="1-year annualized volatility" value={formatPercent(indicators.volatility_1y_percent, false, analysis.market)} reason="Requires at least 253 daily candles; unavailable for non-daily intervals." />
        <TechnicalMetric label="Volume / 20-period average" value={`${indicators.volume == null ? "—" : formatNumber(indicators.volume, analysis.market, 0)} / ${indicators.volume_sma_20 == null ? "—" : formatNumber(indicators.volume_sma_20, analysis.market, 0)}`} />
        <TechnicalMetric label="Volume vs average" value={formatPercent(indicators.volume_vs_average_percent, true, analysis.market)} />
        <TechnicalMetric label="20-session low / high" value="—" reason="Support and resistance levels are not currently computed by the backend." />
      </div>

      <section className="result-card rules-panel">
        <div className="section-heading">
          <div><h3>Rule score and evidence</h3><p className="muted">Score: {analysis.score == null ? "—" : formatNumber(analysis.score, analysis.market)} · confidence {formatPercent(analysis.confidence_percent, false, analysis.market)}</p></div>
        </div>
        {analysis.score_breakdown?.length ? (
          <div className="table-scroll">
            <table aria-label="Technical rule evidence and weights">
              <thead><tr><th>Rule</th><th>Triggered</th><th>Direction</th><th>Evidence</th><th>Weight</th></tr></thead>
              <tbody>{analysis.score_breakdown.map((rule) => (
                <tr key={rule.rule_id}>
                  <td>{rule.name}<small className="rule-id">{rule.rule_id}</small></td>
                  <td>{rule.triggered ? "Yes" : "No"}</td>
                  <td><span className={`direction-text ${rule.direction}`}>{rule.direction}</span></td>
                  <td>{rule.evidence}</td><td>{formatNumber(rule.weight, analysis.market)}</td>
                </tr>
              ))}</tbody>
            </table>
          </div>
        ) : <p>No rules could be evaluated for the available history.</p>}
        {analysis.trend === "mixed" && <p className="partial-failure">Mixed: evaluated rules disagree or have equal directional support. Conflicting rules remain listed above.</p>}
      </section>

      <section className="result-card explanation-panel">
        <div className="section-heading">
          <div><h3>Explanation</h3><p className="muted">Deterministic fallback; no LLM explanation was returned.</p></div>
          <label>Detail
            <select value={settings.explanationMode} onChange={(event) => updateSetting("explanationMode", event.target.value)}>
              <option value="plain">Plain language</option><option value="detailed">Detailed</option>
            </select>
          </label>
        </div>
        {(analysis.score_breakdown || []).map((rule) => (
          <p key={rule.rule_id}>
            <span className="takeaway-tag">Calculated</span>{" "}
            {settings.explanationMode === "plain"
              ? `${rule.direction[0].toUpperCase()}${rule.direction.slice(1)}: ${rule.name}. `
              : `${rule.name} (${rule.direction}, weight ${formatNumber(rule.weight, analysis.market)}): `}
            {rule.evidence} <small>[{rule.rule_id}]</small>
          </p>
        ))}
        <p className="dashboard-disclaimer">Technical indicators describe historical market conditions and are not guaranteed predictions. Not financial advice.</p>
      </section>

      {(analysis.data_gaps.length > 0 || analysis.warnings.length > 0) && (
        <section className="result-card">
          <h3>Data gaps and limitations</h3>
          <ul>{[...analysis.data_gaps, ...analysis.warnings].map((item) => <li key={item}>{item}</li>)}</ul>
        </section>
      )}
      <p className="source-note">
        Source: <a href={analysis.source.url} target="_blank" rel="noreferrer">{analysis.source.provider}</a>.
        Retrieved {new Date(analysis.source.retrieved_at).toLocaleString()}.
      </p>
    </div>
  );
}

function TechnicalMetric({ label, value, detail, reason }) {
  const isUnavailable = value == null || value === "—" || value.includes("—");
  return (
    <div className="metric-card" title={reason || (isUnavailable ? "Unavailable from the returned data; see data gaps for indicator-specific requirements." : undefined)}>
      <span>{label}</span><strong>{value ?? "—"}</strong>
      {detail && <small>{detail}</small>}
    </div>
  );
}

function BenchmarkPanel({ analysis }) {
  const [period, setPeriod] = useState("1y");
  const [comparison, setComparison] = useState(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);

  useEffect(() => {
    let active = true;
    setLoading(true);
    setError("");
    request(`/api/stocks/${encodeURIComponent(analysis.ticker)}/benchmark?period=${period}&market=${analysis.market}`)
      .then((result) => { if (active) setComparison(result); })
      .catch((requestError) => { if (active) setError(requestError.message); })
      .finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, [analysis.ticker, analysis.market, period]);

  const points = comparison?.points || [];
  const width = 900;
  const height = 280;
  const padding = { top: 24, right: 24, bottom: 42, left: 68 };
  const values = points.flatMap((point) => [point.stock_rebased, point.benchmark_rebased]);
  const min = values.length ? Math.min(...values) : 0;
  const max = values.length ? Math.max(...values) : 100;
  const range = max - min || 1;
  const x = (index) => padding.left + index / Math.max(points.length - 1, 1) * (width - padding.left - padding.right);
  const y = (value) => padding.top + (max - value) / range * (height - padding.top - padding.bottom);
  const pathFor = (key) => points.map((point, index) => `${index ? "L" : "M"}${x(index).toFixed(1)},${y(point[key]).toFixed(1)}`).join(" ");

  return (
    <section className="result-card benchmark-panel">
      <div className="section-heading">
        <div><h3>Benchmark-relative performance</h3><p className="muted">Both series are rebased to 100 on their first common trading date.</p></div>
        <label>History
          <select value={period} onChange={(event) => setPeriod(event.target.value)}>
            <option value="1y">1 year</option><option value="5y">5 years</option><option value="max">Maximum available</option>
          </select>
        </label>
      </div>
      {loading && <p className="muted" role="status">Loading benchmark comparison...</p>}
      {error && <p className="partial-failure" role="status">Benchmark comparison unavailable: {error}</p>}
      {comparison && !error && (
        <>
          {points.length > 1 ? (
            <figure className="benchmark-chart" aria-label={`${analysis.ticker} compared with ${comparison.benchmark_name}, rebased to 100`}>
              <svg viewBox={`0 0 ${width} ${height}`} role="img" aria-label={`Line chart comparing ${analysis.ticker} and ${comparison.benchmark_name}`}>
                {[0, 1, 2, 3].map((step) => {
                  const yValue = padding.top + step / 3 * (height - padding.top - padding.bottom);
                  return <line key={step} x1={padding.left} x2={width - padding.right} y1={yValue} y2={yValue} className="chart-gridline" />;
                })}
                <path d={pathFor("stock_rebased")} className="benchmark-line stock" />
                <path d={pathFor("benchmark_rebased")} className="benchmark-line index" />
                <text x="8" y="18" className="benchmark-axis-label">Rebased value (start = 100)</text>
                <text x={width / 2} y={height - 6} textAnchor="middle" className="benchmark-axis-label">Date</text>
              </svg>
              <figcaption className="chart-legend">
                <span><i className="chart-legend-mark stock" />{analysis.ticker}</span>
                <span><i className="chart-legend-mark index" />{comparison.benchmark_name} ({comparison.benchmark_ticker})</span>
                <span>{points[0].date} – {points[points.length - 1].date}</span>
              </figcaption>
            </figure>
          ) : <p>No overlapping trading dates were returned.</p>}
          <div className="table-scroll">
            <table aria-label="Benchmark returns and relative strength">
              <thead><tr><th>Horizon</th><th>{analysis.ticker} return</th><th>{comparison.benchmark_name} return</th><th>Relative strength</th></tr></thead>
              <tbody>{comparison.returns.map((row) => (
                <tr key={row.horizon} title={row.reason || undefined}>
                  <td>{row.horizon}</td>
                  <td>{formatPercent(row.stock_return_percent, true, analysis.market)}</td>
                  <td>{formatPercent(row.benchmark_return_percent, true, analysis.market)}</td>
                  <td>{formatPercent(row.relative_strength_percent, true, analysis.market)}</td>
                </tr>
              ))}</tbody>
            </table>
          </div>
          {comparison.data_gaps.length > 0 && <ul>{comparison.data_gaps.map((gap) => <li key={gap}>{gap}</li>)}</ul>}
          <p className="source-note">
            Sources: {comparison.sources.map((source) => (
              <span key={source.url}><a href={source.url} target="_blank" rel="noreferrer">{source.provider}</a> ({new Date(source.retrieved_at).toLocaleString()}) </span>
            ))}
          </p>
        </>
      )}
    </section>
  );
}

function TechnicalPlot({ data, settings, analysis, onError }) {
  const elementRef = useRef(null);
  useEffect(() => {
    const element = elementRef.current;
    if (!element || !data.length) return undefined;
    let active = true;
    let plotly = null;
    import("plotly.js-dist-min").then(({ default: Plotly }) => {
    if (!active) return;
    plotly = Plotly;
    const x = data.map((point) => point.timestamp || point.date);
    const traces = [];
    if (settings.chartType === "candlestick") {
      traces.push({
        type: "candlestick",
        x,
        open: data.map((point) => point.open),
        high: data.map((point) => point.high),
        low: data.map((point) => point.low),
        close: data.map((point) => point.close),
        name: "OHLC",
        xaxis: "x",
        yaxis: "y",
        increasing: { line: { color: "#12b76a" } },
        decreasing: { line: { color: "#f04438" } },
        hovertemplate: "Date %{x}<br>Open %{open}<br>High %{high}<br>Low %{low}<br>Close %{close}<extra></extra>",
      });
    } else {
      traces.push({
        type: "scatter",
        mode: "lines",
        x,
        y: data.map((point) => point.close),
        name: "Close",
        xaxis: "x",
        yaxis: "y",
        line: { color: "#475467", width: 2 },
        hovertemplate: "Date %{x}<br>Close %{y}<extra></extra>",
      });
    }

    const overlays = [
      ["sma20", "sma_20", "SMA 20", "#465fff"],
      ["sma50", "sma_50", "SMA 50", "#12b76a"],
      ["sma200", "sma_200", "SMA 200", "#f79009"],
      ["ema12", "ema_12", "EMA 12", "#7a5af8"],
      ["ema26", "ema_26", "EMA 26", "#f04438"],
      ["bollinger", "bollinger_upper", "Bollinger upper", "#9e77ed"],
      ["bollinger", "bollinger_middle", "Bollinger middle", "#b692f6"],
      ["bollinger", "bollinger_lower", "Bollinger lower", "#9e77ed"],
    ];
    overlays.forEach(([toggle, key, name, color]) => {
      if (settings.overlays[toggle]) {
        traces.push({
          type: "scatter",
          mode: "lines",
          x,
          y: data.map((point) => point[key]),
          name,
          xaxis: "x",
          yaxis: "y",
          connectgaps: false,
          line: { color, width: 1.3, dash: name.startsWith("Bollinger") ? "dot" : "solid" },
          hovertemplate: `${name} %{y}<extra></extra>`,
        });
      }
    });

    if (settings.overlays.volume) {
      traces.push({
        type: "bar",
        x,
        y: data.map((point) => point.volume),
        name: "Volume",
        xaxis: "x2",
        yaxis: "y2",
        marker: { color: "#667085", opacity: 0.6 },
        hovertemplate: "Volume %{y:,}<extra></extra>",
      });
    }
    traces.push({
      type: "scatter",
      mode: "lines",
      x,
      y: data.map((point) => point.rsi_14),
      name: "RSI (14)",
      xaxis: "x3",
      yaxis: "y3",
      connectgaps: false,
      line: { color: "#465fff", width: 1.6 },
      hovertemplate: "RSI %{y:.2f}<extra></extra>",
    });
    traces.push({
      type: "scatter",
      mode: "lines",
      x,
      y: data.map((point) => point.macd),
      name: "MACD",
      xaxis: "x4",
      yaxis: "y4",
      connectgaps: false,
      line: { color: "#465fff", width: 1.5 },
      hovertemplate: "MACD %{y:.4f}<extra></extra>",
    });
    traces.push({
      type: "scatter",
      mode: "lines",
      x,
      y: data.map((point) => point.macd_signal),
      name: "Signal",
      xaxis: "x4",
      yaxis: "y4",
      connectgaps: false,
      line: { color: "#12b76a", width: 1.5 },
      hovertemplate: "Signal %{y:.4f}<extra></extra>",
    });
    traces.push({
      type: "bar",
      x,
      y: data.map((point) => point.macd_histogram),
      name: "MACD histogram",
      xaxis: "x4",
      yaxis: "y4",
      marker: { color: data.map((point) => (point.macd_histogram || 0) >= 0 ? "#12b76a" : "#f04438") },
      hovertemplate: "Histogram %{y:.4f}<extra></extra>",
    });

    const crossAnnotations = [];
    (analysis.conditions || []).forEach((condition) => {
      const match = condition.match(/(SMA \d+ \/ SMA \d+|MACD \/ signal line) most recently had a (bullish|bearish) crossover on (\d{4}-\d{2}-\d{2})/);
      if (!match) return;
      const point = data.find((item) => item.date === match[3]);
      if (!point) return;
      crossAnnotations.push({
        x: point.timestamp || point.date,
        y: point.close,
        xref: "x",
        yref: "y",
        text: `${match[2]} cross`,
        showarrow: true,
        arrowhead: 2,
        ax: 0,
        ay: match[2] === "bullish" ? 30 : -30,
        font: { color: "#e4e7ec", size: 10 },
        bgcolor: "#1d2939",
      });
    });
    const shapes = [
      { type: "rect", xref: "paper", x0: 0, x1: 1, yref: "y3", y0: 0, y1: 30, fillcolor: "rgba(240, 68, 56, 0.08)", line: { width: 0 }, layer: "below" },
      { type: "rect", xref: "paper", x0: 0, x1: 1, yref: "y3", y0: 70, y1: 100, fillcolor: "rgba(240, 68, 56, 0.08)", line: { width: 0 }, layer: "below" },
      { type: "line", xref: "paper", x0: 0, x1: 1, yref: "y3", y0: 30, y1: 30, line: { color: "#f79009", dash: "dash" } },
      { type: "line", xref: "paper", x0: 0, x1: 1, yref: "y3", y0: 70, y1: 70, line: { color: "#f79009", dash: "dash" } },
      { type: "line", xref: "paper", x0: 0, x1: 1, yref: "y4", y0: 0, y1: 0, line: { color: "#667085", dash: "dot" } },
    ];
    const darkLayout = {
      paper_bgcolor: "#111827",
      plot_bgcolor: "#111827",
      font: { color: "#d0d5dd", family: "DM Sans, sans-serif" },
      margin: { l: 58, r: 24, t: 34, b: 28 },
      hovermode: "x unified",
      showlegend: true,
      legend: { orientation: "h", y: 1.08, x: 0 },
      xaxis: {
        domain: [0, 1], anchor: "y", rangeslider: { visible: true, thickness: 0.06 },
        rangeselector: { buttons: [
          { count: 1, label: "1M", step: "month", stepmode: "backward" },
          { count: 3, label: "3M", step: "month", stepmode: "backward" },
          { count: 6, label: "6M", step: "month", stepmode: "backward" },
          { count: 1, label: "1Y", step: "year", stepmode: "backward" },
          { count: 5, label: "5Y", step: "year", stepmode: "backward" },
          { step: "all", label: "All" },
        ] },
        showspikes: true,
      },
      xaxis2: { domain: [0, 1], anchor: "y2", matches: "x", showticklabels: false, showspikes: true },
      xaxis3: { domain: [0, 1], anchor: "y3", matches: "x", showticklabels: false, showspikes: true },
      xaxis4: { domain: [0, 1], anchor: "y4", matches: "x", title: { text: "Date" }, showspikes: true },
      yaxis: {
        domain: [0.53, 1], title: { text: `Price (${analysis.currency || "currency unavailable"})` },
        type: settings.logScale ? "log" : "linear", fixedrange: false,
      },
      yaxis2: { domain: [0.41, 0.5], title: { text: "Volume" }, fixedrange: false },
      yaxis3: { domain: [0.21, 0.37], title: { text: "RSI (0–100)" }, range: [0, 100], fixedrange: false },
      yaxis4: { domain: [0.01, 0.17], title: { text: "MACD" }, fixedrange: false },
      shapes,
      annotations: crossAnnotations,
      barmode: "overlay",
    };
    Plotly.react(element, traces, darkLayout, { responsive: true, displaylogo: false, scrollZoom: true })
      .then(() => { if (active) onError(""); })
      .catch((error) => { if (active) onError(`Chart rendering failed: ${error.message}`); });
    }).catch((error) => { if (active) onError(`Chart library could not be loaded: ${error.message}`); });
    return () => {
      active = false;
      if (plotly) plotly.purge(element);
    };
  }, [analysis, data, onError, settings.chartType, settings.logScale, settings.overlays]);

  if (!data.length) return <p className="empty-chart">No chart data is available for this selection.</p>;
  return (
    <figure className="result-card plotly-figure" aria-label="Linked price, volume, RSI, and MACD chart">
      <figcaption className="sr-only">
        Candlestick or line price chart with selected moving-average overlays, volume, RSI, and MACD subplots.
      </figcaption>
      <div ref={elementRef} role="img" aria-label="Historical stock prices with linked volume, RSI, and MACD charts" />
      <p className="chart-text-summary">
        {data.length} candles from {data[0]?.date || "unknown date"} to {data[data.length - 1]?.date || "unknown date"}.
        Last close {formatPrice(data[data.length - 1]?.close, analysis.currency, analysis.market)}.
      </p>
    </figure>
  );
}
