import { useEffect, useMemo, useRef, useState } from "react";
import { request } from "./api.js";

const SEVERITY_ORDER = { high: 0, medium: 1, low: 2 };
const LEVEL_COLORS = { low: "#12b76a", medium: "#f79009", high: "#f04438" };
const STANCE_CLASS = { bullish: "positive", bearish: "negative", neutral: "neutral", unavailable: "" };

const isNum = (value) => value !== null && value !== undefined && Number.isFinite(Number(value));
export const fmtNum = (value, digits = 2) => (isNum(value) ? Number(value).toFixed(digits) : "—");
export const fmtPct = (value, digits = 1) => (isNum(value) ? `${Number(value).toFixed(digits)}%` : "—");
export const fmtSigned = (value, digits = 1) => (isNum(value) ? `${value > 0 ? "+" : ""}${Number(value).toFixed(digits)}%` : "—");
export const fmtPrice = (value) => (isNum(value) ? Number(value).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 }) : "—");
const fmtDate = (value) => (value ? new Date(value).toLocaleDateString() : "—");
const cap = (text) => (text ? text.charAt(0).toUpperCase() + text.slice(1) : "");
const bySeverity = (items) => [...items].sort((a, b) => SEVERITY_ORDER[a.severity] - SEVERITY_ORDER[b.severity]);

function BasisBadge({ basis }) {
  const ai = basis === "ai_interpretation";
  return <span className={`basis-badge ${ai ? "ai" : "calculated"}`}>{ai ? "AI interpretation" : "Calculated"}</span>;
}

function InfoTip({ text }) {
  if (!text) return null;
  return <span className="risk-tip" tabIndex={0} role="img" aria-label={text} data-tip={text}>i</span>;
}

function RiskGauge({ score, level }) {
  const value = isNum(score) ? Math.max(0, Math.min(100, score)) : 0;
  return (
    <figure className="risk-gauge" aria-label={`Risk score ${fmtNum(score, 0)} out of 100, ${level} risk`}>
      <svg viewBox="0 0 200 116" role="img" aria-hidden="true">
        <path d="M20 100 A80 80 0 0 1 180 100" className="risk-gauge-track" pathLength="100" />
        <path d="M20 100 A80 80 0 0 1 180 100" pathLength="100" fill="none" strokeWidth="16" strokeLinecap="round"
          stroke={LEVEL_COLORS[level] || "#667085"} strokeDasharray={`${value} 100`} />
        <text x="100" y="92" textAnchor="middle" className="risk-gauge-value">{fmtNum(score, 0)}</text>
        <text x="100" y="110" textAnchor="middle" className="risk-gauge-scale">out of 100</text>
      </svg>
      <figcaption><span className={`sentiment-badge risk-level ${level}`}>{level} risk</span></figcaption>
    </figure>
  );
}

export function RiskPlot({ label, traces, layout, height = 280, renderKey = 0, onRendered, className = "" }) {
  const elementRef = useRef(null);
  const [error, setError] = useState("");
  const [ready, setReady] = useState(false);
  const renderedRef = useRef(onRendered);
  renderedRef.current = onRendered; // latest callback without re-rendering the chart
  useEffect(() => {
    const element = elementRef.current;
    if (!element) return undefined;
    let active = true;
    let plotly = null;
    let observer = null;
    const done = () => { if (active) renderedRef.current?.(); };
    import("plotly.js-dist-min").then(({ default: Plotly }) => {
      if (!active) return;
      plotly = Plotly;
      const color = getComputedStyle(element).color;
      const grid = "rgba(128, 128, 128, 0.18)";
      const base = {
        height,
        paper_bgcolor: "rgba(0,0,0,0)",
        plot_bgcolor: "rgba(0,0,0,0)",
        font: { color, family: "DM Sans, sans-serif", size: 12 },
        margin: { l: 56, r: 16, t: 12, b: 48 },
        legend: { orientation: "h", y: 1.02, x: 0, yanchor: "bottom" },
        hovermode: "x unified",
      };
      Plotly.react(element, traces, {
        ...base,
        ...layout,
        xaxis: { gridcolor: grid, zerolinecolor: grid, ...layout.xaxis },
        yaxis: { gridcolor: grid, zerolinecolor: grid, ...layout.yaxis },
      }, { responsive: true, displaylogo: false })
        .then(() => {
          if (!active) return;
          setError("");
          setReady(true);
          done();
        })
        .catch((plotError) => { if (active) { setError(`Chart rendering failed: ${plotError.message}`); done(); } });
      if (typeof ResizeObserver !== "undefined") {
        let width = element.clientWidth;
        observer = new ResizeObserver(() => {
          if (!active || Math.abs(element.clientWidth - width) < 2) return;
          width = element.clientWidth;
          Plotly.Plots.resize(element); // follows container changes, not only window resizes
        });
        observer.observe(element);
      }
    }).catch((loadError) => { if (active) { setError(`Chart library could not be loaded: ${loadError.message}`); done(); } });
    return () => {
      active = false;
      observer?.disconnect();
      if (plotly) plotly.purge(element);
    };
  }, [traces, layout, height, renderKey]);
  return (
    <figure className={`result-card risk-chart ${className}`} aria-label={label}>
      <h4>{label}</h4>
      <div ref={elementRef} className={`risk-chart-canvas ${ready || error ? "" : "is-loading"}`} style={{ minHeight: height }} />
      {error && <p className="error" role="alert">{error}</p>}
    </figure>
  );
}

function useRiskCharts(analysis) {
  return useMemo(() => {
    if (!analysis?.chart_data?.dates?.length) return null;
    const chart = analysis.chart_data;
    const tail = analysis.tail_risk || {};
    const hist = chart.return_histogram;
    const centers = hist.counts.map((_, i) => (hist.bins[i] + hist.bins[i + 1]) / 2);
    const width = hist.bins.length > 1 ? hist.bins[1] - hist.bins[0] : 0.1;
    const varLine = isNum(tail.var_95_percent) ? -tail.var_95_percent : null;
    const cvarLine = isNum(tail.cvar_95_percent) ? -tail.cvar_95_percent : null;
    const vLine = (x, color, text) => ({ type: "line", x0: x, x1: x, yref: "paper", y0: 0, y1: 1, line: { color, dash: "dash", width: 2 }, name: text });
    const vNote = (x, color, text, y) => ({ x, y, yref: "paper", text, showarrow: false, font: { color, size: 11 }, xanchor: "left" });
    const mc = chart.monte_carlo_bands;
    const band = (y, name, extra = {}) => ({ type: "scatter", mode: "lines", x: mc.days, y, name, hovertemplate: `${name} %{y:.2f}<extra></extra>`, ...extra });

    return {
      drawdown: {
        traces: [{ type: "scatter", mode: "lines", x: chart.dates, y: chart.drawdown, name: "Drawdown", fill: "tozeroy",
          line: { color: "#f04438", width: 1.5 }, fillcolor: "rgba(240, 68, 56, 0.18)", hovertemplate: "%{y:.2f}%<extra></extra>" }],
        layout: { showlegend: false, yaxis: { ticksuffix: "%", title: { text: "Below peak" } }, xaxis: {} },
      },
      volatility: {
        traces: [
          { type: "scatter", mode: "lines", x: chart.dates, y: chart.rolling_vol_30, name: "30-day", line: { color: "#465fff", width: 1.6 }, connectgaps: false, hovertemplate: "30-day %{y:.1f}%<extra></extra>" },
          { type: "scatter", mode: "lines", x: chart.dates, y: chart.rolling_vol_90, name: "90-day", line: { color: "#f79009", width: 1.8 }, connectgaps: false, hovertemplate: "90-day %{y:.1f}%<extra></extra>" },
        ],
        layout: { yaxis: { ticksuffix: "%", title: { text: "Annualized" } }, xaxis: {} },
      },
      histogram: {
        traces: [{ type: "bar", x: centers, y: hist.counts, width, name: "Days",
          marker: { color: centers.map((x) => (varLine !== null && x < varLine ? "#f04438" : "#98a2b3")) },
          hovertemplate: "Return %{x:.2f}%<br>%{y} days<extra></extra>" }],
        layout: {
          showlegend: false, hovermode: "closest", bargap: 0.05,
          xaxis: { ticksuffix: "%", title: { text: "Daily return" } }, yaxis: { title: { text: "Days" } },
          shapes: [varLine !== null && vLine(varLine, "#f79009", "VaR 95%"), cvarLine !== null && vLine(cvarLine, "#f04438", "CVaR 95%")].filter(Boolean),
          annotations: [varLine !== null && vNote(varLine, "#f79009", " VaR 95%", 0.98), cvarLine !== null && vNote(cvarLine, "#f04438", " CVaR 95%", 0.88)].filter(Boolean),
        },
      },
      monteCarlo: {
        traces: [
          band(mc.p95, "95th percentile", { line: { width: 0 }, showlegend: false }),
          band(mc.p5, "5th to 95th", { line: { width: 0 }, fill: "tonexty", fillcolor: "rgba(70, 95, 255, 0.14)" }),
          band(mc.p75, "75th percentile", { line: { width: 0 }, showlegend: false }),
          band(mc.p25, "25th to 75th", { line: { width: 0 }, fill: "tonexty", fillcolor: "rgba(70, 95, 255, 0.3)" }),
          band(mc.p50, "Median", { line: { color: "#465fff", width: 2 } }),
        ],
        layout: {
          xaxis: { title: { text: "Trading days ahead" } }, yaxis: { title: { text: "Simulated price" } },
          shapes: isNum(analysis.last_price) ? [{ type: "line", xref: "paper", x0: 0, x1: 1, y0: analysis.last_price, y1: analysis.last_price, line: { color: "#667085", dash: "dot" } }] : [],
        },
      },
    };
  }, [analysis]);
}

function RiskSkeleton() {
  return (
    <div className="risk-skeleton" role="status" aria-label="Loading risk analysis">
      <span className="sr-only">Running fundamental, technical and news agents, then the risk agent...</span>
      <div className="skeleton-block tall" />
      <div className="risk-kpi-grid">{Array.from({ length: 8 }, (_, i) => <div className="skeleton-block" key={i} />)}</div>
      <div className="risk-chart-grid"><div className="skeleton-block chart" /><div className="skeleton-block chart" /></div>
    </div>
  );
}

function RiskItems({ items, empty }) {
  if (!items.length) return <p className="muted">{empty}</p>;
  return (
    <ul className="risk-items">
      {bySeverity(items).map((item, index) => (
        <li key={`${item.description}-${index}`}>
          <details>
            <summary>
              <span className={`severity-badge ${item.severity}`}>{item.severity}</span>
              <strong>{item.description}</strong>
              <span className="event-type-badge">{item.source}</span>
            </summary>
            <p>{item.evidence}</p>
          </details>
        </li>
      ))}
    </ul>
  );
}

function KpiCards({ analysis }) {
  const explain = (key) => analysis.metric_explanations?.[key]?.text;
  const vol = analysis.volatility;
  const dd = analysis.max_drawdown;
  const ret = analysis.returns_metrics;
  const tail = analysis.tail_risk;
  const bench = analysis.benchmark;
  const cards = [
    { key: "volatility", label: vol ? `Volatility (${vol.observations} returns)` : "Volatility", value: fmtPct(vol?.annualized_percent), note: "annualized" },
    { key: "max_drawdown", label: "Max drawdown", value: fmtPct(dd?.percent), note: dd?.peak_date ? `${fmtDate(dd.peak_date)} → ${fmtDate(dd.trough_date)}` : "" },
    { key: "current_drawdown", label: "Current drawdown", value: fmtPct(dd?.current_percent), note: "from period high" },
    { key: "sharpe", label: "Sharpe", value: fmtNum(ret?.sharpe), note: ret ? `risk-free ${fmtPct(ret.risk_free_rate_percent)}` : "" },
    { key: "sortino", label: "Sortino", value: fmtNum(ret?.sortino), note: ret ? `calmar ${fmtNum(ret.calmar)}` : "" },
    { key: "var_95", label: "VaR 95%", value: fmtPct(tail?.var_95_percent, 2), note: "1-day historical" },
    { key: "cvar_95", label: "CVaR 95%", value: fmtPct(tail?.cvar_95_percent, 2), note: "1-day average tail loss" },
    { key: "beta", label: bench ? `Beta vs ${bench.ticker}` : "Beta", value: fmtNum(bench?.beta), note: bench ? `correlation ${fmtNum(bench.correlation)}` : "benchmark unavailable" },
  ];
  return (
    <div className="risk-kpi-grid">
      {cards.map((card) => (
        <div className="risk-kpi" key={card.key}>
          <span className="risk-kpi-label">{card.label} <InfoTip text={explain(card.key)} /></span>
          <strong>{card.value}</strong>
          {card.note && <small>{card.note}</small>}
        </div>
      ))}
    </div>
  );
}

function ScoreBreakdown({ analysis }) {
  return (
    <section className="result-card" aria-label="Risk score breakdown">
      <h3>Score breakdown <InfoTip text={analysis.metric_explanations?.risk_score?.text} /></h3>
      <div className="score-bars">
        {analysis.score_breakdown.map((part) => (
          <div className="score-row" key={part.name} title={part.explanation}>
            <span className="score-name">{cap(part.name.replace("_", " "))}</span>
            <span className="score-track"><span className="score-fill" style={{ width: `${part.score}%` }} /></span>
            <span className="score-value">{fmtNum(part.score, 0)}</span>
            <small>weight {fmtNum(part.weight * 100, 0)}% · +{fmtNum(part.contribution, 1)}</small>
          </div>
        ))}
      </div>
      <p className="muted">Total {fmtNum(analysis.risk_score, 1)} / 100. Hover a row to see how it was scored. <BasisBadge basis="calculated" /></p>
    </section>
  );
}

function StanceMatrix({ analysis }) {
  const stances = analysis.agent_stances;
  if (!stances) return null;
  return (
    <section className="result-card" aria-label="Agent stance matrix">
      <h3>Agent stances</h3>
      <div className="stance-grid">
        {["fundamental", "technical", "news"].map((agent) => (
          <div className="stance-card" key={agent}>
            <span className="risk-kpi-label">{cap(agent)}</span>
            <span className={`sentiment-badge ${STANCE_CLASS[stances[agent].stance]}`}>{stances[agent].stance}</span>
            <ul>{stances[agent].reasons.map((reason) => <li key={reason}>{reason}</li>)}</ul>
          </div>
        ))}
      </div>
      {analysis.conflicts.length > 0 ? (
        <div className="conflict-callouts">
          {bySeverity(analysis.conflicts).map((conflict, index) => (
            <div className={`conflict-callout ${conflict.severity}`} key={`${conflict.source}-${index}`} role="note">
              <strong>{conflict.description}</strong>
              <p>{conflict.evidence}</p>
            </div>
          ))}
        </div>
      ) : <p className="muted">The agents' views do not contradict each other.</p>}
    </section>
  );
}

function ScenarioCards({ analysis }) {
  return (
    <section className="result-card" aria-label="Scenarios">
      <h3>Scenarios over ~1 year</h3>
      <div className="scenario-grid">
        {analysis.scenarios.map((scenario) => (
          <div className={`scenario-card ${scenario.name}`} key={scenario.name}>
            <span className="risk-kpi-label">{cap(scenario.name)}</span>
            <strong>{fmtPrice(scenario.price)}</strong>
            <span className={`scenario-change ${(scenario.change_percent || 0) >= 0 ? "up" : "down"}`}>{fmtSigned(scenario.change_percent)}</span>
            <p>{scenario.description}</p>
            <BasisBadge basis={scenario.basis} />
          </div>
        ))}
      </div>
      {analysis.monte_carlo && (
        <p className="muted">
          Monte Carlo ({analysis.monte_carlo.paths} paths, seed {analysis.monte_carlo.seed}): {fmtPct(analysis.monte_carlo.prob_loss * 100)} chance of a loss
          and {fmtPct(analysis.monte_carlo.prob_drop_20 * 100)} chance of a 20% or larger fall after one year.
        </p>
      )}
    </section>
  );
}

function StressTable({ analysis }) {
  if (!analysis.stress_tests.length) return null;
  return (
    <section className="result-card" aria-label="Stress tests">
      <h3>Stress tests</h3>
      <div className="table-scroll">
        <table className="risk-table">
          <thead><tr><th>Scenario</th><th>Shock</th><th>Price</th><th>Change per share</th></tr></thead>
          <tbody>
            {analysis.stress_tests.map((test) => (
              <tr key={test.name}>
                <td>{test.name}</td>
                <td>{fmtSigned(test.shock_percent, 2)}</td>
                <td>{fmtPrice(test.price)}</td>
                <td>{isNum(analysis.last_price) ? fmtPrice(test.price - analysis.last_price) : "—"}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}

function EpisodesTable({ analysis }) {
  return (
    <section className="result-card" aria-label="Drawdown episodes">
      <h3>Largest drawdown episodes</h3>
      {analysis.drawdown_episodes.length === 0 ? <p className="muted">The price never fell below a previous high.</p> : (
        <div className="table-scroll">
          <table className="risk-table">
            <thead><tr><th>Peak</th><th>Trough</th><th>Recovery</th><th>Depth</th><th>Days to recover</th><th>Duration</th></tr></thead>
            <tbody>
              {analysis.drawdown_episodes.map((episode) => (
                <tr key={`${episode.peak_date}-${episode.trough_date}`}>
                  <td>{fmtDate(episode.peak_date)}</td>
                  <td>{fmtDate(episode.trough_date)}</td>
                  <td>{episode.recovered ? fmtDate(episode.recovery_date) : "Not recovered"}</td>
                  <td>{fmtPct(episode.depth_percent)}</td>
                  <td>{episode.days_to_recover ?? "—"}</td>
                  <td>{episode.duration_days} days</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}

export function RiskPanel({ ticker, market, onResult }) {
  const [analysis, setAnalysis] = useState(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);
  const [refreshKey, setRefreshKey] = useState(0);

  useEffect(() => {
    let active = true;
    setLoading(true);
    setError("");
    request("/api/research/risk", { method: "POST", body: JSON.stringify({ ticker, market, period: "1y" }) })
      .then((result) => {
        if (!active) return;
        setAnalysis(result);
        if (onResult) onResult(result);
      })
      .catch((requestError) => { if (active) setError(requestError.message); })
      .finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, [ticker, market, refreshKey, onResult]);

  const charts = useRiskCharts(analysis);
  const notes = analysis?.limitation_notes?.length
    ? analysis.limitation_notes
    : (analysis?.limitations || []).map((text) => ({ text, basis: "calculated" }));

  return (
    <section id="research-panel-risk" role="tabpanel" aria-labelledby="research-tab-risk" className="risk-dashboard">
      <div className="result-card risk-header">
        <div>
          <p className="eyebrow">RISK ANALYSIS</p>
          <h3>{analysis?.ticker || ticker} risk assessment</h3>
          <p className="muted">
            As of {analysis?.as_of ? fmtDate(analysis.as_of) : "—"}
            {analysis?.last_price_date && <> · last price {fmtPrice(analysis.last_price)} on {fmtDate(analysis.last_price_date)}</>}
            {analysis?.generated_at && <> · updated {new Date(analysis.generated_at).toLocaleString()}</>}
          </p>
        </div>
        <button className="ghost-button" type="button" disabled={loading} onClick={() => setRefreshKey((key) => key + 1)}>
          {loading ? "Loading..." : "Refresh risk"}
        </button>
      </div>

      {loading && !analysis && <RiskSkeleton />}
      {error && (
        <div className="result-card risk-error" role="alert">
          <strong>Risk analysis could not be loaded.</strong>
          <p>{error}</p>
          <button className="ghost-button" type="button" onClick={() => setRefreshKey((key) => key + 1)}>Try again</button>
        </div>
      )}
      {analysis?.status === "partial" && (
        <div className="risk-banner" role="status">
          Partial result: the AI narrative could not be generated, so every text below is calculated from the data.
        </div>
      )}

      {analysis && (
        <div className={`risk-content ${loading ? "is-refreshing" : ""}`}>
          <div className="result-card risk-hero">
            <RiskGauge score={analysis.risk_score} level={analysis.risk_level} />
            <div className="risk-summary">
              <h4>Executive summary {analysis.executive_summary && <BasisBadge basis={analysis.executive_summary.basis} />}</h4>
              <p>{analysis.executive_summary?.text || "No summary available."}</p>
              {analysis.key_risks?.length > 0 && (
                <>
                  <h4>Key risks</h4>
                  <ol>{analysis.key_risks.map((risk) => <li key={risk.text}>{risk.text} <BasisBadge basis={risk.basis} /></li>)}</ol>
                </>
              )}
            </div>
          </div>

          <KpiCards analysis={analysis} />

          {charts ? (
            <div className="risk-chart-grid">
              <RiskPlot label="Underwater drawdown" {...charts.drawdown} />
              <RiskPlot label="Rolling volatility (30 and 90 days)" {...charts.volatility} />
              <RiskPlot label="Daily return distribution with VaR and CVaR (95%)" {...charts.histogram} />
              <RiskPlot label="Monte Carlo price fan (1 year)" {...charts.monteCarlo} />
            </div>
          ) : (
            <div className="result-card"><p className="muted">Not enough price history to draw risk charts.</p></div>
          )}

          <div className="risk-two-col">
            <ScoreBreakdown analysis={analysis} />
            <StanceMatrix analysis={analysis} />
          </div>

          <section className="result-card" aria-label="Risks">
            <h3>Risks</h3>
            <div className="risk-groups">
              <div>
                <h4>Financial ({analysis.financial_risks.length})</h4>
                <RiskItems items={analysis.financial_risks} empty="No financial risk rule was triggered." />
              </div>
              <div>
                <h4>Sector ({analysis.sector_risks.length})</h4>
                <RiskItems items={analysis.sector_risks}
                  empty={analysis.sector_assessed ? "No sector risk rule was triggered." : "Sector risk not assessed (no sector data)."} />
              </div>
              <div>
                <h4>Data gaps ({analysis.missing_or_outdated.length})</h4>
                <RiskItems items={analysis.missing_or_outdated} empty="All inputs were present and current." />
              </div>
            </div>
          </section>

          <ScenarioCards analysis={analysis} />
          <StressTable analysis={analysis} />
          <EpisodesTable analysis={analysis} />

          <section className="result-card" aria-label="Limitations">
            <h3>Uncertainty and limitations</h3>
            <ul className="risk-notes">{notes.map((note) => <li key={note.text}><BasisBadge basis={note.basis} /> {note.text}</li>)}</ul>
          </section>
        </div>
      )}
    </section>
  );
}

export function riskMarkdown(risk) {
  if (!risk) return [];
  const badge = (block) => (block?.basis === "ai_interpretation" ? "_(AI interpretation)_" : "_(Calculated)_");
  const items = (list) => (list.length ? bySeverity(list).map((i) => `- **${i.severity}** ${i.description}: ${i.evidence} (${i.source})`) : ["- None"]);
  const lines = [
    "", "## Risk analysis",
    `- Risk score: ${fmtNum(risk.risk_score, 1)} / 100 (${risk.risk_level})`,
    `- Status: ${risk.status}; as of ${fmtDate(risk.as_of)}; last price ${fmtPrice(risk.last_price)} on ${fmtDate(risk.last_price_date)}`,
    "", `### Executive summary ${badge(risk.executive_summary)}`, risk.executive_summary?.text || "Not available.",
    "", "### Key metrics _(Calculated)_",
    `- Volatility: ${fmtPct(risk.volatility?.annualized_percent)} (${risk.volatility?.label || "n/a"})`,
    `- Max drawdown: ${fmtPct(risk.max_drawdown?.percent)}; current drawdown: ${fmtPct(risk.max_drawdown?.current_percent)}`,
    `- Annualized return: ${fmtPct(risk.returns_metrics?.annualized_return_percent)}; Sharpe ${fmtNum(risk.returns_metrics?.sharpe)}; Sortino ${fmtNum(risk.returns_metrics?.sortino)}; Calmar ${fmtNum(risk.returns_metrics?.calmar)}`,
    `- 1-day VaR 95% / 99%: ${fmtPct(risk.tail_risk?.var_95_percent, 2)} / ${fmtPct(risk.tail_risk?.var_99_percent, 2)}; CVaR 95% / 99%: ${fmtPct(risk.tail_risk?.cvar_95_percent, 2)} / ${fmtPct(risk.tail_risk?.cvar_99_percent, 2)}`,
    `- Beta vs ${risk.benchmark?.ticker || "benchmark"}: ${fmtNum(risk.benchmark?.beta)}; correlation ${fmtNum(risk.benchmark?.correlation)}; tracking error ${fmtPct(risk.benchmark?.tracking_error_percent)}`,
    "", "### Score breakdown _(Calculated)_",
    ...risk.score_breakdown.map((p) => `- ${cap(p.name.replace("_", " "))}: ${fmtNum(p.score, 0)} (weight ${fmtNum(p.weight * 100, 0)}%) - ${p.explanation}`),
    "", "### Agent stances and conflicts",
    ...(risk.agent_stances ? ["fundamental", "technical", "news"].map((a) => `- ${cap(a)}: ${risk.agent_stances[a].stance} (${risk.agent_stances[a].reasons.join("; ")})`) : []),
    ...items(risk.conflicts),
    "", "### Financial risks", ...items(risk.financial_risks),
    "", "### Sector risks", ...(risk.sector_risks.length || risk.sector_assessed ? items(risk.sector_risks) : ["- Sector risk not assessed (no sector data)"]),
    "", "### Missing or outdated data", ...items(risk.missing_or_outdated),
    "", "### Stress tests _(Calculated)_",
    ...risk.stress_tests.map((t) => `- ${t.name}: ${fmtSigned(t.shock_percent, 2)} -> ${fmtPrice(t.price)}`),
    "", "### Scenarios over ~1 year",
    ...risk.scenarios.map((s) => `- **${cap(s.name)}** ${fmtPrice(s.price)} (${fmtSigned(s.change_percent)}): ${s.description} ${badge(s)}`),
    "", "### Drawdown episodes _(Calculated)_",
    ...risk.drawdown_episodes.map((e) => `- ${e.peak_date} to ${e.trough_date}: ${fmtPct(e.depth_percent)}, ${e.recovered ? `recovered ${e.recovery_date} (${e.days_to_recover} days)` : "not recovered"}`),
    "", "### Limitations",
    ...(risk.limitation_notes?.length ? risk.limitation_notes : risk.limitations.map((text) => ({ text }))).map((n) => `- ${n.text} ${badge(n)}`),
  ];
  return lines;
}

export function RiskPrintSummary({ risk }) {
  if (!risk) return null;
  return (
    <section className="print-only risk-print" aria-hidden="true">
      <pre>{riskMarkdown(risk).join("\n")}</pre>
    </section>
  );
}
