import { useCallback, useEffect, useRef, useState } from "react";
import { apiUrl, notifyAuthExpired, readEventStream, request } from "./api.js";

const TERMINAL = new Set(["completed", "partial", "failed"]);
const AGENT_CARDS = ["fundamental", "technical", "news", "risk"];
const RETRYABLE = new Set(["fundamental", "technical", "news"]);
export const AGENT_TABS = { fundamental: "fundamentals", technical: "technical", news: "news", risk: "risk", report: "report" };
const LEVEL_ICONS = { info: "•", success: "✓", warning: "!", error: "✕" };
const STATUS_LABELS = {
  pending: "Pending", running: "Running", success: "Success", partial: "Partial", failed: "Failed",
  skipped: "Skipped", queued: "Queued", completed: "Completed",
};

function parseUtc(value) {
  if (!value) return null;
  return new Date(/[zZ]|[+-]\d\d:\d\d$/.test(value) ? value : `${value}Z`);
}

export function formatSeconds(seconds) {
  if (seconds === null || seconds === undefined || Number.isNaN(seconds)) return "—";
  if (seconds < 1) return `${Math.round(seconds * 1000)} ms`;
  if (seconds < 60) return `${seconds.toFixed(1)} s`;
  const minutes = Math.floor(seconds / 60);
  return `${minutes}m ${Math.round(seconds % 60)}s`;
}

function StatusBadge({ status }) {
  return <span className={`wf-badge ${status}`}>{STATUS_LABELS[status] || status}</span>;
}

function WorkflowNode({ node }) {
  if (!node) return null;
  const attempts = node.max_attempts ? `${node.attempts}/${node.max_attempts}` : null;
  return (
    <div className={`wf-node ${node.status}`} title={node.error || STATUS_LABELS[node.status]}>
      <strong>{node.label}</strong>
      <small>{STATUS_LABELS[node.status] || node.status}</small>
      <span className="wf-node-meta">
        {attempts && node.attempts > 0 && <span>try {attempts}</span>}
        {node.duration_seconds !== null && node.duration_seconds !== undefined && <span>{formatSeconds(node.duration_seconds)}</span>}
      </span>
    </div>
  );
}

function WorkflowGraph({ nodes }) {
  const byName = Object.fromEntries(nodes.map((node) => [node.name, node]));
  const arrow = <span className="wf-arrow" aria-hidden="true">→</span>;
  return (
    <div className="wf-graph" role="img" aria-label={nodes.map((n) => `${n.label}: ${n.status}`).join(", ")}>
      <WorkflowNode node={byName.plan} />{arrow}
      <WorkflowNode node={byName.collect} />{arrow}
      <div className="wf-parallel">
        <WorkflowNode node={byName.fundamental} />
        <WorkflowNode node={byName.technical} />
        <WorkflowNode node={byName.news} />
      </div>{arrow}
      <WorkflowNode node={byName.risk} />{arrow}
      <WorkflowNode node={byName.conflicts} />{arrow}
      <WorkflowNode node={byName.report} />
    </div>
  );
}

function AgentCards({ nodes, running, retrying, onRetry, onView }) {
  return (
    <div className="wf-agent-grid">
      {AGENT_CARDS.map((name) => {
        const node = nodes.find((item) => item.name === name);
        if (!node) return null;
        const canRetry = RETRYABLE.has(name) && ["failed", "partial"].includes(node.status) && !running;
        const hasResult = ["success", "partial"].includes(node.status);
        return (
          <article className={`wf-agent-card ${node.status}`} key={name}>
            <div className="wf-agent-head">
              <strong>{node.label}</strong>
              <StatusBadge status={node.status} />
            </div>
            <dl>
              <div><dt>Attempts</dt><dd>{node.attempts || 0}/{node.max_attempts}</dd></div>
              <div><dt>Duration</dt><dd>{formatSeconds(node.duration_seconds)}</dd></div>
            </dl>
            {node.error && <p className="wf-agent-error">{node.error}</p>}
            <div className="wf-agent-actions">
              {canRetry && (
                <button type="button" className="ghost-button" disabled={retrying === name} onClick={() => onRetry(name)}>
                  {retrying === name ? "Retrying..." : "Retry"}
                </button>
              )}
              {hasResult && (
                <button type="button" className="wf-link" onClick={() => onView(name)}>View result →</button>
              )}
            </div>
          </article>
        );
      })}
    </div>
  );
}

function ActivityLog({ events, live }) {
  const listRef = useRef(null);
  useEffect(() => {
    const list = listRef.current;
    if (list) list.scrollTop = list.scrollHeight;
  }, [events.length]);
  return (
    <details className="wf-log" open>
      <summary>
        Live activity <span className="muted">({events.length} events{live ? `, ${live}` : ""})</span>
      </summary>
      {events.length ? (
        <ol ref={listRef} aria-live="polite">
          {events.map((event) => (
            <li key={event.index} className={`wf-log-item ${event.level}`}>
              <span className="wf-log-icon" aria-label={event.level}>{LEVEL_ICONS[event.level] || "•"}</span>
              <time dateTime={event.timestamp}>{parseUtc(event.timestamp)?.toLocaleTimeString()}</time>
              <span className="wf-log-node">{event.node}</span>
              <span className="wf-log-message">
                {event.message}
                {event.duration !== null && event.duration !== undefined && <small> · {formatSeconds(event.duration)}</small>}
              </span>
            </li>
          ))}
        </ol>
      ) : <p className="muted">Waiting for the first event...</p>}
    </details>
  );
}

const CHECK_LABELS = { matched: "Matched", mismatch: "Mismatch", not_compared: "Not compared" };

function ConflictsPanel({ conflicts, checks, finished }) {
  return (
    <section className="wf-conflicts">
      <h4>Cross-agent conflicts</h4>
      {conflicts.length ? conflicts.map((conflict, index) => (
        <div className={`conflict-callout ${conflict.severity}`} key={index}>
          <strong>{conflict.title}</strong>
          <span className="wf-conflict-agents">
            {conflict.type === "mismatch" ? "figure mismatch" : "stance"} · {conflict.agents.join(" vs ")} · {conflict.severity}
          </span>
          <p>{conflict.explanation}</p>
          {conflict.resolution && (
            <p className={`wf-resolution ${conflict.resolution.status}`}>
              <span className="wf-badge">{conflict.resolution.status === "resolved" ? "Resolution" : "Unresolved"}</span>{" "}
              {conflict.resolution.summary}
            </p>
          )}
        </div>
      )) : <p className="muted">{finished ? "No conflicts between agents." : "Checked after all agents finish."}</p>}
      {checks?.length > 0 && (
        <div className="wf-checks">
          <h5>Cross-checks</h5>
          <ul>
            {checks.map((check, index) => (
              <li key={index}>
                <span className={`wf-check ${check.status}`}>{CHECK_LABELS[check.status] || check.status}</span>
                <span><strong>{check.check.replace("_", " ")}</strong> ({check.agents.join(" vs ")}): {check.note}</span>
              </li>
            ))}
          </ul>
        </div>
      )}
    </section>
  );
}

function PlanNotes({ notes }) {
  if (!notes?.length) return null;
  return (
    <div className="wf-plan-notes">
      <strong>Plan notes</strong>
      <ul>{notes.map((note) => <li key={note}>{note}</li>)}</ul>
    </div>
  );
}

function figureLabel(key) {
  return key.replaceAll("_", " ").replace(/\bpercent\b/, "%").replace(/^./, (c) => c.toUpperCase());
}

function figureValue(value) {
  if (typeof value === "number") return Number.isInteger(value) ? value.toLocaleString() : value.toLocaleString(undefined, { maximumFractionDigits: 2 });
  return String(value);
}

const SECTION_TITLES = {
  fundamental: "Fundamental", technical: "Technical", news: "News", risk: "Risk", market_data: "Collected market data",
};

function FullReportLink({ full, onOpen }) {
  if (!full) return null;
  if (full.status === "failed") return <p className="error" role="alert">{full.error}</p>;
  return (
    <div className={`wf-full-report ${full.status}`}>
      <span>
        <strong>Final step: tagged research report</strong> ·{" "}
        <span className={`report-status ${full.status}`}>{full.status}</span>
        {full.partial_reasons?.length > 0 && <small className="muted"> {full.partial_reasons.join(" ")}</small>}
      </span>
      <button type="button" className="primary-button" onClick={onOpen}>Open report</button>
    </div>
  );
}

function ReportView({ report, onOpen }) {
  if (!report?.generated) return null;
  return (
    <section className="wf-report" aria-labelledby="wf-report-title">
      <div className="wf-report-head">
        <h4 id="wf-report-title">Research report</h4>
        <span className="basis-badge calculated">Calculated from agent outputs</span>
      </div>
      <FullReportLink full={report.full_report} onOpen={onOpen} />
      {report.question && <p className="wf-question">Question: “{report.question}”</p>}
      <p className="wf-overview">{report.overview}</p>
      <div className="wf-report-grid">
        {Object.entries(report.sections).map(([name, section]) => (
          <article key={name} className={`wf-report-section ${section.status}`}>
            <header>
              <strong>{SECTION_TITLES[name] || name}</strong>
              <span className="muted">source: {section.source} · <StatusBadge status={section.status} /></span>
            </header>
            {Object.keys(section.figures).length ? (
              <dl>
                {Object.entries(section.figures).map(([key, value]) => (
                  <div key={key}><dt>{figureLabel(key)}</dt><dd>{figureValue(value)}</dd></div>
                ))}
              </dl>
            ) : <p className="muted">No figures: this analysis is unavailable.</p>}
            {section.data_gaps.length > 0 && (
              <details><summary>{section.data_gaps.length} data gap(s)</summary>
                <ul>{section.data_gaps.map((gap, index) => <li key={`${index}-${gap}`}>{gap}</li>)}</ul>
              </details>
            )}
          </article>
        ))}
      </div>
      {report.agent_issues.length > 0 && (
        <ul className="wf-issues">
          {report.agent_issues.map((issue) => (
            <li key={issue.agent}><StatusBadge status={issue.status} /> {issue.agent}{issue.error ? `: ${issue.error}` : ""}</li>
          ))}
        </ul>
      )}
      <p className="muted wf-disclaimer">{report.disclaimer}</p>
    </section>
  );
}

function GapBanner({ task }) {
  if (!task || !["partial", "failed"].includes(task.status)) return null;
  const lines = [...(task.unavailable || [])];
  if (task.report?.status === "not_generated" && task.report.reason) lines.push(`Report not generated. ${task.report.reason}.`);
  if (!lines.length && task.error_message) lines.push(task.error_message);
  return (
    <div className={`wf-banner ${task.status}`} role="alert">
      <strong>{task.status === "failed" ? "Research failed" : "Research finished with gaps"}</strong>
      <ul>{lines.map((line) => <li key={line}>{line}</li>)}</ul>
    </div>
  );
}

function HistoryTable({ history, activeId, onOpen }) {
  if (!history.length) return <p className="muted">Runs you start will be listed here.</p>;
  return (
    <div className="table-scroll">
      <table className="risk-table wf-history">
        <thead><tr><th>Ticker</th><th>Market</th><th>Status</th><th>Created</th><th>Duration</th><th /></tr></thead>
        <tbody>
          {history.map((run) => (
            <tr key={run.task_id} className={run.task_id === activeId ? "active" : ""}>
              <td><strong>{run.ticker}</strong></td>
              <td>{run.market}</td>
              <td><StatusBadge status={run.status} /></td>
              <td>{parseUtc(run.created_at)?.toLocaleString()}</td>
              <td>{formatSeconds(run.duration_seconds)}</td>
              <td><button type="button" className="wf-link" onClick={() => onOpen(run.task_id)}>Open</button></td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function WorkflowSkeleton() {
  return (
    <div className="wf-skeleton" aria-label="Loading workflow">
      <div className="skeleton-block" />
      <div className="skeleton-block tall" />
    </div>
  );
}

export function ResearchWorkflowPanel({ ticker, market, period, onViewResult, onFinished }) {
  const [taskId, setTaskId] = useState(null);
  const [task, setTask] = useState(null);
  const [events, setEvents] = useState([]);
  const [history, setHistory] = useState([]);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);
  const [starting, setStarting] = useState(false);
  const [retrying, setRetrying] = useState(null);
  const [live, setLive] = useState("");
  const [tracking, setTracking] = useState(0); // bump to (re)start live tracking
  const [question, setQuestion] = useState("");
  const [now, setNow] = useState(Date.now());
  const fetchedAt = useRef(Date.now());
  const lastIndex = useRef(-1);
  const finishedFor = useRef(null);
  const pendingRun = useRef(null); // {taskId, url}: a queued run this tab must execute via POST run_url
  const onFinishedRef = useRef(onFinished);
  onFinishedRef.current = onFinished; // a ref, so a new callback each render does not restart the stream

  const loadHistory = useCallback(async () => {
    try {
      setHistory(await request("/api/research"));
    } catch {
      /* the history table is secondary; the run view still works */
    }
  }, []);

  const loadStatus = useCallback(async (id) => {
    const status = await request(`/api/research/${id}/status`);
    fetchedAt.current = Date.now();
    setTask(status);
    return status;
  }, []);

  const appendEvents = useCallback((items) => {
    const fresh = items.filter((item) => item.index > lastIndex.current);
    if (!fresh.length) return;
    lastIndex.current = fresh[fresh.length - 1].index;
    setEvents((current) => [...current, ...fresh]);
  }, []);

  useEffect(() => { loadHistory(); }, [loadHistory]);

  // Live tracking. A queued run is executed by POST run_url, which streams its progress (SSE over fetch); a run
  // already going is followed with EventSource. Either way, if the stream drops or times out we fall back to
  // polling GET /status and /events?after=<last index> every 2s. Stops on unmount and when the task finishes.
  useEffect(() => {
    if (!taskId || !tracking) return undefined;
    let stopped = false;
    let source = null;
    let timer = null;
    const controller = new AbortController();

    const finish = async () => {
      if (stopped) return;
      stopped = true;
      source?.close();
      controller.abort();
      clearInterval(timer);
      setLive("");
      const status = await loadStatus(taskId).catch(() => null);
      loadHistory();
      if (status && finishedFor.current !== `${taskId}:${tracking}`) {
        finishedFor.current = `${taskId}:${tracking}`;
        onFinishedRef.current?.(status);
      }
    };

    const poll = async () => {
      try {
        const page = await request(`/api/research/${taskId}/events?after=${lastIndex.current}`);
        appendEvents(page.events);
        const status = await loadStatus(taskId);
        if (page.finished || TERMINAL.has(status.status)) finish();
      } catch (pollError) {
        setError(pollError.message);
      }
    };

    const startPolling = () => {
      if (stopped || timer) return;
      setLive("polling every 2s");
      poll();
      timer = setInterval(poll, 2000);
    };

    const runQueued = async (url) => {
      setLive("live");
      try {
        const response = await fetch(apiUrl(`${url}?after=${lastIndex.current}`), {
          method: "POST", credentials: "include", headers: { Accept: "text/event-stream" }, signal: controller.signal,
        });
        if (!response.ok || !response.body) {
          if (response.status === 401) notifyAuthExpired(url);
          const body = await response.json().catch(() => ({}));
          throw new Error(typeof body.detail === "string" ? body.detail : `Could not start the run (HTTP ${response.status})`);
        }
        let done = false;
        await readEventStream(response, (item) => {
          if (item.event === "done") { done = true; return; }
          if (item.event === "message" && item.data) {
            appendEvents([JSON.parse(item.data)]);
            loadStatus(taskId).catch(() => {});
          }
        }, controller.signal);
        if (done) finish();
        else startPolling(); // stream cut (time limit, network): the run state is in the database, keep polling
      } catch (runError) {
        if (stopped || runError.name === "AbortError") return;
        setError(runError.message);
        startPolling();
      }
    };

    const pending = pendingRun.current;
    if (pending && pending.taskId === taskId) {
      pendingRun.current = null;
      runQueued(pending.url);
    } else if (typeof EventSource === "undefined") {
      startPolling();
    } else {
      setLive("live");
      source = new EventSource(apiUrl(`/api/research/${taskId}/events?after=${lastIndex.current}`), { withCredentials: true });
      source.onmessage = (message) => {
        appendEvents([JSON.parse(message.data)]);
        loadStatus(taskId).catch(() => {});
      };
      source.addEventListener("done", finish);
      source.addEventListener("timeout", () => { source.close(); startPolling(); });
      source.onerror = () => {
        if (stopped) return;
        source.close();
        source = null;
        startPolling();
      };
    }
    return () => {
      stopped = true;
      source?.close();
      controller.abort();
      clearInterval(timer);
    };
  }, [taskId, tracking, appendEvents, loadStatus, loadHistory]);

  const running = task && !TERMINAL.has(task.status);
  useEffect(() => {
    if (!running) return undefined;
    const timer = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, [running]);

  async function openRun(id) {
    setError("");
    setLoading(true);
    setTask(null);
    setEvents([]);
    lastIndex.current = -1;
    setTaskId(id);
    try {
      const [status, page] = await Promise.all([loadStatus(id), request(`/api/research/${id}/events?after=-1`)]);
      appendEvents(page.events);
      finishedFor.current = TERMINAL.has(status.status) ? `${id}:none` : null;
      if (status.status === "queued" && status.run_url) pendingRun.current = { taskId: id, url: status.run_url };
      if (!TERMINAL.has(status.status)) setTracking((value) => value + 1);
    } catch (openError) {
      setError(openError.message);
    } finally {
      setLoading(false);
    }
  }

  async function runResearch() {
    if (!ticker) return;
    setError("");
    setStarting(true);
    try {
      const started = await request("/api/research", {
        method: "POST",
        body: JSON.stringify({ ticker, market, period, ...(question.trim() ? { question: question.trim() } : {}) }),
      });
      setTask(null);
      setEvents([]);
      lastIndex.current = -1;
      pendingRun.current = { taskId: started.task_id, url: started.run_url || `/api/research/${started.task_id}/run` };
      setTaskId(started.task_id);
      setLoading(true);
      await loadStatus(started.task_id).catch(() => null);
      setLoading(false);
      setTracking((value) => value + 1);
      loadHistory();
    } catch (startError) {
      setError(startError.message);
      setLoading(false);
    } finally {
      setStarting(false);
    }
  }

  async function retryAgent(agent) {
    setError("");
    setRetrying(agent);
    try {
      const queued = await request(`/api/research/${taskId}/retry/${agent}`, { method: "POST" });
      pendingRun.current = { taskId, url: queued.run_url || `/api/research/${taskId}/run` };
      await loadStatus(taskId);
      setTracking((value) => value + 1);
    } catch (retryError) {
      setError(retryError.message);
    } finally {
      setRetrying(null);
    }
  }

  const elapsed = task?.elapsed_seconds !== null && task?.elapsed_seconds !== undefined
    ? task.elapsed_seconds + (running ? (now - fetchedAt.current) / 1000 : 0)
    : null;

  return (
    <section className="result-card wf-panel" aria-labelledby="wf-title">
      <header className="wf-header">
        <div>
          <p className="eyebrow">RESEARCH WORKFLOW</p>
          <h3 id="wf-title">{task ? `Supervisor run · ${task.ticker}` : "Multi-agent research"}</h3>
          <p className="muted">
            {task
              ? `${task.market} · ${task.period} · started ${parseUtc(task.created_at)?.toLocaleString()}`
              : "Runs the fundamental, technical and news agents in parallel, then risk, conflicts and the report check."}
          </p>
        </div>
        <div className="wf-header-actions">
          {task && <StatusBadge status={task.status} />}
          {task && <span className="wf-elapsed">{formatSeconds(elapsed)}</span>}
          <button type="button" className="primary-button" disabled={!ticker || starting || running}
            onClick={runResearch} title={ticker ? "" : "Select a company first"}>
            {starting ? "Starting..." : running ? "Running..." : `Run research${ticker ? ` for ${ticker}` : ""}`}
          </button>
        </div>
      </header>

      <label className="wf-question-field">
        <span>Research question <span className="muted">(optional)</span></span>
        <input
          value={question}
          maxLength={500}
          onChange={(event) => setQuestion(event.target.value)}
          placeholder="e.g. How risky is this stock and what does the news say?"
          disabled={running || starting}
        />
      </label>

      {task && (
        <div className="wf-progress" role="progressbar" aria-valuemin={0} aria-valuemax={100}
          aria-valuenow={task.progress_percent} aria-label="Research progress">
          <span className={task.status} style={{ width: `${task.progress_percent}%` }} />
        </div>
      )}

      {error && <p className="error" role="alert">{error}</p>}
      {loading && !task && <WorkflowSkeleton />}

      {!task && !loading && (
        <p className="wf-empty muted">
          {ticker ? `Press "Run research" to analyse ${ticker} with every agent.` : "Search for and select a company to run the full research workflow."}
        </p>
      )}

      {task && (
        <>
          <GapBanner task={task} />
          {task.question && <p className="wf-question">Question: “{task.question}”</p>}
          <PlanNotes notes={task.plan_notes} />
          <WorkflowGraph nodes={task.agents} />
          <AgentCards nodes={task.agents} running={running} retrying={retrying} onRetry={retryAgent}
            onView={(agent) => onViewResult?.(agent, task)} />
          <div className="wf-two-col">
            <ActivityLog events={events} live={live} />
            <ConflictsPanel conflicts={task.conflicts || []} checks={task.cross_checks} finished={!running} />
          </div>
          <ReportView report={task.report} onOpen={() => onViewResult?.("report", task)} />
        </>
      )}

      <details className="wf-history-wrap" open={!task}>
        <summary>Run history ({history.length})</summary>
        <HistoryTable history={history} activeId={taskId} onOpen={openRun} />
      </details>
    </section>
  );
}
