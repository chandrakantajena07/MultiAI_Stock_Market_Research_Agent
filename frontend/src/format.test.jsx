// @vitest-environment jsdom
import "@testing-library/jest-dom/vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { request } from "./api.js";

vi.mock("./api.js", () => ({
  request: vi.fn().mockResolvedValue({
    benchmark_name: "S&P 500",
    benchmark_ticker: "^GSPC",
    points: [],
    returns: [],
    data_gaps: [],
    sources: [],
  }),
}));
vi.mock("plotly.js-dist-min", () => ({
  default: {
    react: vi.fn().mockResolvedValue(undefined),
    purge: vi.fn(),
  },
}));

import { formatMoney, formatNumber, formatPercent, formatPrice } from "./format.js";
import {
  DataQualityDrawer,
  NewsSentimentPanel,
  PeerComparisonTable,
  StockHeader,
  TechnicalDashboard,
} from "./research-dashboard.jsx";

describe("market-aware formatters", () => {
  it("uses Indian grouping and crore units without compacting prices", () => {
    expect(formatNumber(1_234_567, "NSE", 0)).toBe("12,34,567");
    expect(formatMoney(487_800_000_000, "INR", "NSE")).toBe("₹48,780 Cr");
    expect(formatPrice(2.52, "INR", "NSE")).toBe("₹2.52");
  });

  it("uses US units for large money values and handles missing values", () => {
    expect(formatMoney(2_520, "USD", "US")).toBe("$2.52K");
    expect(formatPrice(null, "USD", "US")).toBe("—");
    expect(formatNumber(Number.NaN, "US")).toBe("—");
    expect(formatPercent(1.25, true, "US")).toBe("+1.25%");
  });
});

describe("stock research header and data quality", () => {
  const analysis = {
    ticker: "TCS.NS",
    market: "NSE",
    company_name: "Tata Consultancy Services",
    currency: "INR",
    source: {
      provider: "Yahoo Finance via yfinance",
      url: "https://finance.yahoo.com/quote/TCS.NS/",
      retrieved_at: "2025-01-01T10:00:00Z",
    },
  };

  it("shows honest unavailable quote values and lets the user refresh", () => {
    const onRefresh = vi.fn();
    render(
      <StockHeader
        analysis={analysis}
        quote={null}
        quoteLoading={false}
        quoteError=""
        watchlistNames={[]}
        watchlistName="My Watchlist"
        onWatchlistNameChange={vi.fn()}
        onSave={vi.fn()}
        onRefresh={onRefresh}
        onExport={vi.fn()}
        onPrint={vi.fn()}
        onCompare={vi.fn()}
        onToggleQuality={vi.fn()}
        showDataQuality={false}
        busy={false}
      />,
    );

    expect(screen.getByRole("heading", { name: "Tata Consultancy Services" })).toBeInTheDocument();
    expect(screen.getByText("Data quality: Unavailable")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Refresh" }));
    expect(onRefresh).toHaveBeenCalledOnce();
  });

  describe("news sentiment panel", () => {
    it("renders event labels, uncertainty, conflicting coverage, sentiment, and sources", async () => {
      request.mockResolvedValueOnce({
        ticker: "EXMP",
        market: "US",
        articles: [{
          title: "Example beats earnings estimates with strong growth",
          summary: "Revenue improved.",
          url: "https://news.example.com/story",
          publisher: "Example News",
          published_at: "2026-12-01T10:00:00Z",
          sentiment_score: 1,
          sentiment: "positive",
          event_types: ["earnings"],
          investor_relevance: "Earnings can show changes in revenue and profitability.",
          uncertainty_indicators: ["expected"],
        }],
        article_count: 1,
        sentiment: "positive",
        sentiment_score: 1,
        positive_count: 1,
        neutral_count: 0,
        negative_count: 0,
        methodology: "Rule-based word-list scoring.",
        conflicting_reports: [{
          first_title: "Example beats earnings estimates",
          first_url: "https://news.example.com/positive",
          first_published_at: "2026-12-01T10:00:00Z",
          second_title: "Example misses earnings estimates",
          second_url: "https://news.example.com/negative",
          second_published_at: "2026-12-01T11:00:00Z",
          event_types: ["earnings"],
          shared_terms: ["earnings", "estimates"],
          note: "Potential coverage conflict; verify original sources.",
        }],
        data_gaps: [],
        source: {
          provider: "Yahoo Finance via yfinance",
          url: "https://finance.yahoo.com/quote/EXMP/news/",
          retrieved_at: "2026-12-01T10:00:00Z",
        },
      });

      const { container } = render(<NewsSentimentPanel ticker="EXMP" market="US" />);

      expect(await screen.findByRole("link", { name: "Example beats earnings estimates with strong growth" })).toHaveAttribute(
        "href",
        "https://news.example.com/story",
      );
      expect(screen.getByText("100 / 100")).toBeInTheDocument();
      expect(screen.getByText("Example News")).toBeInTheDocument();
      expect(screen.getByText("earnings", { exact: true })).toBeInTheDocument();
      expect(screen.getByText(/Why it may matter:/)).toBeInTheDocument();
      expect(container.querySelector(".news-uncertainty")).toHaveTextContent(/Uncertainty language:\s*expected/);
      expect(screen.getByRole("heading", { name: "Potentially conflicting coverage" })).toBeInTheDocument();
      expect(screen.getByRole("link", { name: "Example misses earnings estimates" })).toHaveAttribute(
        "href",
        "https://news.example.com/negative",
      );
      expect(screen.getAllByText(/Published/)).toHaveLength(2);
      await waitFor(() => expect(screen.queryByRole("status")).not.toBeInTheDocument());
    });
  });

  describe("peer comparison table", () => {
    it("pins the selected company, sorts peer metrics, and reports returned-peer medians", () => {
      render(
        <PeerComparisonTable
          analysis={{
            ticker: "TCS.NS",
            company_name: "TCS",
            currency: "INR",
            market: "NSE",
            metrics: { market_cap: 500, trailing_pe: 20, price_to_book: 4 },
            peer_comparisons: [
              { ticker: "HCLTECH.NS", company_name: "HCL", market_cap: 300, trailing_pe: 18, price_to_book: 3 },
              { ticker: "WIPRO.NS", company_name: "Wipro", market_cap: 200, trailing_pe: 12, price_to_book: 2 },
            ],
          }}
        />,
      );

      const table = screen.getByRole("table");
      const selectedRow = screen.getByRole("row", { name: "Selected company, pinned" });
      expect(selectedRow).toHaveClass("subject-company");
      expect(table.querySelectorAll("tbody tr")[1]).toHaveTextContent("HCL");

      fireEvent.click(screen.getByRole("button", { name: "Sort by P/E" }));
      expect(table.querySelectorAll("tbody tr")[0]).toHaveClass("subject-company");
      expect(table.querySelectorAll("tbody tr")[1]).toHaveTextContent("Wipro");
      expect(screen.getByText("Returned-peer median")).toBeInTheDocument();
      expect(screen.getByText("15", { exact: true })).toBeInTheDocument();
    });

    it("states when peer data is unavailable instead of rendering an empty table", () => {
      const { container } = render(
        <PeerComparisonTable
          analysis={{ peer_comparisons: [], metrics: {}, market: "US", currency: "USD" }}
        />,
      );

      expect(screen.getByText(/Peer data unavailable/)).toBeInTheDocument();
      expect(container.querySelector("table")).toBeNull();
    });
  });

  it("lists reported data-quality issues and cleaning actions", () => {
    render(
      <DataQualityDrawer
        open
        onClose={vi.fn()}
        quote={{
          data_quality: {
            status: "warnings",
            issues: ["Volume was missing."],
            cleaning_actions: ["Removed duplicate daily record."],
            field_reasons: { volume: "Provider did not return volume." },
          },
        }}
      />,
    );

    expect(screen.getByText("Volume was missing.")).toBeInTheDocument();
    expect(screen.getByText("Removed duplicate daily record.")).toBeInTheDocument();
    expect(screen.getByText(/Provider did not return volume/)).toBeInTheDocument();
  });

  it("renders technical indicator cards and weighted rule evidence", async () => {
    render(
      <TechnicalDashboard
        busy={false}
        onRunAnalysis={vi.fn()}
        analysis={{
          ticker: "TCS.NS",
          market: "NSE",
          currency: "INR",
          period: "1y",
          interval: "1d",
          trend: "mixed",
          confidence_percent: 60,
          score: 1,
          summary: "Rules disagree.",
          indicators: {
            close: 123.45,
            sma_20: 120,
            sma_50: 118,
            sma_200: null,
            ema_12: 121,
            ema_26: 119,
            rsi_14: 52,
            macd: 2,
            macd_signal: 1,
            macd_histogram: 1,
            volatility_20d_percent: 18,
            volatility_1y_percent: null,
            bollinger_percent_b: 0.6,
            bollinger_bandwidth_percent: 12,
            atr_14: 2.5,
            volume: 1000,
            volume_sma_20: 900,
            volume_vs_average_percent: 11,
          },
          chart_data: [{
            date: "2025-01-01",
            close: 123.45,
            open: 122,
            high: 124,
            low: 121,
            volume: 1000,
            rsi_14: 52,
            macd: 2,
            macd_signal: 1,
            macd_histogram: 1,
          }],
          series: [],
          score_breakdown: [{
            rule_id: "price_above_sma50",
            name: "Price vs SMA 50",
            triggered: true,
            direction: "bullish",
            evidence: "123.45 is above 118.00.",
            weight: 1,
          }],
          conditions: [],
          data_gaps: [],
          warnings: [],
          source: {
            provider: "Yahoo Finance via yfinance",
            url: "https://finance.yahoo.com/quote/TCS.NS/",
            retrieved_at: "2025-01-01T10:00:00Z",
          },
        }}
      />,
    );

    expect(await screen.findByText("Benchmark-relative performance")).toBeInTheDocument();
    expect(screen.getByText("Rule score and evidence")).toBeInTheDocument();
    expect(screen.getAllByText("Price vs SMA 50").length).toBeGreaterThan(0);
    expect(screen.getAllByText("123.45 is above 118.00.").length).toBeGreaterThan(0);
    expect(screen.getAllByText("SMA 200").length).toBeGreaterThan(1);
  });
});
