# Multi-Agent Stock Research Analyst

The current implementation covers user authentication and preferences, PostgreSQL-backed watchlists and research history, Yahoo Finance stock search and historical market data, and rule-based Fundamental, Technical, and News & Sentiment agents. Yahoo Finance content is retrieved with the Python `yfinance` module.

## Run the application

### Start PostgreSQL

```powershell
docker compose up -d postgres
```

### Run the backend

```powershell
cd backend
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item .env.example .env
uvicorn app.main:app --reload
```

The default connection is `postgresql+psycopg://postgres:postgres@localhost:5433/stock_research`. Port `5433` avoids conflicting with a locally installed PostgreSQL server already using port `5432`. Change `DATABASE_URL` in `.env` to use another PostgreSQL server.

### Run the frontend

```powershell
cd C:\InfosysSpringboard\frontend
npm install
npm run dev
```

Open `http://localhost:5173`. Vite proxies `/api` requests to FastAPI at `http://127.0.0.1:8000`.

### Enable Google sign-in (optional)

1. Create a **Web application** OAuth client in Google Cloud Console and configure the OAuth consent screen.
2. Add the exact local frontend origin you use (for example `http://localhost:5173` or `http://127.0.0.1:5173`) to the client's authorized JavaScript origins.
3. Set `GOOGLE_CLIENT_ID` in `backend/.env` to the client ID, then restart FastAPI.

The client ID is public and is used by both Google Identity Services in the browser and the backend's ID-token audience verification. Google sign-in remains unavailable until it is configured. Only Google-verified email addresses are accepted.

## Available features

- User registration and login with JWT authentication and an HTTP-only cookie.
- Optional Google sign-in with backend-verified ID tokens.
- Per-user market and analysis-period preferences (United States, NSE, or BSE).
- Per-user saved stocks grouped into named watchlists.
- Per-user history of completed and failed fundamental analysis tasks and their reports.
- Stock search by company name or ticker, powered by Yahoo Finance through `yfinance`.
- Historical OHLCV retrieval with duplicate-date, missing-value, and inconsistent-price validation.
- Fundamental analysis of reported annual revenue, earnings, debt, cash, equity, valuation and profitability ratios, plus same-industry peer comparisons where data is available.
- Technical analysis with 20/50/200-session SMA, 12/26-session EMA, Wilder RSI (14), MACD (12, 26, 9), annualized 20-session historical volatility, directional signal summaries, and price/indicator charts.
- News analysis that tags earnings, acquisition, and regulatory items; shows publisher links and publication dates; flags uncertainty wording and potential opposing coverage; and explains possible investor relevance. Sentiment is labeled positive, negative, or neutral using a documented rule-based score.
- Stock quote snapshots with exchange-local time, 52-week range, volume comparisons, and field-level data-quality reasons.
- Interactive technical dashboard with selectable candle intervals, rule weights and score, Bollinger Bands, ATR, benchmark-relative returns, and URL-persisted research tabs.
- Source links, retrieval timestamps, data gaps, and calculation limitations in analysis results.

The backend creates the PostgreSQL tables on startup. The database uses a Docker named volume, so stopping the containers does not remove saved records.

## Dashboard template

The React dashboard layout is adapted from [TailAdmin's free React Tailwind dashboard](https://github.com/TailAdmin/free-react-tailwind-admin-dashboard), with its sidebar, workspace cards, and navigation tailored to this application. The original template is MIT-licensed; see [frontend/TAILADMIN_LICENSE.txt](./frontend/TAILADMIN_LICENSE.txt).

## API endpoints

- `POST /api/auth/register`, `POST /api/auth/login`, `POST /api/auth/google`, `GET /api/auth/google/config`, `GET /api/auth/me`, `POST /api/auth/logout`
- `GET /api/preferences`, `PUT /api/preferences` - read/update the user's market and period.
- `GET /api/stocks/search?q=Apple&market=US` - authenticated company/ticker search. Supported markets: `US`, `NSE`, `BSE`.
- `GET /api/stocks/{ticker}/market-data?period=1y&market=US&interval=1d` - authenticated OHLCV history. Supported intervals are provider-dependent and whitelisted.
- `GET /api/stocks/{ticker}/quote?market=NSE` - authenticated quote snapshot with explicit missing-field reasons and a data-quality report.
- `GET /api/stocks/{ticker}/benchmark?period=1y&market=NSE` - authenticated comparison against Nifty 50 for NSE/BSE or S&P 500 for US stocks, rebased to 100.
- `GET /api/stocks/saved`, `POST /api/stocks/saved`, `DELETE /api/stocks/saved/{saved_stock_id}` - manage watchlist entries.
- `POST /api/research/fundamental` - authenticated fundamental analysis; JSON body: `{"ticker":"AAPL","period":"1y","market":"US"}`.
- `POST /api/research/technical` - authenticated technical analysis; JSON body: `{"ticker":"AAPL","period":"1y","market":"US","interval":"1d"}`. Returns backward-compatible indicator series plus aligned OHLCV/indicator chart data, Bollinger Bands, ATR, score breakdown, rule weights, confidence, methodology, gaps, and sources. Periods and intervals are validated against provider-supported values.
- `POST /api/research/news` - authenticated news and sentiment analysis; JSON body: `{"ticker":"AAPL","market":"US","limit":10}`. Returns recent articles, event tags, rule-based sentiment, investor-relevance notes, uncertainty cues, potential conflicting-coverage candidates, publisher/time/source metadata, and methodology. The article limit is 1–30.
- `GET /api/research/history`, `GET /api/research/history/{task_id}` - list/open the user's stored research reports.
- `GET /docs` - interactive API documentation.

Yahoo Finance data availability varies by ticker and market. Missing values are reported rather than inferred. News event types, uncertainty cues, and possible conflicts are identified with keyword and headline-overlap rules; they are not fact-checks or proof that a claim is unverified. News sentiment is a word-list heuristic and does not fully understand context, sarcasm, or financial meaning; it is not a forecast or investment recommendation. OHLC and technical calculations use raw Yahoo Finance candles (`auto_adjust=False`); split/dividend adjustments are not applied, so corporate actions can affect historical indicators. Fundamental metrics describe reported historical/company data and are informational, not investment advice. Technical indicators describe historical market conditions, are informational only, and should not be treated as guaranteed predictions. The supervisor (`POST /api/research`) runs the agents as a LangGraph workflow: it collects daily prices once and shares them with the fundamental and technical agents, records plan notes when history is short or the benchmark is missing, and retries only timeouts and provider errors (never missing data). After the risk agent runs, it cross-checks volatility and the last price across agents, records bullish-vs-bearish conflicts with a rule-based resolution, and builds a consolidated report whose figures are copied from the agents' outputs; an optional research question is answered from those figures. Reports and resolutions are informational and contain no buy, sell, or hold recommendation.

## Tests

From `backend`, install the pinned test dependencies and run:

```powershell
pip install -r requirements-dev.txt
pytest
```

From `frontend`, run the production build and component/formatter tests:

```powershell
npm run build
npm test
```

See [docs/dashboard_changelog.md](./docs/dashboard_changelog.md) for dashboard changes, response-field additions, assumptions, and known gaps.
