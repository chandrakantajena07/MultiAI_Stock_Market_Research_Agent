import { Fragment, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { flushSync } from "react-dom";
import { apiUrl, notifyAuthExpired, request } from "./api.js";
import { RiskPlot } from "./risk-panel.jsx";

const TAGS = ["FACT", "CALCULATED", "AI"];
const TAG_LABELS = { FACT: "Fact", CALCULATED: "Calculated", AI: "AI" };
const TAG_HELP = {
  FACT: "Data from a cited source",
  CALCULATED: "Computed in code from the data",
  AI: "AI interpretation of the computed facts",
};
const TAG_SYMBOL = { FACT: "■", CALCULATED: "▲", AI: "◆" }; // readable in black and white
const SCROLL_OFFSET = 170;
const PRINT_CHART_TIMEOUT_MS = 6000;

const arr = (value) => (Array.isArray(value) ? value : []);
const text = (value) => (value === null || value === undefined ? "" : String(value));
const fmtDate = (value) => {
  if (!value) return "—";
  const parsed = new Date(value);
  return Number.isNaN(parsed.getTime()) ? text(value) : parsed.toLocaleDateString();
};
const fmtDateTime = (value) => {
  if (!value) return "—";
  const parsed = new Date(value);
  return Number.isNaN(parsed.getTime()) ? text(value) : parsed.toLocaleString();
};
const fmtRatio = (value) => (typeof value === "number" ? `${Math.round(value * 100)}%` : "n/a");
const safeTag = (tag) => (TAGS.includes(tag) ? tag : "CALCULATED");

/** Every field the view reads, with a safe default, so partial or older reports never crash the tab. */
export function normalizeReport(raw) {
  const report = raw && typeof raw === "object" ? raw : {};
  const block = (b) => ({ text: text(b?.text), tag: safeTag(b?.tag), source_ids: arr(b?.source_ids).filter(Number.isFinite), method: b?.method || null });
  return {
    task_id: report.task_id ?? null,
    ticker: text(report.ticker) || "—",
    company_name: report.company_name || "",
    market: text(report.market),
    question: report.question || "",
    as_of: report.as_of || null,
    generated_at: report.generated_at || null,
    status: report.status === "complete" ? "complete" : "partial",
    disclaimer: text(report.disclaimer) || "This report is for information only and is not financial advice.",
    executive_summary: arr(report.executive_summary).map(block),
    key_metrics: arr(report.key_metrics).map((m) => ({ label: text(m?.label) || "Metric", value: m?.value ?? null, tag: safeTag(m?.tag), source_ids: arr(m?.source_ids) })),
    sections: arr(report.sections).filter((s) => s && s.key).map((s) => ({
      key: text(s.key),
      title: text(s.title) || text(s.key),
      available: s.available !== false,
      notice: s.notice || "",
      blocks: arr(s.blocks).map(block).filter((b) => b.text),
      table: arr(s.table).map((r) => ({ label: text(r?.label) || "—", value: text(r?.value) || "N/A", period: r?.period || "", tag: safeTag(r?.tag), source_ids: arr(r?.source_ids), method: r?.method || "" })),
      charts: arr(s.charts),
    })),
    conflicts: arr(report.conflicts).map((c) => ({
      agents: arr(c?.agents).map(text), severity: c?.severity || "", title: text(c?.title) || "Agents disagree",
      explanation: c?.explanation || "", resolution: c?.resolution || "", ai_explanation: c?.ai_explanation || "", tag: safeTag(c?.tag),
    })),
    sources: arr(report.sources).filter((s) => Number.isFinite(s?.id)).map((s) => ({
      id: s.id, type: text(s.type).replaceAll("_", " ") || "source", title: text(s.title) || "Untitled source",
      url: s.url || "", provider: s.provider || "", published_at: s.published_at || null, retrieved_at: s.retrieved_at || null,
    })),
    limitations: arr(report.limitations).map(text),
    unavailable: report.unavailable && typeof report.unavailable === "object" ? report.unavailable : {},
    charts: report.charts && typeof report.charts === "object" ? report.charts : {},
    metadata: report.metadata && typeof report.metadata === "object" ? report.metadata : {},
  };
}

function useNarrow(query = "(max-width: 900px)") {
  const get = () => typeof window !== "undefined" && typeof window.matchMedia === "function" && window.matchMedia(query).matches;
  const [narrow, setNarrow] = useState(get);
  useEffect(() => {
    if (typeof window.matchMedia !== "function") return undefined;
    const media = window.matchMedia(query);
    const update = () => setNarrow(media.matches);
    media.addEventListener?.("change", update);
    return () => media.removeEventListener?.("change", update);
  }, [query]);
  return narrow;
}

// ---------- small pieces ----------

export function TagChip({ tag }) {
  const name = safeTag(tag);
  return (
    <span className={`report-tag ${name.toLowerCase()}`} title={TAG_HELP[name]} aria-label={`${TAG_LABELS[name]}: ${TAG_HELP[name]}`}>
      <span aria-hidden="true" className="report-tag-symbol">{TAG_SYMBOL[name]}</span>{TAG_LABELS[name]}
    </span>
  );
}

function TagLegend() {
  return (
    <p className="report-legend-bar" aria-label="What the tags mean">
      {TAGS.map((tag) => <span key={tag}><TagChip tag={tag} /> {TAG_HELP[tag]}</span>)}
    </p>
  );
}

function Citations({ ids, sources, onCite }) {
  if (!ids?.length) return null;
  return (
    <span className="report-cites">
      {ids.map((id) => {
        const source = sources[id];
        if (!source) {
          return <span key={id} className="report-cite missing" title={`Source ${id} is not in the source list`}>[{id}?]</span>;
        }
        const tip = `${source.title}${source.published_at ? ` · published ${fmtDate(source.published_at)}` : ""} · retrieved ${fmtDate(source.retrieved_at)}`;
        return (
          <button type="button" key={id} className="report-cite" title={tip} aria-label={`Source ${id}: ${tip}`} onClick={() => onCite(id)}>
            [{id}]
          </button>
        );
      })}
    </span>
  );
}

function BlockList({ blocks, sources, onCite }) {
  if (!blocks.length) return null;
  return (
    <ul className="report-blocks">
      {blocks.map((block, index) => (
        <li key={index} className={`report-block ${block.tag.toLowerCase()}`}>
          <TagChip tag={block.tag} />
          <span className="report-block-text">
            {block.text}
            <Citations ids={block.source_ids} sources={sources} onCite={onCite} />
            {block.method && <small className="report-method"> Method: {block.method}</small>}
          </span>
        </li>
      ))}
    </ul>
  );
}

function MetricTable({ rows, sources, onCite, label }) {
  if (!rows.length) return null;
  return (
    <div className="table-scroll report-table-wrap">
      <table className="report-table" aria-label={label}>
        <thead><tr><th scope="col">Metric</th><th scope="col">Value</th><th scope="col">Period</th><th scope="col">Tag</th><th scope="col">Source</th></tr></thead>
        <tbody>
          {rows.map((row, index) => (
            <tr key={`${row.label}-${index}`} title={row.method || undefined}>
              <td>{row.label}</td>
              <td className="num">{row.value}</td>
              <td>{row.period || "—"}</td>
              <td><TagChip tag={row.tag} /></td>
              <td><Citations ids={row.source_ids} sources={sources} onCite={onCite} /></td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

/** Chart definitions for a section, plus a reason for each requested chart that has no data. */
export function chartPlots(keys, charts) {
  const plots = [];
  const missing = [];
  const price = arr(charts?.price).filter((p) => p && p.date);
  const dates = price.map((p) => p.date);
  const has = (key) => price.some((p) => typeof p[key] === "number");
  const series = (key, name, extra = {}) => ({ x: dates, y: price.map((p) => (typeof p[key] === "number" ? p[key] : null)), name, type: "scatter", mode: "lines", ...extra });
  if (keys.includes("price")) {
    if (has("close")) {
      const traces = [series("close", "Close", { line: { width: 2 } })];
      for (const [key, name] of [["sma_20", "SMA 20"], ["sma_50", "SMA 50"], ["sma_200", "SMA 200"], ["ema_12", "EMA 12"], ["ema_26", "EMA 26"]]) {
        if (has(key)) traces.push(series(key, name, { line: { width: 1 } }));
      }
      plots.push({ id: "price", label: "Price with moving averages", traces, layout: { yaxis: { title: "Price" } } });
    } else missing.push("Price chart unavailable: no price series in this report");
  }
  if (keys.includes("momentum")) {
    if (has("rsi_14") || has("macd")) {
      plots.push({
        id: "momentum",
        label: "RSI 14 and MACD",
        traces: [series("rsi_14", "RSI 14", { yaxis: "y" }), series("macd", "MACD", { yaxis: "y2" }), series("macd_signal", "Signal", { yaxis: "y2", line: { dash: "dot" } })],
        layout: { margin: { l: 56, r: 64, t: 12, b: 48 }, yaxis: { title: "RSI", range: [0, 100] }, yaxis2: { title: "MACD", overlaying: "y", side: "right", showgrid: false } },
      });
    } else missing.push("RSI/MACD chart unavailable: indicators were not computed");
  }
  if (keys.includes("drawdown")) {
    const rows = arr(charts?.drawdown).filter((p) => p && p.date && typeof p.drawdown === "number");
    if (rows.length) {
      plots.push({ id: "drawdown", label: "Drawdown from previous high", traces: [{ x: rows.map((p) => p.date), y: rows.map((p) => p.drawdown), type: "scatter", mode: "lines", fill: "tozeroy", name: "Drawdown %" }], layout: { yaxis: { title: "%" } } });
    } else missing.push("Drawdown chart unavailable: no drawdown series");
  }
  if (keys.includes("sentiment")) {
    const s = charts?.sentiment;
    if (s && [s.positive, s.neutral, s.negative].some((v) => typeof v === "number")) {
      plots.push({ id: "sentiment", label: "Article sentiment", traces: [{ x: ["Positive", "Neutral", "Negative"], y: [s.positive || 0, s.neutral || 0, s.negative || 0], type: "bar", marker: { color: ["#12b76a", "#98a2b3", "#f04438"] } }], layout: { yaxis: { title: "Articles" } } });
    } else missing.push("Sentiment chart unavailable: no article counts");
  }
  return { plots, missing };
}

function ReportCharts({ keys, charts, renderKey, onRendered }) {
  const { plots, missing } = useMemo(() => chartPlots(keys, charts), [keys, charts]);
  if (!plots.length && !missing.length) return null;
  return (
    <div className="report-charts">
      {plots.map((plot) => (
        <RiskPlot key={plot.id} className="report-chart" label={plot.label} traces={plot.traces} layout={plot.layout} height={260}
          renderKey={renderKey} onRendered={onRendered} />
      ))}
      {missing.map((message) => <p key={message} className="report-chart-missing muted">{message}</p>)}
    </div>
  );
}

function ConflictCards({ conflicts, blocks, sources, onCite }) {
  if (!conflicts.length) return <BlockList blocks={blocks} sources={sources} onCite={onCite} />;
  return (
    <div className="conflict-callouts">
      {conflicts.map((conflict, index) => (
        <div key={index} className={`conflict-callout ${conflict.severity}`} role="note">
          <strong><span aria-hidden="true">⚠ </span>{conflict.title}</strong>
          <div className="report-agents">
            {conflict.agents.map((agent) => <span key={agent} className="event-type-badge">{agent}</span>)}
            {conflict.severity && <span className={`report-severity ${conflict.severity}`}>Severity: {conflict.severity}</span>}
            <TagChip tag={conflict.tag} />
          </div>
          {conflict.explanation && <p>{conflict.explanation}</p>}
          {conflict.resolution && <p className="muted">Rule-based note: {conflict.resolution}</p>}
          {conflict.ai_explanation && <p><TagChip tag="AI" /> {conflict.ai_explanation}</p>}
        </div>
      ))}
    </div>
  );
}

function SourcesTable({ sources, highlight }) {
  if (!sources.length) return <p className="muted">No sources were recorded for this report.</p>;
  return (
    <div className="table-scroll report-table-wrap">
      <table className="report-table report-sources" aria-label="Report sources">
        <thead><tr><th scope="col">#</th><th scope="col">Type</th><th scope="col">Title</th><th scope="col">Published</th><th scope="col">Retrieved</th></tr></thead>
        <tbody>
          {sources.map((source) => (
            <tr key={source.id} id={`report-source-${source.id}`} className={highlight === source.id ? "report-highlight" : ""} tabIndex={-1}>
              <td>[{source.id}]</td>
              <td>{source.type}</td>
              <td>
                {source.url ? <a href={source.url} target="_blank" rel="noreferrer noopener">{source.title}</a> : source.title}
                {source.provider && <small className="muted"> · {source.provider}</small>}
                {source.url && <span className="report-source-url">{source.url}</span>}
              </td>
              <td>{fmtDateTime(source.published_at)}</td>
              <td>{fmtDateTime(source.retrieved_at)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function QualityCard({ quality }) {
  if (!quality || typeof quality !== "object") return null;
  const items = [
    ["Citation coverage", fmtRatio(quality.citation_coverage), "Share of FACT statements that cite a source"],
    ["Citation validity", fmtRatio(quality.citation_validity), "Cited sources that exist, have a well-formed URL and a date"],
    ["Section completeness", fmtRatio(quality.section_completeness), `${quality.sections_available ?? "?"} of ${quality.sections_required ?? "?"} sections available`],
    ["Number grounding", typeof quality.grounding_pass_rate === "number" ? fmtRatio(quality.grounding_pass_rate) : "n/a",
      quality.ai_sentences_checked ? `${quality.ai_sentences_removed ?? 0} of ${quality.ai_sentences_checked} AI sentences removed` : "No AI text to check"],
    ["Generation time", typeof quality.generation_seconds === "number" ? `${quality.generation_seconds}s` : "—", "Time to build the report"],
  ];
  if (quality.llm_input_tokens) {
    items.push(["LLM tokens", `${quality.llm_input_tokens} in / ${quality.llm_output_tokens ?? "?"} out`, quality.llm_cost_usd ? `About $${quality.llm_cost_usd}` : "Cost not reported"]);
  }
  return (
    <section className="result-card report-quality" aria-label="Report quality">
      <h4>Report quality</h4>
      <div className="report-quality-grid">
        {items.map(([label, value, help]) => (
          <div key={label} className="risk-kpi" title={help}>
            <span className="risk-kpi-label">{label}</span>
            <strong>{value}</strong>
            <small className="muted">{help}</small>
          </div>
        ))}
      </div>
    </section>
  );
}

function ReportSkeleton() {
  return (
    <div className="risk-skeleton report-skeleton" role="status" aria-label="Loading report">
      <span className="sr-only">Loading the research report...</span>
      <div className="skeleton-block tall" />
      <div className="risk-kpi-grid">{Array.from({ length: 4 }, (_, i) => <div className="skeleton-block" key={i} />)}</div>
      <div className="skeleton-block chart" />
    </div>
  );
}

const Icon = {
  pdf: <svg viewBox="0 0 20 20" aria-hidden="true"><path d="M5 2h7l4 4v12H5z" fill="none" stroke="currentColor" strokeWidth="1.5" /><path d="M8 11h4M8 14h4" stroke="currentColor" strokeWidth="1.5" /></svg>,
  md: <svg viewBox="0 0 20 20" aria-hidden="true"><rect x="2" y="5" width="16" height="10" rx="2" fill="none" stroke="currentColor" strokeWidth="1.5" /><path d="M5 12V8l2 2 2-2v4M13 8v4m-2-2 2 2 2-2" fill="none" stroke="currentColor" strokeWidth="1.3" /></svg>,
  print: <svg viewBox="0 0 20 20" aria-hidden="true"><path d="M6 8V3h8v5M6 14H4V8h12v6h-2M6 12h8v5H6z" fill="none" stroke="currentColor" strokeWidth="1.5" /></svg>,
};

function Spinner() {
  return <span className="report-spinner" aria-hidden="true" />;
}

const STATUS_MESSAGES = {
  401: "Your session has expired. Sign in again to download.",
  403: "You do not have access to this report.",
  404: "This report was not found. Generate it first.",
  422: "The saved report is invalid. Regenerate it and try again.",
  500: "The server could not build the file. Try again in a moment.",
};

/** Download with the session cookie or JWT; filename from Content-Disposition. Returns the filename used. */
export async function downloadReportFile(path, fallbackName, signal) {
  let response;
  try {
    response = await fetch(apiUrl(path), { credentials: "include", signal });
  } catch (networkError) {
    if (networkError.name === "AbortError") throw networkError;
    throw new Error("Network error: the server could not be reached.");
  }
  if (!response.ok) {
    if (response.status === 401) notifyAuthExpired(path);
    const body = await response.json().catch(() => ({}));
    const detail = typeof body.detail === "string" ? body.detail : "";
    throw new Error(STATUS_MESSAGES[response.status] ? `${STATUS_MESSAGES[response.status]}${detail && response.status >= 422 ? ` (${detail})` : ""}` : detail || `Download failed (HTTP ${response.status}).`);
  }
  const blob = await response.blob();
  const header = response.headers.get("content-disposition") || "";
  const star = /filename\*=UTF-8''([^;]+)/i.exec(header);
  const plain = /filename="?([^";]+)"?/i.exec(header);
  const filename = (star && decodeURIComponent(star[1])) || plain?.[1] || fallbackName;
  const url = URL.createObjectURL(blob);
  try {
    const link = Object.assign(document.createElement("a"), { href: url, download: filename });
    document.body.append(link);
    link.click();
    link.remove();
  } finally {
    setTimeout(() => URL.revokeObjectURL(url), 1500);
  }
  return filename;
}

function Toasts({ toasts, onDismiss }) {
  return (
    <div className="report-toasts" role="status" aria-live="polite">
      {toasts.map((toast) => (
        <div key={toast.id} className={`report-toast ${toast.kind}`}>
          <span>{toast.message}</span>
          <button type="button" aria-label="Dismiss" onClick={() => onDismiss(toast.id)}>×</button>
        </div>
      ))}
    </div>
  );
}

function DownloadMenu({ busy, onPdf, onMarkdown, onPrint }) {
  const ref = useRef(null);
  const run = (fn) => () => {
    if (ref.current) ref.current.open = false;
    fn();
  };
  useEffect(() => {
    const close = (event) => { if (ref.current && !ref.current.contains(event.target)) ref.current.open = false; };
    document.addEventListener("click", close);
    return () => document.removeEventListener("click", close);
  }, []);
  return (
    <details className="report-menu" ref={ref}>
      <summary className="ghost-button" aria-label="Download or print the report">
        {busy === "pdf" || busy === "md" ? <Spinner /> : Icon.pdf} {busy === "pdf" ? "Preparing PDF..." : busy === "md" ? "Preparing Markdown..." : "Download"} <span aria-hidden="true">▾</span>
      </summary>
      <div className="report-menu-list" role="menu">
        <button type="button" role="menuitem" onClick={run(onPdf)} disabled={!!busy}>{Icon.pdf} PDF</button>
        <button type="button" role="menuitem" onClick={run(onMarkdown)} disabled={!!busy}>{Icon.md} Markdown</button>
        <button type="button" role="menuitem" onClick={run(onPrint)} disabled={!!busy}>{Icon.print} Print view</button>
      </div>
    </details>
  );
}

function ReportHistory({ ticker, activeId, onOpen, refreshKey }) {
  const [filter, setFilter] = useState(ticker || "");
  const [items, setItems] = useState(null);
  const [error, setError] = useState("");
  useEffect(() => { setFilter(ticker || ""); }, [ticker]);
  useEffect(() => {
    const controller = new AbortController();
    const handle = setTimeout(() => {
      const query = filter.trim() ? `?ticker=${encodeURIComponent(filter.trim())}` : "";
      request(`/api/research/reports${query}`, { signal: controller.signal })
        .then((rows) => { setItems(arr(rows)); setError(""); })
        .catch((loadError) => { if (loadError.name !== "AbortError") setError(loadError.message); });
    }, 250);
    return () => { clearTimeout(handle); controller.abort(); };
  }, [filter, refreshKey]);
  return (
    <section className="result-card report-history" aria-label="Report history">
      <div className="report-history-head">
        <h4>Report history</h4>
        <label className="report-filter">
          <span className="sr-only">Filter reports by ticker</span>
          <input type="search" placeholder="Filter by ticker" value={filter} onChange={(e) => setFilter(e.target.value)} />
        </label>
      </div>
      {error && <p className="error" role="alert">{error}</p>}
      {items === null && !error && <p className="muted">Loading reports...</p>}
      {items?.length === 0 && <p className="muted">{filter ? `No reports for "${filter}".` : "No reports yet. Run research to create one."}</p>}
      {items?.length > 0 && (
        <ul className="report-history-list">
          {items.map((item) => (
            <li key={item.task_id}>
              <button type="button" className={item.task_id === activeId ? "active" : ""} aria-current={item.task_id === activeId ? "true" : undefined} onClick={() => onOpen(item.task_id)}>
                <span><strong>{item.ticker}</strong> {item.company_name && <span className="muted">{item.company_name}</span>}</span>
                <span className={`report-status ${item.status}`}>{item.status}</span>
                <small className="muted">{fmtDateTime(item.created_at)}</small>
                {item.summary && <small className="report-history-summary">{item.summary}</small>}
              </button>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

// ---------- the report itself (pure: renders any report object) ----------

export function ReportDocument({ report: raw, printMode = false, collapsed = {}, onToggle = () => {}, highlight = null, onCite = () => {},
  activeSection = "", onGoTo = () => {}, chartKey = 0, onChartRendered, narrow = false, header = null }) {
  const report = useMemo(() => normalizeReport(raw), [raw]);
  const sources = useMemo(() => Object.fromEntries(report.sources.map((s) => [s.id, s])), [report]);
  const sectionByKey = Object.fromEntries(report.sections.map((s) => [s.key, s]));
  const unavailable = Object.entries(report.unavailable).map(([key, reason]) => [key, text(reason)]);
  const partialReasons = arr(report.metadata.partial_reasons).map(text).filter((r) => !unavailable.some(([, reason]) => reason === r));
  const aiSummary = report.executive_summary.some((b) => b.tag === "AI");
  const toc = (
    <ol>
      {report.sections.map((section) => (
        <li key={section.key}>
          <button type="button" className={`${activeSection === section.key ? "active" : ""} ${section.available ? "" : "unavailable"}`}
            aria-current={activeSection === section.key ? "true" : undefined} onClick={() => onGoTo(section.key)}>
            {section.title}{!section.available && <span className="sr-only"> (unavailable)</span>}
          </button>
        </li>
      ))}
    </ol>
  );

  return (
    <>
      {header}
      <TagLegend />
      {report.status === "partial" && (
        <div className="report-partial" role="alert">
          <strong>Partial report.</strong>{" "}
          {unavailable.length === 0 && partialReasons.length === 0 && <span>Some inputs were incomplete.</span>}
          {unavailable.length > 0 && (
            <ul>
              {unavailable.map(([key, reason]) => (
                <li key={key}>
                  <button type="button" className="link-button" onClick={() => onGoTo(key)}>{sectionByKey[key]?.title || key}</button>: {reason || "Unavailable"}
                </li>
              ))}
            </ul>
          )}
          {partialReasons.length > 0 && <ul>{partialReasons.map((reason) => <li key={reason}>{reason}</li>)}</ul>}
        </div>
      )}
      {report.sections.length === 0 ? (
        <div className="result-card report-empty"><p className="muted">This report has no sections.</p></div>
      ) : (
        <div className="report-layout">
          {narrow && !printMode ? (
            <details className="report-toc mobile">
              <summary>Contents</summary>
              {toc}
            </details>
          ) : (
            <nav className="report-toc" aria-label="Report contents"><strong>Contents</strong>{toc}</nav>
          )}
          <div className="report-body">
            {report.sections.map((section) => {
              const open = printMode || !collapsed[section.key];
              return (
                <article key={section.key} id={`report-section-${section.key}`} data-section={section.key}
                  className={`result-card report-section ${section.available ? "" : "unavailable"} ${section.key}`}>
                  <h4>
                    <button type="button" className="report-section-toggle" aria-expanded={open} onClick={() => onToggle(section.key, open)}>
                      <span aria-hidden="true" className="report-caret">{open ? "▾" : "▸"}</span> {section.title}
                      {section.key === "executive_summary" && aiSummary && <span className="basis-badge ai">AI interpretation</span>}
                    </button>
                  </h4>
                  {open && (
                    <Fragment>
                      {!section.available && <p className="report-unavailable">Unavailable: {section.notice || "no data for this section"}</p>}
                      {section.available && section.notice && section.key !== "disclaimer" && <p className="report-notice">{section.notice}</p>}
                      {section.key === "executive_summary" && report.key_metrics.length > 0 && (
                        <div className="report-key-metrics" aria-label="Key metrics">
                          {report.key_metrics.map((metric) => (
                            <div key={metric.label} className="risk-kpi">
                              <span className="risk-kpi-label">{metric.label} <TagChip tag={metric.tag} /></span>
                              <strong>{metric.value ?? "N/A"}</strong>
                              {metric.value === null && <small className="muted">Not available</small>}
                            </div>
                          ))}
                        </div>
                      )}
                      {section.key === "sources" ? <SourcesTable sources={report.sources} highlight={highlight} />
                        : section.key === "conflicts" ? <ConflictCards conflicts={report.conflicts} blocks={section.blocks} sources={sources} onCite={onCite} />
                          : section.key === "disclaimer" ? <p className="report-notice">{section.notice || report.disclaimer}</p>
                            : section.available && (
                              <>
                                <MetricTable rows={section.table} sources={sources} onCite={onCite} label={`${section.title} metrics`} />
                                {section.charts.length > 0 && <ReportCharts keys={section.charts} charts={report.charts} renderKey={chartKey} onRendered={onChartRendered} />}
                                <BlockList blocks={section.blocks} sources={sources} onCite={onCite} />
                                {!section.table.length && !section.blocks.length && <p className="muted">No content for this section.</p>}
                              </>
                            )}
                    </Fragment>
                  )}
                </article>
              );
            })}
            <QualityCard quality={report.metadata.quality} />
            <footer className="report-disclaimer">
              <strong>Not financial advice.</strong> {report.disclaimer}
            </footer>
          </div>
        </div>
      )}
    </>
  );
}

/** How many charts the report draws, so the print flow knows when they are all rendered. */
export function countCharts(raw) {
  const report = normalizeReport(raw);
  return report.sections.filter((s) => s.available).reduce((total, s) => total + chartPlots(s.charts, report.charts).plots.length, 0);
}

// ---------- the tab ----------

export function ReportPanel({ ticker, taskId: requestedTaskId }) {
  const [taskId, setTaskId] = useState(requestedTaskId || null);
  const [report, setReport] = useState(null);
  const [state, setState] = useState("loading"); // loading | ready | empty | error | no-task
  const [error, setError] = useState("");
  const [busy, setBusy] = useState("");
  const [collapsed, setCollapsed] = useState({});
  const [activeSection, setActiveSection] = useState("");
  const [highlight, setHighlight] = useState(null);
  const [printMode, setPrintMode] = useState(false);
  const [chartKey, setChartKey] = useState(0);
  const [historyKey, setHistoryKey] = useState(0);
  const [toasts, setToasts] = useState([]);
  const narrow = useNarrow();
  const containerRef = useRef(null);
  const loadController = useRef(null);
  const actionController = useRef(null);
  const busyRef = useRef("");
  const chartWait = useRef(null);
  const timers = useRef([]);

  const toast = useCallback((kind, message) => {
    const id = Date.now() + Math.random();
    setToasts((list) => [...list.slice(-2), { id, kind, message }]);
    timers.current.push(setTimeout(() => setToasts((list) => list.filter((t) => t.id !== id)), kind === "error" ? 7000 : 4000));
  }, []);

  useEffect(() => () => {
    loadController.current?.abort();
    actionController.current?.abort();
    timers.current.forEach(clearTimeout);
  }, []);

  useEffect(() => { if (requestedTaskId) setTaskId(requestedTaskId); }, [requestedTaskId]);

  // reset everything that belongs to the previous report when the task changes
  useEffect(() => {
    setReport(null);
    setCollapsed({});
    setHighlight(null);
    setActiveSection("");
    setError("");
    setPrintMode(false);
  }, [taskId]);

  // no task chosen: open the latest report for this ticker
  useEffect(() => {
    if (taskId) return undefined;
    if (!ticker) { setState("no-task"); return undefined; }
    const controller = new AbortController();
    setState("loading");
    request(`/api/research/reports?ticker=${encodeURIComponent(ticker)}&limit=5`, { signal: controller.signal })
      .then((rows) => {
        const exact = arr(rows).find((row) => row.ticker === ticker);
        if (exact) setTaskId(exact.task_id);
        else setState("no-task");
      })
      .catch((loadError) => {
        if (loadError.name === "AbortError") return;
        setError(loadError.message);
        setState("error");
      });
    return () => controller.abort();
  }, [taskId, ticker]);

  const load = useCallback(async (id) => {
    loadController.current?.abort();
    const controller = new AbortController();
    loadController.current = controller;
    setState("loading");
    setError("");
    try {
      const data = await request(`/api/research/${id}/report`, { signal: controller.signal });
      if (controller.signal.aborted) return;
      setReport(data);
      setState("ready");
    } catch (loadError) {
      if (loadError.name === "AbortError" || controller.signal.aborted) return;
      if (/not generated|not found/i.test(loadError.message)) setState("empty");
      else { setError(loadError.message); setState("error"); }
    }
  }, []);

  useEffect(() => { if (taskId) load(taskId); }, [taskId, load]);

  // scrollspy: the active section is the last one whose top has passed the sticky tab bar
  useEffect(() => {
    if (state !== "ready" || !containerRef.current) return undefined;
    let frame = 0;
    const update = () => {
      frame = 0;
      const sections = [...(containerRef.current?.querySelectorAll("[data-section]") || [])];
      if (!sections.length) return;
      let current = sections[0].dataset.section;
      for (const element of sections) {
        if (element.getBoundingClientRect().top <= SCROLL_OFFSET) current = element.dataset.section;
      }
      const atBottom = window.innerHeight + window.scrollY >= document.documentElement.scrollHeight - 4;
      setActiveSection(atBottom ? sections[sections.length - 1].dataset.section : current);
    };
    const onScroll = () => { if (!frame) frame = requestAnimationFrame(update); };
    update();
    window.addEventListener("scroll", onScroll, { capture: true, passive: true });
    window.addEventListener("resize", onScroll);
    return () => {
      window.removeEventListener("scroll", onScroll, { capture: true });
      window.removeEventListener("resize", onScroll);
      if (frame) cancelAnimationFrame(frame);
    };
  }, [state, report, collapsed]);

  // print-friendly mode hides the rest of the app; Ctrl+P on the report tab also expands every section
  useEffect(() => {
    document.body.classList.toggle("report-print-mode", printMode);
    return () => document.body.classList.remove("report-print-mode");
  }, [printMode]);

  useEffect(() => {
    if (state !== "ready") return undefined;
    let added = false;
    const before = () => {
      if (!document.body.classList.contains("report-print-mode")) {
        added = true;
        flushSync(() => setPrintMode(true));
      }
    };
    const after = () => { if (added) { added = false; setPrintMode(false); } };
    window.addEventListener("beforeprint", before);
    window.addEventListener("afterprint", after);
    return () => { window.removeEventListener("beforeprint", before); window.removeEventListener("afterprint", after); };
  }, [state]);

  const onChartRendered = useCallback(() => {
    const wait = chartWait.current;
    if (!wait) return;
    wait.remaining -= 1;
    if (wait.remaining <= 0) wait.resolve();
  }, []);

  function waitForCharts(expected) {
    return new Promise((resolve) => {
      if (expected <= 0) { resolve(); return; }
      const finish = () => { chartWait.current = null; clearTimeout(timer); resolve(); };
      const timer = setTimeout(finish, PRINT_CHART_TIMEOUT_MS);
      chartWait.current = { remaining: expected, resolve: finish };
    });
  }

  async function openPrintView({ print }) {
    if (busyRef.current) return;
    busyRef.current = "print";
    setBusy("print");
    try {
      const charts = waitForCharts(countCharts(report));
      flushSync(() => { setPrintMode(true); setChartKey((key) => key + 1); });
      window.scrollTo({ top: 0 });
      await charts; // charts are re-rendered at print width in the light print theme
      await new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve)));
      if (print) window.print();
    } finally {
      busyRef.current = "";
      setBusy("");
    }
  }

  function exitPrintView() {
    setPrintMode(false);
    setChartKey((key) => key + 1);
  }

  function cite(id) {
    if (!document.getElementById(`report-source-${id}`)) {
      setCollapsed((current) => ({ ...current, sources: false }));
    }
    setHighlight(id);
    requestAnimationFrame(() => {
      const row = document.getElementById(`report-source-${id}`);
      if (!row) { toast("error", `Source [${id}] is not in this report's source list.`); return; }
      row.scrollIntoView({ behavior: "smooth", block: "center" });
      row.focus({ preventScroll: true });
    });
    timers.current.push(setTimeout(() => setHighlight((current) => (current === id ? null : current)), 2500));
  }

  function goTo(key) {
    setCollapsed((current) => ({ ...current, [key]: false }));
    requestAnimationFrame(() => document.getElementById(`report-section-${key}`)?.scrollIntoView({ behavior: "smooth", block: "start" }));
  }

  async function runAction(name, fn) {
    if (busyRef.current) return; // no duplicate requests
    busyRef.current = name;
    setBusy(name);
    actionController.current?.abort();
    const controller = new AbortController();
    actionController.current = controller;
    try {
      await fn(controller.signal);
    } catch (actionError) {
      if (actionError.name !== "AbortError") toast("error", actionError.message);
    } finally {
      if (actionController.current === controller) actionController.current = null;
      busyRef.current = "";
      setBusy("");
    }
  }

  function regenerate({ confirm = true } = {}) {
    if (!taskId) return;
    if (confirm && !window.confirm("Rebuild this report from the saved agent results? The agents are not run again, and the current report is replaced.")) return;
    runAction("regenerate", async (signal) => {
      const data = await request(`/api/research/${taskId}/report/regenerate`, { method: "POST", signal });
      setReport(data);
      setState("ready");
      setHistoryKey((key) => key + 1);
      toast("success", "Report regenerated from the saved agent results.");
    });
  }

  function exportAs(format) {
    runAction(format, async (signal) => {
      const name = await downloadReportFile(`/api/research/${taskId}/report/export?format=${format}`, `${normalizeReport(report).ticker}_research_report.${format}`, signal);
      toast("success", `Downloaded ${name}`);
    });
  }

  const history = <ReportHistory ticker={ticker} activeId={taskId} onOpen={setTaskId} refreshKey={historyKey} />;
  const shell = (children) => (
    <section id="research-panel-report" role="tabpanel" aria-labelledby="research-tab-report"
      className={`report-panel ${printMode ? "print-friendly" : ""}`} ref={containerRef} aria-busy={state === "loading" || !!busy}>
      {children}
      <Toasts toasts={toasts} onDismiss={(id) => setToasts((list) => list.filter((t) => t.id !== id))} />
    </section>
  );

  if (state === "loading") return shell(<><ReportSkeleton />{history}</>);
  if (state !== "ready" || !report) {
    return shell(
      <>
        <div className="result-card report-empty">
          {state === "error" ? (
            <>
              <h3>The report could not be loaded</h3>
              <p className="error" role="alert">{error || "Something went wrong."}</p>
              <button type="button" className="ghost-button" onClick={() => (taskId ? load(taskId) : setTaskId(null))}>Retry</button>
            </>
          ) : (
            <>
              <h3>Report not generated yet</h3>
              {taskId ? (
                <>
                  <p className="muted">The research run finished but no report was saved. Generate it from the saved agent results.</p>
                  <button type="button" className="primary-button" onClick={() => regenerate({ confirm: false })} disabled={!!busy}>
                    {busy === "regenerate" ? <><Spinner /> Generating...</> : "Generate report"}
                  </button>
                </>
              ) : (
                <>
                  <p className="muted">Run the research workflow for {ticker || "this company"} first. The report is written once the fundamental, technical and risk analyses finish.</p>
                  <button type="button" className="primary-button" onClick={() => document.querySelector(".wf-panel")?.scrollIntoView({ behavior: "smooth", block: "start" })}>
                    Go to Run research
                  </button>
                </>
              )}
            </>
          )}
        </div>
        {history}
      </>,
    );
  }

  const view = normalizeReport(report);
  const header = (
    <header className="result-card report-header">
      <div>
        <p className="report-kicker">Research report</p>
        <h3>{view.company_name || view.ticker} <span className="muted">({view.ticker}{view.market ? ` · ${view.market}` : ""})</span></h3>
        <p className="muted report-meta">
          <span>As of {view.as_of || "—"}</span>
          <span>Generated {fmtDateTime(view.generated_at)}</span>
          <span>{view.metadata.llm_used ? "AI interpretation on" : "Rule-based text"}</span>
          <span className="report-print-only">Status: {view.status === "complete" ? "Complete" : "Partial"}</span>
        </p>
        {view.question && <p className="wf-question">Question: “{view.question}”</p>}
      </div>
      <div className="report-header-side">
        <span className={`report-status ${view.status}`}>{view.status === "complete" ? "Complete" : "Partial"}</span>
        {printMode ? (
          <div className="report-actions">
            <button type="button" className="primary-button" onClick={() => openPrintView({ print: true })} disabled={!!busy}>
              {busy === "print" ? <><Spinner /> Preparing charts...</> : <>{Icon.print} Print</>}
            </button>
            <button type="button" className="ghost-button" onClick={exitPrintView}>Exit print view</button>
          </div>
        ) : (
          <div className="report-actions">
            <button type="button" className="ghost-button" onClick={() => regenerate()} disabled={!!busy}>
              {busy === "regenerate" ? <><Spinner /> Regenerating...</> : "Regenerate"}
            </button>
            <DownloadMenu busy={busy} onPdf={() => exportAs("pdf")} onMarkdown={() => exportAs("md")} onPrint={() => openPrintView({ print: false })} />
          </div>
        )}
      </div>
      {busy === "regenerate" && <div className="report-progress" role="progressbar" aria-label="Regenerating report" />}
    </header>
  );

  return shell(
    <>
      <ReportDocument report={report} printMode={printMode} collapsed={collapsed} highlight={highlight} onCite={cite}
        onToggle={(key, open) => setCollapsed((current) => ({ ...current, [key]: open }))} activeSection={activeSection} onGoTo={goTo}
        chartKey={chartKey} onChartRendered={onChartRendered} narrow={narrow} header={header} />
      {!printMode && history}
    </>,
  );
}
