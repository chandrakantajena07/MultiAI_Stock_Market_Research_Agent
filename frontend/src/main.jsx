import { StrictMode, useEffect, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import {
  formatMoney,
  formatNumber as formatNumeric,
  formatPercent,
  formatPrice,
} from "./format.js";
import { request, AUTH_EXPIRED_EVENT } from "./api.js";
import {
  DataQualityDrawer,
  NewsSentimentPanel,
  PeerComparisonTable,
  ResearchOverview,
  StockHeader,
  TechnicalDashboard,
  researchTabs,
} from "./research-dashboard.jsx";
import { RiskPanel, RiskPrintSummary, riskMarkdown } from "./risk-panel.jsx";
import { AGENT_TABS, ResearchWorkflowPanel } from "./workflow-panel.jsx";
import { ReportPanel } from "./report-panel.jsx";
import "./styles.css";

let googleCredentialHandler = null;

function AuthForm({ onLogin, googleClientId, googleConfigError }) {
  const [mode, setMode] = useState("login");
  const [form, setForm] = useState({});
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);
  const [googleButtonError, setGoogleButtonError] = useState("");
  const googleButtonRef = useRef(null);

  googleCredentialHandler = async (credential) => {
    setError("");
    setNotice("");
    setBusy(true);
    try {
      const result = await request("/api/auth/google", {
        method: "POST",
        body: JSON.stringify({ credential }),
      });
      onLogin(result.user);
    } catch (requestError) {
      setError(requestError.message);
    } finally {
      setBusy(false);
    }
  };

  useEffect(() => {
    if (!googleClientId) return undefined;
    let active = true;
    let attempts = 0;
    let timeoutId;

    function renderGoogleButton() {
      if (!active || !googleButtonRef.current) return;
      if (!window.google?.accounts?.id) {
        if (attempts++ < 25) {
          timeoutId = window.setTimeout(renderGoogleButton, 200);
        } else {
          setGoogleButtonError("Google sign-in could not load. Check your connection and try again.");
        }
        return;
      }

      if (window.__stockResearchGoogleClientId !== googleClientId) {
        window.google.accounts.id.initialize({
          client_id: googleClientId,
          callback: ({ credential }) => googleCredentialHandler?.(credential),
        });
        window.__stockResearchGoogleClientId = googleClientId;
      }
      googleButtonRef.current.replaceChildren();
      window.google.accounts.id.renderButton(googleButtonRef.current, {
        type: "standard",
        theme: "outline",
        size: "large",
        shape: "rectangular",
        text: mode === "login" ? "continue_with" : "signup_with",
        width: Math.min(360, googleButtonRef.current.clientWidth),
      });
    }

    renderGoogleButton();
    return () => {
      active = false;
      window.clearTimeout(timeoutId);
    };
  }, [googleClientId, mode]);

  function update(event) {
    const { name, value } = event.target;
    setForm((current) => ({ ...current, [name]: value }));
  }

  function switchMode(nextMode) {
    setMode(nextMode);
    setForm((current) => ({ ...current, password: "", confirm_password: "" }));
    setError("");
    setNotice("");
  }

  async function submit(event) {
    event.preventDefault();
    setError("");
    setNotice("");
    setBusy(true);
    try {
      if (mode === "register") {
        await request("/api/auth/register", {
          method: "POST",
          body: JSON.stringify(form),
        });
        setMode("login");
        setForm({ email: form.email, password: "", confirm_password: "" });
        setNotice("Your account is ready. Sign in to continue.");
      } else {
        const result = await request("/api/auth/login", {
          method: "POST",
          body: JSON.stringify(form),
        });
        onLogin(result.user);
      }
    } catch (requestError) {
      setError(requestError.message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <main className="auth-page">
      <section className="intro">
        <p className="eyebrow">STOCK RESEARCH WORKSPACE</p>
        <h1>Research with clarity.</h1>
        <p className="intro-copy">
          Company fundamentals, market data, and your research history in one
          focused workspace.
        </p>
        <div className="feature-list">
          <span>01</span><p>Explore US, NSE, and BSE-listed companies</p>
          <span>02</span><p>Review fundamentals and historical performance</p>
          <span>03</span><p>Keep watchlists and research reports together</p>
        </div>
        <p className="auth-data-note">Market information powered by Yahoo Finance.</p>
      </section>

      <section className="auth-card">
        <div className="auth-brand"><div className="brand-mark">SR</div><span>Stock Research</span></div>
        <h2>{mode === "login" ? "Welcome back" : "Create your account"}</h2>
        <p className="muted">
          {mode === "login"
            ? "Sign in to pick up where your research left off."
            : "Create an account to save your research and watchlists."}
        </p>
        <div className="switcher">
          <button className={mode === "login" ? "selected" : ""} onClick={() => switchMode("login")}>
            Sign in
          </button>
          <button className={mode === "register" ? "selected" : ""} onClick={() => switchMode("register")}>
            Register
          </button>
        </div>
        <form onSubmit={submit}>
          {mode === "register" && (
            <label>
              Full name
              <input name="full_name" required minLength="2" onChange={update} />
            </label>
          )}
          <label>
            Email address
            <input name="email" type="email" required value={form.email || ""} onChange={update} />
          </label>
          <label>
            Password
            <input name="password" type="password" required minLength="8" value={form.password || ""} onChange={update} />
          </label>
          {mode === "register" && (
            <label>
              Confirm password
              <input name="confirm_password" type="password" required minLength="8" value={form.confirm_password || ""} onChange={update} />
            </label>
          )}
          <button className="primary-button" disabled={busy}>
            {busy ? "Please wait..." : mode === "login" ? "Sign in" : "Create account"}
          </button>
        </form>
        {googleClientId ? (
          <>
            <div className="auth-divider"><span>or continue with</span></div>
            <div className={`google-button-wrap ${busy ? "is-busy" : ""}`}>
              <div ref={googleButtonRef} />
              {googleButtonError && <p className="error" role="alert">{googleButtonError}</p>}
            </div>
          </>
        ) : (
          <p className="google-unavailable" role={googleConfigError ? "alert" : undefined}>
            {googleConfigError || "Google sign-in is not configured yet. Add GOOGLE_CLIENT_ID to backend/.env to enable it."}
          </p>
        )}
        {notice && <p className="notice">{notice}</p>}
        {error && <p className="error">{error}</p>}
      </section>
    </main>
  );
}

function formatCurrency(value, currency, market = "US") {
  return formatMoney(value, currency, market);
}

function formatNumber(value, suffix = "", market = "US") {
  const formatted = suffix === "%"
    ? formatPercent(value, false, market)
    : formatNumeric(value, market);
  return suffix && suffix !== "%" && formatted !== "—" ? `${formatted}${suffix}` : formatted;
}

const dashboardTabs = [
  { id: "research", label: "Research", mark: "R" },
  { id: "watchlists", label: "Watchlists", mark: "W" },
  { id: "history", label: "Research history", mark: "H" },
  { id: "preferences", label: "Preferences", mark: "P" },
];

function Workspace({ user, onLogout }) {
  const [activeTab, setActiveTab] = useState("research");
  const [reportTask, setReportTask] = useState(null); // { ticker, id } of the workflow run whose report to show
  const [researchTab, setResearchTab] = useState(() => {
    const requestedTab = new URLSearchParams(window.location.search).get("tab");
    return researchTabs.some((tab) => tab.id === requestedTab) ? requestedTab : "overview";
  });
  const [query, setQuery] = useState("");
  const [ticker, setTicker] = useState("");
  const [period, setPeriod] = useState("1y");
  const [market, setMarket] = useState("US");
  const [watchlistName, setWatchlistName] = useState("My Watchlist");
  const [watchlistFilter, setWatchlistFilter] = useState("");
  const [matches, setMatches] = useState([]);
  const [savedStocks, setSavedStocks] = useState([]);
  const [researchHistory, setResearchHistory] = useState([]);
  const [analysis, setAnalysis] = useState(null);
  const [riskReport, setRiskReport] = useState(null);
  const currentRisk = riskReport && analysis && riskReport.ticker === analysis.ticker ? riskReport : null;
  const [analysisType, setAnalysisType] = useState("fundamental");
  const [quote, setQuote] = useState(null);
  const [quoteError, setQuoteError] = useState("");
  const [quoteLoading, setQuoteLoading] = useState(false);
  const [showDataQuality, setShowDataQuality] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);
  const [loadingWorkspace, setLoadingWorkspace] = useState(true);

  async function refreshHistory() {
    setResearchHistory(await request("/api/research/history"));
  }

  async function refreshSavedStocks() {
    setSavedStocks(await request("/api/stocks/saved"));
  }

  useEffect(() => {
    let active = true;
    Promise.all([
      request("/api/preferences"),
      request("/api/stocks/saved"),
      request("/api/research/history"),
    ])
      .then(([preferences, saved, history]) => {
        if (!active) return;
        setMarket(preferences.market);
        setPeriod(preferences.analysis_period);
        setSavedStocks(saved);
        setResearchHistory(history);
      })
      .catch((requestError) => {
        if (active) setError(requestError.message);
      })
      .finally(() => {
        if (active) setLoadingWorkspace(false);
      });
    return () => { active = false; };
  }, []);

  useEffect(() => {
    function restoreResearchTab() {
      const requestedTab = new URLSearchParams(window.location.search).get("tab");
      if (researchTabs.some((tab) => tab.id === requestedTab)) setResearchTab(requestedTab);
    }
    window.addEventListener("popstate", restoreResearchTab);
    return () => window.removeEventListener("popstate", restoreResearchTab);
  }, []);

  useEffect(() => {
    if (!analysis) {
      setQuote(null);
      setQuoteError("");
      return undefined;
    }
    let active = true;
    setQuoteLoading(true);
    setQuoteError("");
    request(`/api/stocks/${encodeURIComponent(analysis.ticker)}/quote?market=${analysis.market}`)
      .then((result) => {
        if (active) setQuote(result);
      })
      .catch((requestError) => {
        if (active) setQuoteError(requestError.message);
      })
      .finally(() => {
        if (active) setQuoteLoading(false);
      });
    return () => { active = false; };
  }, [analysis?.ticker, analysis?.market]);

  function setResearchTabInUrl(tabId) {
    setResearchTab(tabId);
    const url = new URL(window.location.href);
    url.searchParams.set("tab", tabId);
    window.history.pushState({ researchTab: tabId }, "", url);
  }

  async function logout() {
    await request("/api/auth/logout", { method: "POST" });
    onLogout();
  }

  async function savePreferences(event) {
    event.preventDefault();
    setError("");
    setNotice("");
    try {
      await request("/api/preferences", {
        method: "PUT",
        body: JSON.stringify({ market, analysis_period: period }),
      });
      setNotice("Your market and analysis period preferences were saved.");
    } catch (requestError) {
      setError(requestError.message);
    }
  }

  async function search(event) {
    event.preventDefault();
    setError("");
    setNotice("");
    setAnalysis(null);
    setBusy(true);
    try {
      const result = await request(
        `/api/stocks/search?q=${encodeURIComponent(query)}&market=${market}`,
      );
      setMatches(result.results);
      if (!result.results.length) setError("No matching stocks were found.");
    } catch (requestError) {
      setMatches([]);
      setError(requestError.message);
    } finally {
      setBusy(false);
    }
  }

  async function analyzeStock(
    selectedTicker,
    selectedMarket = market,
    selectedAnalysisType = analysisType,
    selectedPeriod = period,
    selectedInterval = "1d",
    navigateResultTab = true,
  ) {
    setActiveTab("research");
    setError("");
    setNotice("");
    if (!analysis || analysis.ticker !== selectedTicker || analysis.market !== selectedMarket) {
      setAnalysis(null);
      setQuote(null);
    }
    setBusy(true);
    try {
      const endpoint = selectedAnalysisType === "technical"
        ? "/api/research/technical"
        : "/api/research/fundamental";
      const result = await request(endpoint, {
        method: "POST",
        body: JSON.stringify({
          ticker: selectedTicker,
          market: selectedMarket,
          period: selectedPeriod,
          ...(selectedAnalysisType === "technical" ? { interval: selectedInterval } : {}),
        }),
      });
      setAnalysis(result);
      setAnalysisType(selectedAnalysisType);
      setTicker(result.ticker);
      setMarket(result.market);
      const resultTab = selectedAnalysisType === "technical" ? "technical" : "fundamentals";
      if (navigateResultTab && researchTab !== resultTab) setResearchTabInUrl(resultTab);
      if (selectedAnalysisType === "fundamental") {
        try {
          await refreshHistory();
        } catch (historyError) {
          setError(`Analysis completed, but research history could not be refreshed: ${historyError.message}`);
        }
      }
    } catch (requestError) {
      setError(requestError.message);
    } finally {
      setBusy(false);
    }
  }

  async function analyze(event) {
    event.preventDefault();
    await analyzeStock(ticker);
  }

  async function selectResearchTab(tabId) {
    setResearchTabInUrl(tabId);
    if (busy || !ticker) return;
    if (tabId === "technical" && analysisType !== "technical") {
      await analyzeStock(ticker, market, "technical", period, "1d", false);
    } else if (tabId === "fundamentals" && analysisType !== "fundamental") {
      await analyzeStock(ticker, market, "fundamental", period, "1d", false);
    }
  }

  // Load a supervisor run's stored results into the existing tabs (fundamental output is saved on the task).
  async function loadWorkflowResult(task) {
    const node = (name) => task.agents.find((item) => item.name === name)?.status;
    const usable = (name) => ["success", "partial"].includes(node(name));
    setTicker(task.ticker);
    setMarket(task.market);
    setPeriod(task.period);
    setQuery(task.ticker);
    if (usable("fundamental")) {
      const report = await request(`/api/research/history/${task.task_id}`);
      if (report.result) {
        setAnalysis(report.result);
        setAnalysisType("fundamental");
        return true;
      }
    }
    if (usable("technical")) {
      await analyzeStock(task.ticker, task.market, "technical", task.period, "1d", false);
      return true;
    }
    return false;
  }

  async function handleWorkflowFinished(task) {
    setReportTask({ ticker: task.ticker, id: task.task_id });
    try {
      await loadWorkflowResult(task);
      await refreshHistory();
    } catch (loadError) {
      setError(`Research finished, but its results could not be loaded: ${loadError.message}`);
    }
  }

  async function viewWorkflowResult(agent, task) {
    const tab = AGENT_TABS[agent];
    setReportTask({ ticker: task.ticker, id: task.task_id });
    if (analysis && analysis.ticker === task.ticker) {
      await selectResearchTab(tab);
      return;
    }
    try {
      await loadWorkflowResult(task);
      setResearchTabInUrl(tab);
    } catch (loadError) {
      setError(loadError.message);
    }
  }

  async function refreshQuote() {
    if (!analysis) return;
    setQuoteLoading(true);
    setQuoteError("");
    try {
      setQuote(await request(
        `/api/stocks/${encodeURIComponent(analysis.ticker)}/quote?market=${analysis.market}`,
      ));
    } catch (requestError) {
      setQuoteError(requestError.message);
    } finally {
      setQuoteLoading(false);
    }
  }

  function exportMarkdown() {
    if (!analysis) return;
    const lines = [
      `# ${quote?.company_name || analysis.company_name} (${analysis.ticker})`,
      "",
      `- Market: ${analysis.market}`,
      `- Data retrieved: ${new Date(quote?.source?.retrieved_at || analysis.source.retrieved_at).toLocaleString()}`,
      `- Source: ${quote?.source?.provider || analysis.source.provider}`,
      "",
      "## Available analysis",
      `- ${analysisType === "technical" ? "Trend" : "Company"}: ${analysisType === "technical" ? analysis.trend : analysis.company_name}`,
      `- ${analysisType === "technical" ? analysis.summary : (analysis.findings || []).join("; ") || "No findings available."}`,
      "",
      ...riskMarkdown(currentRisk),
      "",
      "Technical indicators describe historical market conditions and are not guaranteed predictions. Not financial advice.",
    ];
    const file = new Blob([lines.join("\n")], { type: "text/markdown;charset=utf-8" });
    const url = URL.createObjectURL(file);
    const link = document.createElement("a");
    link.href = url;
    link.download = `${analysis.ticker}-research.md`;
    link.click();
    URL.revokeObjectURL(url);
  }

  async function saveStock() {
    if (!analysis) return;
    setError("");
    setNotice("");
    try {
      await request("/api/stocks/saved", {
        method: "POST",
        body: JSON.stringify({
          ticker: analysis.ticker,
          market: analysis.market,
          watchlist_name: watchlistName.trim() || "My Watchlist",
        }),
      });
      await refreshSavedStocks();
      setNotice(`${analysis.ticker} was saved to ${watchlistName.trim() || "My Watchlist"}.`);
    } catch (requestError) {
      setError(requestError.message);
    }
  }

  async function removeSavedStock(savedStockId) {
    setError("");
    try {
      await request(`/api/stocks/saved/${savedStockId}`, { method: "DELETE" });
      await refreshSavedStocks();
    } catch (requestError) {
      setError(requestError.message);
    }
  }

  async function openSavedStock(stock) {
    setQuery(stock.ticker);
    setMarket(stock.market);
    setTicker(stock.ticker);
    await analyzeStock(stock.ticker, stock.market);
  }

  async function openResearchReport(taskId) {
    setError("");
    setBusy(true);
    try {
      const report = await request(`/api/research/history/${taskId}`);
      if (!report.result) {
        setError(report.error_message || "This research task has no completed report.");
        return;
      }
      setAnalysis(report.result);
      setAnalysisType("fundamental");
      setResearchTabInUrl("fundamentals");
      setActiveTab("research");
      setTicker(report.ticker);
      setMarket(report.market);
      setPeriod(report.requested_period);
      setQuery(report.ticker);
    } catch (requestError) {
      setError(requestError.message);
    } finally {
      setBusy(false);
    }
  }

  const watchlistNames = [...new Set(savedStocks.map((stock) => stock.watchlist_name))];
  const visibleSavedStocks = watchlistFilter
    ? savedStocks.filter((stock) => stock.watchlist_name === watchlistFilter)
    : savedStocks;

  function handleTabKeyDown(event, currentIndex) {
    let nextIndex;
    if (event.key === "ArrowRight") nextIndex = (currentIndex + 1) % dashboardTabs.length;
    else if (event.key === "ArrowLeft") nextIndex = (currentIndex - 1 + dashboardTabs.length) % dashboardTabs.length;
    else if (event.key === "Home") nextIndex = 0;
    else if (event.key === "End") nextIndex = dashboardTabs.length - 1;
    else return;

    event.preventDefault();
    const tabs = event.currentTarget.parentElement.querySelectorAll('[role="tab"]');
    tabs[nextIndex]?.focus();
    setActiveTab(dashboardTabs[nextIndex].id);
  }

  function handleResearchTabKeyDown(event, currentIndex) {
    let nextIndex;
    if (event.key === "ArrowRight") nextIndex = (currentIndex + 1) % researchTabs.length;
    else if (event.key === "ArrowLeft") nextIndex = (currentIndex - 1 + researchTabs.length) % researchTabs.length;
    else if (event.key === "Home") nextIndex = 0;
    else if (event.key === "End") nextIndex = researchTabs.length - 1;
    else return;

    event.preventDefault();
    const tabs = event.currentTarget.parentElement.querySelectorAll('[role="tab"]');
    tabs[nextIndex]?.focus();
    selectResearchTab(researchTabs[nextIndex].id);
  }

  return (
    <main className="workspace">
      <aside className="dashboard-sidebar">
        <div className="sidebar-brand">
          <div className="brand-mark small">SR</div>
          <div><strong>Stock Research</strong><span>ANALYST WORKSPACE</span></div>
        </div>
        <p className="sidebar-section-label">WORKSPACE</p>
        <nav className="dashboard-tabs" role="tablist" aria-label="Dashboard sections">
          {dashboardTabs.map((tab, index) => {
            const count = tab.id === "watchlists"
              ? savedStocks.length
              : tab.id === "history"
                ? researchHistory.length
                : null;
            return (
              <button
                key={tab.id}
                id={`dashboard-tab-${tab.id}`}
                className={`dashboard-tab ${activeTab === tab.id ? "active" : ""}`}
                type="button"
                role="tab"
                aria-selected={activeTab === tab.id}
                aria-controls={`dashboard-panel-${tab.id}`}
                tabIndex={activeTab === tab.id ? 0 : -1}
                onClick={() => setActiveTab(tab.id)}
                onKeyDown={(event) => handleTabKeyDown(event, index)}
              >
                <span className="dashboard-tab-icon" aria-hidden="true">{tab.mark}</span>
                <span className="dashboard-tab-label">{tab.label}</span>
                {count !== null && <span className="tab-count">{count}</span>}
              </button>
            );
          })}
        </nav>
        <div className="sidebar-footer">
          <span className="sidebar-footer-label">MARKET DATA</span>
          <strong>Yahoo Finance</strong>
          <span>Company and historical financial information</span>
        </div>
      </aside>
      <div className="dashboard-main">
      <header className="topbar">
        <div className="breadcrumb">
          <span>Workspace</span>
          <span aria-hidden="true">/</span>
          <strong>{dashboardTabs.find((tab) => tab.id === activeTab)?.label}</strong>
        </div>
        <div className="topbar-actions">
          <div className="workspace-user">
            <strong>{user.full_name}</strong>
            <span>{user.email}</span>
          </div>
          <button className="ghost-button" onClick={logout}>Sign out</button>
        </div>
      </header>
      <div className="dashboard-content">
      <section className="welcome-card">
        <p className="eyebrow">INVESTMENT RESEARCH WORKSPACE</p>
        <h1>Research dashboard</h1>
        <p className="muted">Review company fundamentals, saved stocks, and recent analysis.</p>
        <div className="welcome-meta">
          <span className="session-badge"><span /> Secure session</span>
          <span className="muted">{market} market · {period} analysis period</span>
        </div>
      </section>

      <section className="dashboard-overview" aria-label="Workspace overview">
        <div className="overview-card">
          <span>Saved stocks</span>
          <strong>{savedStocks.length}</strong>
          <small>{watchlistNames.length} watchlists</small>
        </div>
        <div className="overview-card">
          <span>Research reports</span>
          <strong>{researchHistory.length}</strong>
          <small>{researchHistory.filter((task) => task.status === "completed").length} completed</small>
        </div>
        <div className="overview-card">
          <span>Selected market</span>
          <strong>{market}</strong>
          <small>{period} analysis period</small>
        </div>
      </section>

      {error && <p className="error dashboard-feedback" role="alert">{error}</p>}
      {notice && <p className="notice dashboard-feedback" role="status">{notice}</p>}

      <section
        className="research-panel preferences-panel"
        id="dashboard-panel-preferences"
        role="tabpanel"
        aria-labelledby="dashboard-tab-preferences"
        tabIndex={0}
        hidden={activeTab !== "preferences"}
      >
        <div className="section-heading">
          <div>
            <p className="eyebrow">WORKSPACE SETTINGS</p>
            <h2>Research preferences</h2>
          </div>
        </div>
        <form className="preferences-form" onSubmit={savePreferences}>
          <label>
            Market
            <select value={market} onChange={(event) => setMarket(event.target.value)}>
              <option value="US">United States</option>
              <option value="NSE">India - NSE</option>
              <option value="BSE">India - BSE</option>
            </select>
          </label>
          <label>
            Analysis period
            <select value={period} onChange={(event) => setPeriod(event.target.value)}>
              <option value="1mo">1 month</option>
              <option value="3mo">3 months</option>
              <option value="6mo">6 months</option>
              <option value="1y">1 year</option>
              <option value="2y">2 years</option>
              <option value="5y">5 years</option>
              <option value="10y">10 years</option>
              <option value="max">Maximum available</option>
            </select>
          </label>
          <button className="primary-button" disabled={busy}>Save preferences</button>
        </form>
      </section>

      <div className="dashboard-list-panels">
        <section
          className="research-panel"
          id="dashboard-panel-watchlists"
          role="tabpanel"
          aria-labelledby="dashboard-tab-watchlists"
          tabIndex={0}
          hidden={activeTab !== "watchlists"}
        >
          <div className="section-heading">
            <div>
              <p className="eyebrow">SAVED STOCKS</p>
              <h2>Watchlists</h2>
            </div>
            {watchlistNames.length > 0 && (
              <select
                className="list-filter"
                aria-label="Filter watchlist"
                value={watchlistFilter}
                onChange={(event) => setWatchlistFilter(event.target.value)}
              >
                <option value="">All watchlists</option>
                {watchlistNames.map((name) => <option key={name} value={name}>{name}</option>)}
              </select>
            )}
          </div>
          {visibleSavedStocks.length ? (
            <div className="saved-stock-list">
              {visibleSavedStocks.map((stock) => (
                <div className="saved-stock-row" key={stock.saved_stock_id}>
                  <button disabled={busy} onClick={() => openSavedStock(stock)}>
                    <strong>{stock.ticker}</strong><small>{stock.watchlist_name} · {stock.market}</small>
                  </button>
                  <button
                    className="remove-button"
                    aria-label={`Remove ${stock.ticker}`}
                    onClick={() => removeSavedStock(stock.saved_stock_id)}
                  >Remove</button>
                </div>
              ))}
            </div>
          ) : <p className="muted">No saved stocks yet. Save a stock after analyzing it.</p>}
        </section>

        <section
          className="research-panel"
          id="dashboard-panel-history"
          role="tabpanel"
          aria-labelledby="dashboard-tab-history"
          tabIndex={0}
          hidden={activeTab !== "history"}
        >
          <div className="section-heading">
            <div>
              <p className="eyebrow">RECENT ACTIVITY</p>
              <h2>Research history</h2>
            </div>
          </div>
          {researchHistory.length ? (
            <div className="saved-stock-list">
              {researchHistory.map((task) => (
                <button
                  className="history-row"
                  key={task.task_id}
                  disabled={busy || task.status !== "completed"}
                  onClick={() => openResearchReport(task.task_id)}
                >
                  <span><strong>{task.ticker}</strong><small>{task.market} · {task.requested_period}</small></span>
                  <span className={`task-status ${task.status}`}>{task.status}</span>
                </button>
              ))}
            </div>
          ) : <p className="muted">Completed analyses will appear here.</p>}
        </section>
      </div>

      <div
        className="dashboard-tab-panel"
        id="dashboard-panel-research"
        role="tabpanel"
        aria-labelledby="dashboard-tab-research"
        tabIndex={0}
        hidden={activeTab !== "research"}
      >
      <section className="research-panel">
        <div className="section-heading">
          <div>
            <p className="eyebrow">RESEARCH ANALYSIS</p>
            <h2>Research a public company</h2>
          </div>
          <span className="provider-badge">Powered by yfinance</span>
        </div>
        <form className="search-market-form" onSubmit={search}>
          <label>
            Company name or ticker
            <input
              value={query}
              onChange={(event) => {
                setQuery(event.target.value);
                setTicker("");
                setMatches([]);
              }}
              placeholder="Search a company or ticker (e.g. Apple or AAPL)"
              required
              minLength="2"
            />
          </label>
          <button className="primary-button" disabled={busy}>
            {busy ? "Searching..." : "Search stocks"}
          </button>
        </form>

        {matches.length > 0 && (
          <div className="stock-results" aria-label="Stock search results">
            {matches.map((stock) => (
              <button
                className={`stock-result ${ticker === stock.ticker ? "active" : ""}`}
                key={`${stock.ticker}-${stock.exchange || ""}`}
                onClick={() => {
                  setTicker(stock.ticker);
                  setQuery(`${stock.name} (${stock.ticker})`);
                  setMatches([]);
                  setError("");
                }}
              >
                <span><strong>{stock.name}</strong><small>{stock.exchange || "Exchange unavailable"}</small></span>
                <b>{stock.ticker}</b>
              </button>
            ))}
          </div>
        )}

        {ticker && (
          <form className="analysis-form" onSubmit={analyze}>
            <p className="selected-stock">{ticker} · {market} · {period}</p>
            <div className="analysis-agent-select" role="group" aria-label="Choose analysis agent">
              <button
                type="button"
                className={analysisType === "fundamental" ? "selected" : ""}
                aria-pressed={analysisType === "fundamental"}
                onClick={() => {
                  setAnalysisType("fundamental");
                  setAnalysis(null);
                }}
              >Fundamental</button>
              <button
                type="button"
                className={analysisType === "technical" ? "selected" : ""}
                aria-pressed={analysisType === "technical"}
                onClick={() => {
                  setAnalysisType("technical");
                  setAnalysis(null);
                }}
              >Technical</button>
            </div>
            <button type="submit" className="primary-button" disabled={busy}>
              {busy ? "Analyzing..." : `Run ${analysisType} analysis`}
            </button>
          </form>
        )}
        {loadingWorkspace && <p className="muted">Loading your saved workspace...</p>}
      </section>

      <ResearchWorkflowPanel
        ticker={ticker}
        market={market}
        period={period}
        onViewResult={viewWorkflowResult}
        onFinished={handleWorkflowFinished}
      />

      {analysis && (
        <section className="analysis-results">
          {researchTab !== "risk" && researchTab !== "report" && <RiskPrintSummary risk={currentRisk} />}
          <StockHeader
            analysis={analysis}
            quote={quote}
            quoteLoading={quoteLoading}
            quoteError={quoteError}
            watchlistNames={watchlistNames}
            watchlistName={watchlistName}
            onWatchlistNameChange={setWatchlistName}
            onSave={saveStock}
            onRefresh={refreshQuote}
            onExport={exportMarkdown}
            onPrint={() => window.print()}
            onCompare={() => selectResearchTab("fundamentals")}
            onToggleQuality={() => setShowDataQuality((open) => !open)}
            showDataQuality={showDataQuality}
            busy={busy}
          />
          <DataQualityDrawer quote={quote} open={showDataQuality} onClose={() => setShowDataQuality(false)} />
          <nav className="research-tabs" role="tablist" aria-label="Stock research sections">
            {researchTabs.map((tab, index) => (
              <button
                type="button"
                key={tab.id}
                role="tab"
                id={`research-tab-${tab.id}`}
                aria-selected={researchTab === tab.id}
                aria-controls={`research-panel-${tab.id}`}
                tabIndex={researchTab === tab.id ? 0 : -1}
                onClick={() => selectResearchTab(tab.id)}
                onKeyDown={(event) => handleResearchTabKeyDown(event, index)}
              >
                {tab.label}
              </button>
            ))}
          </nav>

          {researchTab === "overview" && (
            <div id="research-panel-overview" role="tabpanel" aria-labelledby="research-tab-overview">
              <ResearchOverview
                analysis={analysis}
                analysisType={analysisType}
                quote={quote}
                onSelectTab={selectResearchTab}
              />
            </div>
          )}

          {researchTab === "fundamentals" && analysisType === "fundamental" ? (
            <>
          <div className="metric-grid">
            <Metric label="Market cap" value={formatCurrency(analysis.metrics.market_cap, analysis.currency, analysis.market)} />
            <Metric label="Latest price" value={formatPrice(analysis.metrics.current_price, analysis.currency, analysis.market)} />
            <Metric label="Trailing P/E" value={formatNumber(analysis.metrics.trailing_pe, "", analysis.market)} />
            <Metric label="Price to book" value={formatNumber(analysis.metrics.price_to_book, "", analysis.market)} />
            <Metric label="Return on equity" value={formatNumber(analysis.metrics.return_on_equity_percent, "%", analysis.market)} />
            <Metric label="Profit margin" value={formatNumber(analysis.metrics.profit_margin_percent, "%", analysis.market)} />
            <Metric label="Operating margin" value={formatNumber(analysis.metrics.operating_margin_percent, "%", analysis.market)} />
            <Metric label="Revenue growth" value={formatNumber(analysis.metrics.revenue_growth_percent, "%", analysis.market)} />
            <Metric label="Net income growth" value={formatNumber(analysis.metrics.net_income_growth_percent, "%", analysis.market)} />
            <Metric label="Debt to equity" value={formatNumber(analysis.metrics.debt_to_equity_percent, "%", analysis.market)} />
            <Metric label="Net debt" value={formatCurrency(analysis.metrics.net_debt, analysis.currency, analysis.market)} />
            <Metric label="Current ratio" value={formatNumber(analysis.metrics.current_ratio, "", analysis.market)} />
          </div>

          <div className="analysis-columns">
            <section className="result-card">
              <h3>Agent findings</h3>
              {analysis.findings.length
                ? <ul>{analysis.findings.map((item) => <li key={item}>{item}</li>)}</ul>
                : <p className="muted">No findings available.</p>}
            </section>
            <section className="result-card">
              <h3>Data gaps and limitations</h3>
              {[...analysis.data_gaps, ...analysis.market_data.warnings].length
                ? <ul>{[...analysis.data_gaps, ...analysis.market_data.warnings].map((item) => <li key={item}>{item}</li>)}</ul>
                : <p className="muted">No data-quality issues were reported.</p>}
            </section>
          </div>

          <section className="result-card peer-history">
            <h3>Peer comparison {analysis.industry ? `· ${analysis.industry}` : ""}</h3>
            <PeerComparisonTable analysis={analysis} />
          </section>

          <section className="result-card financial-history">
            <h3>Reported financial performance</h3>
            {analysis.historical_financials.length ? (
              <div className="table-scroll">
                <table>
                  <thead><tr><th>Period</th><th>Revenue</th><th>Net income</th><th>Total debt</th><th>Cash</th></tr></thead>
                  <tbody>
                    {analysis.historical_financials.map((row) => (
                      <tr key={row.period}>
                        <td>{row.period}</td>
                        <td>{formatCurrency(row.revenue, analysis.currency, analysis.market)}</td>
                        <td>{formatCurrency(row.net_income, analysis.currency, analysis.market)}</td>
                        <td>{formatCurrency(row.total_debt, analysis.currency, analysis.market)}</td>
                        <td>{formatCurrency(row.cash, analysis.currency, analysis.market)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : <p className="muted">Annual financial statements were not available.</p>}
          </section>

          <section className="result-card price-history">
            <div className="section-heading">
              <h3>Recent OHLCV prices</h3>
              <span>{analysis.market_data.period} · {analysis.currency || "currency unavailable"}</span>
            </div>
            <div className="table-scroll">
              <table>
                <thead><tr><th>Date</th><th>Open</th><th>High</th><th>Low</th><th>Close</th><th>Volume</th></tr></thead>
                <tbody>
                  {analysis.market_data.prices.slice(-5).reverse().map((row) => (
                    <tr key={row.date}>
                      <td>{row.date}</td>
                      <td>{formatPrice(row.open, analysis.currency, analysis.market)}</td>
                      <td>{formatPrice(row.high, analysis.currency, analysis.market)}</td>
                      <td>{formatPrice(row.low, analysis.currency, analysis.market)}</td>
                      <td>{formatPrice(row.close, analysis.currency, analysis.market)}</td>
                      <td>{formatNumeric(row.volume, analysis.market, 0)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>
            </>
          ) : null}
          {researchTab === "fundamentals" && analysisType !== "fundamental" && (
            <section className="result-card" role="tabpanel" aria-labelledby="research-tab-fundamentals">
              <h3>Fundamentals need a separate agent run</h3>
              <p>The current result is technical-only. Run the Fundamentals agent to display provider-returned financial metrics and peers.</p>
              <button className="primary-button" type="button" disabled={busy} onClick={() => analyzeStock(ticker, market, "fundamental", period)}>
                Run Fundamentals
              </button>
            </section>
          )}
          {researchTab === "technical" && analysisType === "technical" && (
            <section id="research-panel-technical" role="tabpanel" aria-labelledby="research-tab-technical">
              <TechnicalDashboard analysis={analysis} busy={busy} onRunAnalysis={analyzeStock} />
            </section>
          )}
          {researchTab === "technical" && analysisType !== "technical" && (
            <section className="result-card" role="tabpanel" aria-labelledby="research-tab-technical">
              <h3>Technical analysis needs a separate agent run</h3>
              <p>The current result is fundamental-only. Run the Technical agent to load historical indicators and chart data.</p>
              <button className="primary-button" type="button" disabled={busy} onClick={() => analyzeStock(ticker, market, "technical", "1y", "1d")}>
                Run Technical analysis
              </button>
            </section>
          )}
          {researchTab === "news" && (
            <NewsSentimentPanel ticker={analysis.ticker} market={analysis.market} />
          )}
          {researchTab === "risk" && (
            <RiskPanel ticker={analysis.ticker} market={analysis.market} onResult={setRiskReport} />
          )}
          {researchTab === "report" && (
            <ReportPanel
              key={analysis.ticker}
              ticker={analysis.ticker}
              taskId={reportTask?.ticker === analysis.ticker ? reportTask.id : null}
            />
          )}
          {researchTab === "sources" && (
            <section id="research-panel-sources" role="tabpanel" aria-labelledby="research-tab-sources" className="result-card">
              <h3>Sources</h3>
              <p>Last refreshed: {new Date(quote?.source?.retrieved_at || analysis.source.retrieved_at).toLocaleString()}</p>
              <div className="table-scroll">
                <table aria-label="Sources used in this research">
                  <thead><tr><th>Type</th><th>Name</th><th>URL</th><th>Retrieved at</th><th>Used by</th></tr></thead>
                  <tbody>
                    <tr>
                      <td>Market and analysis data</td>
                      <td>{analysis.source.provider}</td>
                      <td><a href={analysis.source.url} target="_blank" rel="noreferrer">Provider page</a></td>
                      <td>{new Date(analysis.source.retrieved_at).toLocaleString()}</td>
                      <td>{analysisType === "technical" ? "Technical indicators" : "Fundamental analysis"}</td>
                    </tr>
                    {quote?.source && (
                      <tr>
                        <td>Quote</td><td>{quote.source.provider}</td>
                        <td><a href={quote.source.url} target="_blank" rel="noreferrer">Provider page</a></td>
                        <td>{new Date(quote.source.retrieved_at).toLocaleString()}</td><td>Stock header and snapshot</td>
                      </tr>
                    )}
                  </tbody>
                </table>
              </div>
              <button className="ghost-button" type="button" disabled={quoteLoading} onClick={refreshQuote}>Refresh quote</button>
              <p className="muted">Provider content hashes and publication dates are not exposed by the current data provider contract.</p>
            </section>
          )}
          <p className="source-note">
            Source: <a href={analysis.source.url} target="_blank" rel="noreferrer">{analysis.source.provider}</a>.
            Historical data and calculated metrics are informational, not investment advice.
          </p>
        </section>
      )}
      </div>
      </div>
      </div>
    </main>
  );
}

function Metric({ label, value }) {
  const unavailable = value == null || value === "—";
  return (
    <div
      className="metric-card"
      title={unavailable ? `${label} unavailable; see Data gaps and limitations for the provider reason.` : undefined}
    >
      <span>{label}</span><strong>{value ?? "—"}</strong>
    </div>
  );
}

function App() {
  const [user, setUser] = useState(null);
  const [checkingSession, setCheckingSession] = useState(true);
  const [googleClientId, setGoogleClientId] = useState("");
  const [googleConfigError, setGoogleConfigError] = useState("");

  useEffect(() => {
    const expired = () => setUser(null); // any protected call answered 401: back to the sign-in screen
    window.addEventListener(AUTH_EXPIRED_EVENT, expired);
    return () => window.removeEventListener(AUTH_EXPIRED_EVENT, expired);
  }, []);

  useEffect(() => {
    request("/api/auth/me")
      .then(setUser)
      .catch(() => {})
      .finally(() => setCheckingSession(false));
    request("/api/auth/google/config")
      .then((config) => setGoogleClientId(config.enabled ? config.client_id : ""))
      .catch((requestError) => setGoogleConfigError(requestError.message));
  }, []);

  if (checkingSession) return <div className="loading">Loading workspace...</div>;
  return user
    ? <Workspace user={user} onLogout={() => setUser(null)} />
    : <AuthForm onLogin={setUser} googleClientId={googleClientId} googleConfigError={googleConfigError} />;
}

createRoot(document.getElementById("root")).render(
  <StrictMode><App /></StrictMode>,
);
