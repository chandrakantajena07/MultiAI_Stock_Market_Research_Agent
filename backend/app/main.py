import hmac
import logging
import secrets
from collections.abc import AsyncIterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, Response, status
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from google.auth.exceptions import GoogleAuthError
from google.auth.transport.requests import Request as GoogleRequest
from google.oauth2 import id_token
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from .agents.risk import RiskOutput, risk_node
from .agents.risk.config import risk_settings
from .config import APP_VERSION, settings
from .db import Base, engine, get_db
from .fundamental_analysis import run_fundamental_analysis
from .market_data import (
    YFinanceError,
    fetch_benchmark_comparison,
    fetch_benchmark_prices,
    fetch_market_data,
    fetch_stock_quote,
    normalize_ticker,
    search_stocks,
)
from .agents.supervisor.state import TASK_RESULT_KIND
from .models import AgentResult, ResearchTask, SavedStock, User, UserPreference, utc_now
from .news_sentiment import run_news_sentiment_analysis
from .report_api import router as report_router
from .research_workflow_api import router as research_workflow_router
from .technical_analysis import run_technical_analysis
from .schemas import (
    BenchmarkComparisonResponse,
    FundamentalAnalysisRequest,
    FundamentalAnalysisResponse,
    GoogleAuthRequest,
    LoginRequest,
    MarketCode,
    MarketDataResponse,
    MarketInterval,
    NewsSentimentRequest,
    NewsSentimentResponse,
    QuoteResponse,
    RegistrationRequest,
    ResearchHistoryItem,
    ResearchReportResponse,
    SavedStockCreate,
    SavedStockResponse,
    StockSearchResponse,
    TokenResponse,
    TechnicalAnalysisRequest,
    TechnicalAnalysisResponse,
    TechnicalPeriod,
    UserResponse,
    UserPreferenceResponse,
    UserPreferenceUpdate,
)
from .security import create_access_token, get_user_id, hash_password, verify_password
from .usage import enforce_daily_limit

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    # Production creates tables once (python -m app.init_db or POST /api/admin/init-db), never on every cold start.
    if settings.create_tables_on_start:
        Base.metadata.create_all(bind=engine)
    yield


app = FastAPI(
    title="Multi-Agent Stock Research Analyst API",
    version=APP_VERSION,
    lifespan=lifespan,
    docs_url=None if settings.is_production else "/docs",
    redoc_url=None,
    openapi_url=None if settings.is_production else "/openapi.json",
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.allowed_origins,  # an explicit list, never "*" with credentials
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "Accept", "Last-Event-ID"],
    expose_headers=["Content-Disposition", "X-Report-Cache"],
    max_age=600,
)
app.include_router(research_workflow_router)
app.include_router(report_router)

SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "strict-origin-when-cross-origin",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
}


@app.middleware("http")
async def guard_requests(request: Request, call_next):  # type: ignore[no-untyped-def]
    length = request.headers.get("content-length")
    if length and length.isdigit() and int(length) > settings.max_request_bytes:
        return JSONResponse(status_code=413, content={"detail": "Request body is too large"})
    response = await call_next(request)
    for name, value in SECURITY_HEADERS.items():
        response.headers.setdefault(name, value)
    if settings.is_production:
        response.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
    return response


@app.exception_handler(Exception)
async def unhandled_error(request: Request, exc: Exception) -> JSONResponse:
    # Logged without request bodies, tokens or user data; the client gets no stack trace.
    logger.error("Unhandled %s on %s %s", type(exc).__name__, request.method, request.url.path, exc_info=exc)
    return JSONResponse(status_code=500, content={"detail": "Something went wrong on the server. Please try again."})


@app.exception_handler(RequestValidationError)
async def invalid_request(_request: Request, exc: RequestValidationError) -> JSONResponse:
    # Field errors only: the submitted values (which may include passwords) are not echoed back.
    errors = [{"loc": list(e.get("loc", [])), "msg": e.get("msg", "Invalid value"), "type": e.get("type")}
              for e in exc.errors()]
    return JSONResponse(status_code=422, content={"detail": errors})


def current_user(request: Request, db: Session = Depends(get_db)) -> User:
    user = db.get(User, get_user_id(request))
    if not user:
        raise HTTPException(status_code=401, detail="User account no longer exists")
    return user


@app.get("/api/health")
def health(response: Response, db: Session = Depends(get_db)) -> dict[str, str]:
    """Liveness plus a database ping. No secrets or connection details."""
    try:
        db.execute(text("SELECT 1"))
        database = "ok"
    except SQLAlchemyError:
        database = "unavailable"
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return {"status": "ok" if database == "ok" else "degraded", "version": APP_VERSION, "database": database,
            "environment": "production" if settings.is_production else "development"}


@app.post("/api/admin/init-db", status_code=status.HTTP_200_OK)
def init_database(x_admin_secret: str = Header(default="")) -> dict[str, str]:
    """Create missing tables (idempotent). Disabled unless ADMIN_SECRET is set; send it as X-Admin-Secret."""
    if not settings.admin_secret or not hmac.compare_digest(x_admin_secret, settings.admin_secret):
        raise HTTPException(status_code=404, detail="Not found")
    Base.metadata.create_all(bind=engine)
    return {"status": "tables ready"}


@app.get("/api/auth/google/config")
def google_auth_config() -> dict[str, str | bool]:
    return {
        "enabled": bool(settings.google_client_id),
        "client_id": settings.google_client_id,
    }


@app.get("/api/stocks/search", response_model=StockSearchResponse)
def stock_search(
    q: str = Query(min_length=2, max_length=80),
    market: MarketCode = "US",
    _user: User = Depends(current_user),
) -> StockSearchResponse:
    try:
        return search_stocks(q, market)
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    except YFinanceError as error:
        raise HTTPException(status_code=502, detail=str(error)) from error


@app.get("/api/stocks/{ticker}/market-data", response_model=MarketDataResponse)
def stock_market_data(
    ticker: str,
    period: TechnicalPeriod = "1y",
    market: MarketCode = "US",
    interval: MarketInterval = "1d",
    _user: User = Depends(current_user),
) -> MarketDataResponse:
    try:
        return fetch_market_data(ticker, period, market, interval)
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    except YFinanceError as error:
        raise HTTPException(status_code=502, detail=str(error)) from error


@app.get("/api/stocks/{ticker}/quote", response_model=QuoteResponse)
def stock_quote(
    ticker: str,
    market: MarketCode = "US",
    _user: User = Depends(current_user),
) -> QuoteResponse:
    try:
        return fetch_stock_quote(ticker, market)
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    except YFinanceError as error:
        raise HTTPException(status_code=502, detail=str(error)) from error


@app.get("/api/stocks/{ticker}/benchmark", response_model=BenchmarkComparisonResponse)
def stock_benchmark(
    ticker: str,
    period: TechnicalPeriod = "1y",
    market: MarketCode = "US",
    _user: User = Depends(current_user),
) -> BenchmarkComparisonResponse:
    try:
        return fetch_benchmark_comparison(ticker, period, market)
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    except YFinanceError as error:
        raise HTTPException(status_code=502, detail=str(error)) from error


@app.post("/api/research/fundamental", response_model=FundamentalAnalysisResponse)
def fundamental_analysis(
    payload: FundamentalAnalysisRequest,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> FundamentalAnalysisResponse:
    try:
        ticker = normalize_ticker(payload.ticker, payload.market)
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    task = ResearchTask(
        user_id=user.user_id,
        ticker=ticker,
        market=payload.market,
        requested_period=payload.period,
        status="running",
    )
    db.add(task)
    db.commit()
    db.refresh(task)
    try:
        result = run_fundamental_analysis(ticker, payload.period, payload.market)
        task.status = "completed"
        task.result_json = result.model_dump(mode="json")
        task.completed_at = utc_now()
        db.commit()
        return result
    except ValueError as error:
        task.status = "failed"
        task.error_message = str(error)
        task.completed_at = utc_now()
        db.commit()
        raise HTTPException(status_code=422, detail=str(error)) from error
    except YFinanceError as error:
        task.status = "failed"
        task.error_message = str(error)
        task.completed_at = utc_now()
        db.commit()
        raise HTTPException(status_code=502, detail=str(error)) from error


@app.post("/api/research/technical", response_model=TechnicalAnalysisResponse)
def technical_analysis(
    payload: TechnicalAnalysisRequest,
    _user: User = Depends(current_user),
) -> TechnicalAnalysisResponse:
    try:
        return run_technical_analysis(payload)
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    except YFinanceError as error:
        raise HTTPException(status_code=502, detail=str(error)) from error


@app.post("/api/research/news", response_model=NewsSentimentResponse)
def news_sentiment_analysis(
    payload: NewsSentimentRequest,
    _user: User = Depends(current_user),
) -> NewsSentimentResponse:
    try:
        return run_news_sentiment_analysis(payload.ticker, payload.market, payload.limit)
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    except YFinanceError as error:
        raise HTTPException(status_code=502, detail=str(error)) from error


@app.post("/api/research/risk", response_model=RiskOutput)
def risk_analysis(
    payload: FundamentalAnalysisRequest,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> RiskOutput:
    """Run the fundamental, technical and news agents in parallel, then the risk agent over their results."""
    try:
        ticker = normalize_ticker(payload.ticker, payload.market)
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    enforce_daily_limit(db, user.user_id, "research", settings.research_daily_limit, "research runs")
    db.commit()

    def attempt(fn):
        try:
            return fn()
        except (ValueError, YFinanceError):
            return None  # the risk agent reports the missing input instead of failing

    benchmark_ticker = risk_settings.benchmark_ticker(payload.market)
    with ThreadPoolExecutor(max_workers=4) as pool:
        fundamental_job = pool.submit(attempt, lambda: run_fundamental_analysis(ticker, payload.period, payload.market))
        technical_job = pool.submit(attempt, lambda: run_technical_analysis(
            TechnicalAnalysisRequest(ticker=payload.ticker, market=payload.market, period=payload.period)
        ))
        news_job = pool.submit(attempt, lambda: run_news_sentiment_analysis(payload.ticker, payload.market, 10))
        benchmark_job = pool.submit(attempt, lambda: fetch_benchmark_prices(benchmark_ticker, payload.period, payload.market))
    fundamental, technical, news = fundamental_job.result(), technical_job.result(), news_job.result()
    benchmark = benchmark_job.result()

    prices = fundamental.market_data.prices if fundamental else None
    if not prices:
        market_data = attempt(lambda: fetch_market_data(ticker, payload.period, payload.market, "1d"))
        prices = market_data.prices if market_data else None

    update = risk_node({
        "ticker": ticker,
        "market": payload.market,
        "ohlcv": prices,
        "fundamental": fundamental,
        "technical": technical,
        "news": news,
        "benchmark_ticker": benchmark_ticker,
        "benchmark_ohlcv": benchmark.prices if benchmark else None,
    })
    if update["risk"] is None:
        raise HTTPException(status_code=500, detail=f"Risk analysis failed: {update.get('risk_error')}")
    return update["risk"]


@app.get("/api/research/history", response_model=list[ResearchHistoryItem])
def research_history(
    limit: int = Query(default=20, ge=1, le=100),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> list[ResearchTask]:
    return list(
        db.scalars(
            select(ResearchTask)
            .where(ResearchTask.user_id == user.user_id)
            .order_by(ResearchTask.created_at.desc())
            .limit(limit)
        )
    )


@app.get("/api/research/history/{task_id}", response_model=ResearchReportResponse)
def research_report(
    task_id: int,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> ResearchReportResponse:
    task = db.scalar(
        select(ResearchTask).where(
            ResearchTask.task_id == task_id,
            ResearchTask.user_id == user.user_id,
        )
    )
    if not task:
        raise HTTPException(status_code=404, detail="Research report not found")
    result = task.result_json
    if isinstance(result, dict) and result.get("kind") == TASK_RESULT_KIND:
        # Supervisor runs store a pointer here; existing clients still get the fundamental payload.
        fundamental = db.scalar(select(AgentResult).where(
            AgentResult.task_id == task.task_id, AgentResult.agent_name == "fundamental"
        ))
        result = fundamental.output_json if fundamental and fundamental.output_json else None
    return ResearchReportResponse(
        task_id=task.task_id,
        ticker=task.ticker,
        market=task.market,
        requested_period=task.requested_period,
        status=task.status,
        error_message=task.error_message,
        created_at=task.created_at,
        completed_at=task.completed_at,
        result=result,
    )


@app.get("/api/stocks/saved", response_model=list[SavedStockResponse])
def saved_stocks(
    watchlist_name: str | None = Query(default=None, max_length=60),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> list[SavedStock]:
    query = select(SavedStock).where(SavedStock.user_id == user.user_id)
    if watchlist_name:
        query = query.where(SavedStock.watchlist_name == watchlist_name)
    return list(db.scalars(query.order_by(SavedStock.created_at.desc())))


@app.post(
    "/api/stocks/saved",
    response_model=SavedStockResponse,
    status_code=status.HTTP_201_CREATED,
)
def save_stock(
    payload: SavedStockCreate,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> SavedStock:
    try:
        ticker = normalize_ticker(payload.ticker, payload.market)
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    existing = db.scalar(
        select(SavedStock).where(
            SavedStock.user_id == user.user_id,
            SavedStock.ticker == ticker,
            SavedStock.watchlist_name == payload.watchlist_name,
        )
    )
    if existing:
        raise HTTPException(status_code=409, detail="This stock is already in that watchlist")
    stock = SavedStock(
        user_id=user.user_id,
        ticker=ticker,
        market=payload.market,
        watchlist_name=payload.watchlist_name,
    )
    db.add(stock)
    try:
        db.commit()
    except IntegrityError as error:
        db.rollback()
        raise HTTPException(status_code=409, detail="This stock is already in that watchlist") from error
    db.refresh(stock)
    return stock


@app.delete("/api/stocks/saved/{saved_stock_id}", status_code=status.HTTP_204_NO_CONTENT)
def remove_saved_stock(
    saved_stock_id: int,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> None:
    stock = db.scalar(
        select(SavedStock).where(
            SavedStock.saved_stock_id == saved_stock_id,
            SavedStock.user_id == user.user_id,
        )
    )
    if not stock:
        raise HTTPException(status_code=404, detail="Saved stock not found")
    db.delete(stock)
    db.commit()


def _get_or_create_preferences(user_id: int, db: Session) -> UserPreference:
    preference = db.get(UserPreference, user_id)
    if preference:
        return preference
    preference = UserPreference(user_id=user_id)
    db.add(preference)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        preference = db.get(UserPreference, user_id)
        if preference:
            return preference
        raise
    db.refresh(preference)
    return preference


@app.get("/api/preferences", response_model=UserPreferenceResponse)
def get_preferences(
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> UserPreference:
    return _get_or_create_preferences(user.user_id, db)


@app.put("/api/preferences", response_model=UserPreferenceResponse)
def update_preferences(
    payload: UserPreferenceUpdate,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> UserPreference:
    preference = _get_or_create_preferences(user.user_id, db)
    preference.market = payload.market
    preference.analysis_period = payload.analysis_period
    db.commit()
    db.refresh(preference)
    return preference


@app.post("/api/auth/register", response_model=UserResponse, status_code=status.HTTP_201_CREATED)
def register(payload: RegistrationRequest, db: Session = Depends(get_db)) -> User:
    email = payload.email.lower()
    if db.scalar(select(User).where(User.email == email)):
        raise HTTPException(status_code=409, detail="An account with this email already exists")
    user = User(
        full_name=payload.full_name.strip(),
        email=email,
        password_hash=hash_password(payload.password),
    )
    db.add(user)
    db.flush()
    db.add(UserPreference(user_id=user.user_id))
    db.commit()
    db.refresh(user)
    return user


@app.post("/api/auth/login", response_model=TokenResponse)
def login(payload: LoginRequest, response: Response, db: Session = Depends(get_db)) -> TokenResponse:
    user = db.scalar(select(User).where(User.email == payload.email.lower()))
    if not user or not verify_password(payload.password, user.password_hash):
        raise HTTPException(status_code=401, detail="Incorrect email or password")

    return _create_session(user, response)


@app.post("/api/auth/google", response_model=TokenResponse)
def google_login(
    payload: GoogleAuthRequest,
    response: Response,
    db: Session = Depends(get_db),
) -> TokenResponse:
    if not settings.google_client_id:
        raise HTTPException(status_code=503, detail="Google sign-in is not configured")
    try:
        claims = id_token.verify_oauth2_token(
            payload.credential,
            GoogleRequest(),
            audience=settings.google_client_id,
        )
    except ValueError as error:
        raise HTTPException(status_code=401, detail="Invalid Google sign-in credential") from error
    except GoogleAuthError as error:
        raise HTTPException(status_code=502, detail="Google sign-in verification is temporarily unavailable") from error

    email = claims.get("email")
    if not claims.get("sub") or not isinstance(email, str) or claims.get("email_verified") is not True:
        raise HTTPException(status_code=401, detail="Google must provide a verified email address")

    normalized_email = email.lower()
    user = db.scalar(select(User).where(User.email == normalized_email))
    if not user:
        full_name = str(claims.get("name") or normalized_email.split("@", 1)[0]).strip()[:120]
        user = User(
            full_name=full_name or "Google User",
            email=normalized_email,
            password_hash=hash_password(secrets.token_urlsafe(48)),
        )
        db.add(user)
        try:
            db.flush()
        except IntegrityError:
            db.rollback()
            user = db.scalar(select(User).where(User.email == normalized_email))
            if not user:
                raise HTTPException(status_code=409, detail="Could not create the Google account")
        else:
            db.add(UserPreference(user_id=user.user_id))
            db.commit()
            db.refresh(user)

    return _create_session(user, response)


def _create_session(user: User, response: Response) -> TokenResponse:
    token = create_access_token(user.user_id)
    response.set_cookie(
        "access_token",
        token,
        httponly=True,
        secure=settings.cookie_secure,  # HTTPS only in production (and whenever SameSite=None)
        samesite=settings.cookie_samesite.lower(),  # type: ignore[arg-type]
        max_age=settings.jwt_expire_minutes * 60,
        path="/",
    )
    return TokenResponse(access_token=token, token_type="bearer", user=user)


@app.post("/api/auth/logout", status_code=status.HTTP_204_NO_CONTENT)
def logout(response: Response) -> None:
    response.delete_cookie("access_token", path="/", secure=settings.cookie_secure,
                           samesite=settings.cookie_samesite.lower())  # type: ignore[arg-type]


@app.get("/api/auth/me", response_model=UserResponse)
def me(user: User = Depends(current_user)) -> User:
    return user
