import { Fragment, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { request } from "./api.js";
import { RiskPlot } from "./risk-panel.jsx";

const TAG_LABELS = { FACT: "Fact", CALCULATED: "Calculated", AI: "AI" };
const TAG_HELP = {
  FACT: "Data from a cited source",
  CALCULATED: "Computed in code from the data",
  AI: "AI interpretation of the computed facts",
};

const fmtDate = (value) => (value ? new Date(value).toLocaleDateString() : "—");
const fmtDateTime = (value) => (value ? new Date(value).toLocaleString() : "—");
const fmtRatio = (value) => (value === null || value === undefined ? "n/a" : `${Math.round(value * 100)}%`);

export function TagChip({ tag }) {
  return (
    <span className={`report-tag ${tag.toLowerCase()}`} title={TAG_HELP[tag]} aria-label={`${TAG_LABELS[tag]}: ${TAG_HELP[tag]}`}>
      {TAG_LABELS[tag]}
    </span>
  );
}

function Citations({ ids, sources, onCite }) {
  if (!ids?.length) return null;
  return (
    <span className="report-cites">
      {ids.map((id) => {
        const source = sources[id];
        const tip = source
          ? `${source.title}${source.published_at ? `, published ${fmtDate(source.published_at)}` : ""}, retrieved ${fmtDate(source.retrieved_at)}`
          : `Source ${id} is missing`;
        return (
          <button type="button" key={id} className="report-cite" title={tip} aria-label={`Source ${id}: ${tip}`}
            onClick={() => onCite(id)}>[{id}]</button>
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
    <div className="table-scroll">
      <table className="report-table" aria-label={label}>
        <thead><tr><th>Metric</th><th>Value</th><th>Period</th><th>Tag</th><th>Source</th></tr></thead>
        <tbody>
          {rows.map((row) => (
            <tr key={row.label} title={row.method || undefined}>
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

function ReportCharts({ keys, charts }) {
  const plots = useMemo(() => {
    const out = [];
    const price = charts.price || [];
    const dates = price.map((p) => p.date);
    const series = (key, name, extra = {}) => ({ x: dates, y: price.map((p) => p[key] ?? null), name, type: "scatter", mode: "lines", ...extra });
    if (keys.includes("price") && price.length) {
      const traces = [series("close", "Close", { line: { width: 2 } })];
      for (const [key, name] of [["sma_20", "SMA 20"], ["sma_50", "SMA 50"], ["sma_200", "SMA 200"], ["ema_12", "EMA 12"], ["ema_26", "EMA 26"]]) {
        if (price.some((p) => p[key] !== null && p[key] !== undefined)) traces.push(series(key, name, { line: { width: 1 } }));
      }
      out.push({ id: "price", label: "Price with moving averages", traces, layout: { yaxis: { title: "Price" } } });
    }
    if (keys.includes("momentum") && price.some((p) => p.rsi_14 !== null && p.rsi_14 !== undefined)) {
      out.push({
        id: "momentum",
        label: "RSI 14 and MACD",
        traces: [
          series("rsi_14", "RSI 14", { yaxis: "y" }),
          series("macd", "MACD", { yaxis: "y2" }),
          series("macd_signal", "Signal", { yaxis: "y2", line: { dash: "dot" } }),
        ],
        layout: { yaxis: { title: "RSI", range: [0, 100] }, yaxis2: { title: "MACD", overlaying: "y", side: "right", showgrid: false } },
      });
    }
    if (keys.includes("drawdown") && charts.drawdown?.length) {
      out.push({
        id: "drawdown",
        label: "Drawdown from previous high",
        traces: [{ x: charts.drawdown.map((p) => p.date), y: charts.drawdown.map((p) => p.drawdown), type: "scatter", mode: "lines", fill: "tozeroy", name: "Drawdown %" }],
        layout: { yaxis: { title: "%" } },
      });
    }
    if (keys.includes("sentiment") && charts.sentiment) {
      const s = charts.sentiment;
      out.push({
        id: "sentiment",
        label: "Article sentiment",
        traces: [{ x: ["Positive", "Neutral", "Negative"], y: [s.positive, s.neutral, s.negative], type: "bar", marker: { color: ["#12b76a", "#98a2b3", "#f04438"] } }],
        layout: { yaxis: { title: "Articles" } },
      });
    }
    return out;
  }, [keys, charts]);
  if (!plots.length) return null;
  return (
    <div className="report-charts">
      {plots.map((plot) => <RiskPlot key={plot.id} label={plot.label} traces={plot.traces} layout={plot.layout} height={260} />)}
    </div>
  );
}

function ConflictCards({ conflicts, blocks, sources, onCite }) {
  if (!conflicts.length) return <BlockList blocks={blocks} sources={sources} onCite={onCite} />;
  return (
    <div className="conflict-callouts">
      {conflicts.map((conflict, index) => (
        <div key={index} className={`conflict-callout ${conflict.severity || ""}`} role="note">
          <strong>{conflict.title}</strong>
          <div className="report-agents">
            {conflict.agents.map((agent) => <span key={agent} className="event-type-badge">{agent}</span>)}
            {conflict.severity && <span className="report-severity">{conflict.severity} severity</span>}
            <TagChip tag="CALCULATED" />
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
  if (!sources.length) return <p className="muted">No sources were recorded.</p>;
  return (
    <div className="table-scroll">
      <table className="report-table" aria-label="Report sources">
        <thead><tr><th>#</th><th>Type</th><th>Title</th><th>Published</th><th>Retrieved</th></tr></thead>
        <tbody>
          {sources.map((source) => (
            <tr key={source.id} id={`report-source-${source.id}`} className={highlight === source.id ? "report-highlight" : ""}>
              <td>[{source.id}]</td>
              <td>{source.type.replaceAll("_", " ")}</td>
              <td>
                {source.url ? <a href={source.url} target="_blank" rel="noreferrer noopener">{source.title}</a> : source.title}
                {source.provider && <small className="muted"> · {source.provider}</small>}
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
  if (!quality) return null;
  const items = [
    ["Citation coverage", fmtRatio(quality.citation_coverage), "Share of FACT statements that cite a source"],
    ["Citation validity", fmtRatio(quality.citation_validity), "Cited sources that exist, have a well-formed URL and a date"],
    ["Section completeness", fmtRatio(quality.section_completeness), `${quality.sections_available} of ${quality.sections_required} sections available`],
    ["Number grounding", quality.grounding_pass_rate === null ? "n/a" : fmtRatio(quality.grounding_pass_rate),
      quality.ai_sentences_checked ? `${quality.ai_sentences_removed} of ${quality.ai_sentences_checked} AI sentences removed` : "No AI text to check"],
    ["Generation time", quality.generation_seconds !== null && quality.generation_seconds !== undefined ? `${quality.generation_seconds}s` : "—", "Time to build the report"],
  ];
  if (quality.llm_input_tokens) items.push(["LLM tokens", `${quality.llm_input_tokens} in / ${quality.llm_output_tokens ?? "?"} out`,
    quality.llm_cost_usd ? `About $${quality.llm_cost_usd}` : "Cost not reported"]);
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
    <div className="risk-skeleton" role="status" aria-label="Loading report">
      <span className="sr-only">Loading the research report...</span>
      <div className="skeleton-block tall" />
      <div className="risk-kpi-grid">{Array.from({ length: 4 }, (_, i) => <div className="skeleton-block" key={i} />)}</div>
      <div className="skeleton-block chart" />
    </div>
  );
}

async function download(path, fallbackName) {
  const response = await fetch(path, { credentials: "include" });
  if (!response.ok) {
    const body = await response.json().catch(() => ({}));
    throw new Error(body.detail || "Download failed. Please try again.");
  }
  const blob = await response.blob();
  const match = /filename="([^"]+)"/.exec(response.headers.get("content-disposition") || "");
  const url = URL.createObjectURL(blob);
  const link = Object.assign(document.createElement("a"), { href: url, download: match?.[1] || fallbackName });
  document.body.append(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

function ReportHistory({ ticker, activeId, onOpen, refreshKey }) {
  const [filter, setFilter] = useState(ticker || "");
  const [items, setItems] = useState(null);
  const [error, setError] = useState("");
  useEffect(() => { setFilter(ticker || ""); }, [ticker]);
  useEffect(() => {
    let active = true;
    const handle = setTimeout(() => {
      const query = filter.trim() ? `?ticker=${encodeURIComponent(filter.trim())}` : "";
      request(`/api/research/reports${query}`)
        .then((rows) => { if (active) { setItems(rows); setError(""); } })
        .catch((loadError) => { if (active) setError(loadError.message); });
    }, 250);
    return () => { active = false; clearTimeout(handle); };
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
              <button type="button" className={item.task_id === activeId ? "active" : ""} onClick={() => onOpen(item.task_id)}>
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

export function ReportPanel({ ticker, taskId: requestedTaskId }) {
  const [taskId, setTaskId] = useState(requestedTaskId || null);
  const [report, setReport] = useState(null);
  const [state, setState] = useState("idle"); // idle | loading | ready | empty | error
  const [error, setError] = useState("");
  const [actionError, setActionError] = useState("");
  const [busy, setBusy] = useState("");
  const [collapsed, setCollapsed] = useState({});
  const [activeSection, setActiveSection] = useState("");
  const [highlight, setHighlight] = useState(null);
  const [printMode, setPrintMode] = useState(false);
  const [historyKey, setHistoryKey] = useState(0);
  const containerRef = useRef(null);

  useEffect(() => { if (requestedTaskId) setTaskId(requestedTaskId); }, [requestedTaskId]);

  // no task chosen: open the latest report for this ticker
  useEffect(() => {
    if (taskId || !ticker) return undefined;
    let active = true;
    setState("loading");
    request(`/api/research/reports?ticker=${encodeURIComponent(ticker)}&limit=1`)
      .then((rows) => {
        if (!active) return;
        const exact = rows.find((row) => row.ticker === ticker) || null;
        if (exact) setTaskId(exact.task_id);
        else setState("empty");
      })
      .catch((loadError) => { if (active) { setError(loadError.message); setState("error"); } });
    return () => { active = false; };
  }, [taskId, ticker]);

  const load = useCallback(async (id) => {
    setState("loading");
    setError("");
    try {
      setReport(await request(`/api/research/${id}/report`));
      setState("ready");
    } catch (loadError) {
      if (/not generated/i.test(loadError.message)) setState("empty");
      else { setError(loadError.message); setState("error"); }
    }
  }, []);

  useEffect(() => { if (taskId) load(taskId); }, [taskId, load]);

  // scrollspy: the active section is the last one whose top has passed the sticky tab bar
  useEffect(() => {
    if (!report || !containerRef.current) return undefined;
    let frame = 0;
    const update = () => {
      frame = 0;
      const sections = [...(containerRef.current?.querySelectorAll("[data-section]") || [])];
      let current = sections[0]?.dataset.section || "";
      for (const element of sections) {
        if (element.getBoundingClientRect().top <= 170) current = element.dataset.section;
      }
      setActiveSection(current);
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
  }, [report, collapsed]);

  useEffect(() => {
    document.body.classList.toggle("report-print-mode", printMode);
    return () => document.body.classList.remove("report-print-mode");
  }, [printMode]);

  const sources = useMemo(() => Object.fromEntries((report?.sources || []).map((s) => [s.id, s])), [report]);

  function cite(id) {
    setCollapsed((current) => ({ ...current, sources: false }));
    setHighlight(id);
    requestAnimationFrame(() => document.getElementById(`report-source-${id}`)?.scrollIntoView({ behavior: "smooth", block: "center" }));
    setTimeout(() => setHighlight((current) => (current === id ? null : current)), 2500);
  }

  function goTo(key) {
    setCollapsed((current) => ({ ...current, [key]: false }));
    document.getElementById(`report-section-${key}`)?.scrollIntoView({ behavior: "smooth", block: "start" });
  }

  async function regenerate() {
    setBusy("regenerate");
    setActionError("");
    try {
      setReport(await request(`/api/research/${taskId}/report/regenerate`, { method: "POST" }));
      setState("ready");
      setHistoryKey((key) => key + 1);
    } catch (regenError) {
      setActionError(regenError.message);
    } finally {
      setBusy("");
    }
  }

  async function exportAs(format) {
    setBusy(format);
    setActionError("");
    try {
      await download(`/api/research/${taskId}/report/export?format=${format}`, `${report.ticker}-report.${format}`);
    } catch (downloadError) {
      setActionError(downloadError.message);
    } finally {
      setBusy("");
    }
  }

  const history = <ReportHistory ticker={ticker} activeId={taskId} onOpen={setTaskId} refreshKey={historyKey} />;

  if (state === "loading" || state === "idle") {
    return <section id="research-panel-report" role="tabpanel" aria-labelledby="research-tab-report" className="report-panel"><ReportSkeleton />{history}</section>;
  }
  if (state === "empty" || state === "error") {
    return (
      <section id="research-panel-report" role="tabpanel" aria-labelledby="research-tab-report" className="report-panel">
        <div className="result-card report-empty">
          {state === "empty" ? (
            <>
              <h3>Report not generated yet</h3>
              <p className="muted">Run the research workflow above. The report is written once the fundamental, technical and risk analyses finish.</p>
            </>
          ) : (
            <>
              <h3>The report could not be loaded</h3>
              <p className="error" role="alert">{error}</p>
              {taskId && <button type="button" className="ghost-button" onClick={() => load(taskId)}>Try again</button>}
            </>
          )}
        </div>
        {history}
      </section>
    );
  }

  const aiSummary = report.executive_summary.some((block) => block.tag === "AI");
  const partialReasons = report.metadata?.partial_reasons || [];
  const unavailable = Object.entries(report.unavailable || {});
  const sectionByKey = Object.fromEntries(report.sections.map((s) => [s.key, s]));

  return (
    <section id="research-panel-report" role="tabpanel" aria-labelledby="research-tab-report"
      className={`report-panel ${printMode ? "print-friendly" : ""}`} ref={containerRef}>
      <header className="result-card report-header">
        <div>
          <p className="report-kicker">Research report</p>
          <h3>{report.company_name || report.ticker} <span className="muted">({report.ticker} · {report.market})</span></h3>
          <p className="muted">
            As of {report.as_of || "—"} · Generated {fmtDateTime(report.generated_at)}
            {report.metadata?.llm_used ? " · AI interpretation on" : " · Rule-based text"}
          </p>
          {report.question && <p className="wf-question">Question: “{report.question}”</p>}
        </div>
        <div className="report-header-side">
          <span className={`report-status ${report.status}`}>{report.status === "complete" ? "Complete" : "Partial"}</span>
          <div className="report-actions">
            <button type="button" className="ghost-button" onClick={regenerate} disabled={!!busy}>{busy === "regenerate" ? "Regenerating..." : "Regenerate"}</button>
            <button type="button" className="ghost-button" onClick={() => exportAs("pdf")} disabled={!!busy}>{busy === "pdf" ? "Preparing..." : "Download PDF"}</button>
            <button type="button" className="ghost-button" onClick={() => exportAs("md")} disabled={!!busy}>{busy === "md" ? "Preparing..." : "Download Markdown"}</button>
            <button type="button" className="ghost-button" aria-pressed={printMode} onClick={() => setPrintMode((on) => !on)}>
              {printMode ? "Exit print view" : "Print-friendly view"}
            </button>
            {printMode && <button type="button" className="primary-button" onClick={() => window.print()}>Print</button>}
          </div>
        </div>
      </header>
      {actionError && <p className="error" role="alert">{actionError}</p>}

      {report.status === "partial" && (
        <div className="report-partial" role="alert">
          <strong>Partial report.</strong>
          {unavailable.length > 0 && (
            <ul>{unavailable.map(([key, reason]) => <li key={key}><button type="button" className="link-button" onClick={() => goTo(key)}>{sectionByKey[key]?.title || key}</button>: {reason}</li>)}</ul>
          )}
          {partialReasons.filter((r) => !unavailable.some(([, reason]) => reason === r)).length > 0 && (
            <ul>{partialReasons.filter((r) => !unavailable.some(([, reason]) => reason === r)).map((reason) => <li key={reason}>{reason}</li>)}</ul>
          )}
        </div>
      )}

      <div className="report-layout">
        <nav className="report-toc" aria-label="Report contents">
          <strong>Contents</strong>
          <ol>
            {report.sections.map((section) => (
              <li key={section.key}>
                <button type="button" className={`${activeSection === section.key ? "active" : ""} ${section.available ? "" : "unavailable"}`}
                  aria-current={activeSection === section.key ? "true" : undefined} onClick={() => goTo(section.key)}>
                  {section.title}{!section.available && <span className="sr-only"> (unavailable)</span>}
                </button>
              </li>
            ))}
          </ol>
          <p className="report-legend">
            <TagChip tag="FACT" /> <TagChip tag="CALCULATED" /> <TagChip tag="AI" />
          </p>
        </nav>

        <div className="report-body">
          {report.sections.map((section) => {
            const open = !collapsed[section.key];
            return (
              <article key={section.key} id={`report-section-${section.key}`} data-section={section.key}
                className={`result-card report-section ${section.available ? "" : "unavailable"} ${section.key}`}>
                <h4>
                  <button type="button" className="report-section-toggle" aria-expanded={open}
                    onClick={() => setCollapsed((current) => ({ ...current, [section.key]: open }))}>
                    <span aria-hidden="true">{open ? "▾" : "▸"}</span> {section.title}
                    {section.key === "executive_summary" && aiSummary && <span className="basis-badge ai">AI interpretation</span>}
                  </button>
                </h4>
                {open && (
                  <Fragment>
                    {section.notice && <p className={section.available ? "report-notice" : "report-unavailable"}>{section.notice}</p>}
                    {section.key === "executive_summary" && (
                      <div className="report-key-metrics" aria-label="Key metrics">
                        {report.key_metrics.map((metric) => (
                          <div key={metric.label} className="risk-kpi">
                            <span className="risk-kpi-label">{metric.label} <TagChip tag={metric.tag} /></span>
                            <strong>{metric.value ?? "—"}</strong>
                            {metric.value === null && <small className="muted">Not available</small>}
                          </div>
                        ))}
                      </div>
                    )}
                    {section.key === "sources" ? <SourcesTable sources={report.sources} highlight={highlight} />
                      : section.key === "conflicts" ? <ConflictCards conflicts={report.conflicts} blocks={section.blocks} sources={sources} onCite={cite} />
                      : (
                        <>
                          <MetricTable rows={section.table} sources={sources} onCite={cite} label={`${section.title} metrics`} />
                          <ReportCharts keys={section.charts} charts={report.charts || {}} />
                          <BlockList blocks={section.blocks} sources={sources} onCite={cite} />
                        </>
                      )}
                  </Fragment>
                )}
              </article>
            );
          })}
          <QualityCard quality={report.metadata?.quality} />
          <footer className="report-disclaimer" role="contentinfo">
            <strong>Not financial advice.</strong> {report.disclaimer}
          </footer>
        </div>
      </div>
      {!printMode && history}
    </section>
  );
}
