"""Risk agent settings. Every value can be overridden from the environment with a RISK_ prefix."""

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


DEFAULT_SCORE_WEIGHTS: dict[str, float] = {
    "volatility": 0.25,
    "drawdown": 0.20,
    "tail_risk": 0.20,
    "fundamental": 0.15,
    "news": 0.10,
    "data_quality": 0.10,
}


class RiskSettings(BaseSettings):
    risk_free_rate_nse: float = 0.065
    risk_free_rate_bse: float = 0.065
    risk_free_rate_us: float = 0.04
    benchmark_nse: str = "^NSEI"
    benchmark_bse: str = "^NSEI"
    benchmark_us: str = "^GSPC"
    monte_carlo_paths: int = 1000
    monte_carlo_days: int = 252
    monte_carlo_seed: int = 42
    stale_price_days: int = 5
    stale_news_days: int = 30
    high_score_threshold: float = 65.0
    medium_score_threshold: float = 35.0
    high_drawdown_percent: float = 40.0
    high_volatility_percent: float = 40.0
    max_chart_points: int = 300
    score_weights: dict[str, float] = Field(default_factory=lambda: dict(DEFAULT_SCORE_WEIGHTS))

    model_config = SettingsConfigDict(env_prefix="RISK_", env_file=".env", extra="ignore")

    def risk_free_rate(self, market: str) -> float:
        return {"NSE": self.risk_free_rate_nse, "BSE": self.risk_free_rate_bse}.get(market, self.risk_free_rate_us)

    def benchmark_ticker(self, market: str) -> str:
        return {"NSE": self.benchmark_nse, "BSE": self.benchmark_bse}.get(market, self.benchmark_us)


risk_settings = RiskSettings()
