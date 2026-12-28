// @vitest-environment jsdom
import "@testing-library/jest-dom/vitest";
import { render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { request } from "./api.js";
import { ReportDocument, ReportPanel, chartPlots, countCharts, normalizeReport } from "./report-panel.jsx";

vi.mock("./api.js", () => ({ request: vi.fn(), apiUrl: (path) => path, notifyAuthExpired: vi.fn() }));

const partial = {
  ticker: "TCS.NS",
  status: "partial",
  executive_summary: [{ text: "Revenue ₹1,234 crore [1].", tag: "FACT", source_ids: [1] }],
  key_metrics: [{ label: "P/E", value: null, tag: "FACT" }, { label: "Risk level", tag: "CALCULATED" }],
  sections: [
    { key: "executive_summary", title: "Executive summary", blocks: [{ text: "Revenue ₹1,234 crore.", tag: "FACT", source_ids: [1, 9] }] },
    { key: "news", title: "News and sentiment", available: false, notice: "News analysis unavailable: feed down" },
    { key: "technical", title: "Technical analysis", table: [{ label: "RSI 14", value: null, tag: "CALCULATED" }], charts: ["price", "momentum"] },
    { key: "conflicts", title: "Conflicting findings", blocks: [] },
    { key: "sources", title: "Sources and timestamps" },
    { key: "disclaimer", title: "Disclaimer", notice: "Not financial advice." },
    null,
    { title: "no key" },
  ],
  conflicts: [{ title: "Technical vs news", agents: null, severity: "high" }],
  sources: [{ id: 1, type: null, title: null, url: null }],
  unavailable: { news: "News analysis unavailable: feed down" },
  metadata: { partial_reasons: ["News analysis unavailable: feed down", "LLM timed out"] },
  charts: {},
};

describe("ReportDocument", () => {
  it("renders a partial report with null fields without throwing", () => {
    render(<ReportDocument report={partial} />);
    expect(screen.getByText("Partial report.")).toBeInTheDocument();
    expect(screen.getByText("Unavailable: News analysis unavailable: feed down")).toBeInTheDocument();
    expect(screen.getByText("LLM timed out")).toBeInTheDocument();
    expect(screen.getAllByText("N/A").length).toBeGreaterThan(0);
    expect(screen.getByText("[9?]")).toHaveAttribute("title", "Source 9 is not in the source list");
    expect(screen.getByText("Untitled source")).toBeInTheDocument();
    expect(screen.getByText("Price chart unavailable: no price series in this report")).toBeInTheDocument();
    expect(screen.getByText("Severity: high")).toBeInTheDocument();
  });

  it("renders empty and null reports", () => {
    const { unmount } = render(<ReportDocument report={{}} />);
    expect(screen.getByText("This report has no sections.")).toBeInTheDocument();
    unmount();
    render(<ReportDocument report={null} />);
    expect(screen.getByText("This report has no sections.")).toBeInTheDocument();
  });

  it("normalizes missing fields to safe defaults", () => {
    const report = normalizeReport(undefined);
    expect(report.sections).toEqual([]);
    expect(report.status).toBe("partial");
    expect(normalizeReport({ sections: [{ key: "x", blocks: [{ text: "a", tag: "WHAT" }] }] }).sections[0].blocks[0].tag).toBe("CALCULATED");
    expect(chartPlots(["price"], { price: [{ date: "2026-01-01", close: 1 }, { date: "2026-01-02", close: 2 }] }).plots).toHaveLength(1);
    expect(countCharts(partial)).toBe(0);
  });
});

describe("ReportPanel", () => {
  it("shows the not-generated state with a Generate button", async () => {
    request.mockRejectedValueOnce(new Error("Report not generated yet"));
    request.mockResolvedValue([]);
    render(<ReportPanel ticker="AAPL" taskId={7} />);
    await waitFor(() => expect(screen.getByText("Report not generated yet")).toBeInTheDocument());
    expect(screen.getByRole("button", { name: "Generate report" })).toBeEnabled();
  });

  it("shows an error state with Retry", async () => {
    request.mockReset();
    request.mockImplementation((path) => (path.includes("/report") && !path.includes("reports")
      ? Promise.reject(new Error("Server exploded")) : Promise.resolve([])));
    render(<ReportPanel ticker="AAPL" taskId={8} />);
    await waitFor(() => expect(screen.getByText("Server exploded")).toBeInTheDocument());
    expect(screen.getByRole("button", { name: "Retry" })).toBeInTheDocument();
  });
});
