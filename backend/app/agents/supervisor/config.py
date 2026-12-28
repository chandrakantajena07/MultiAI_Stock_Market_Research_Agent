"""Supervisor limits. Every value can be overridden with a SUPERVISOR_* environment variable."""

from pydantic_settings import BaseSettings, SettingsConfigDict


class SupervisorSettings(BaseSettings):
    max_retries: int = 2  # retries after the first attempt, so 3 attempts in total
    agent_timeout_seconds: float = 60.0
    backoff_base_seconds: float = 1.0  # waits 1s before retry 1, 2s before retry 2
    news_article_limit: int = 10
    sse_poll_seconds: float = 0.5
    sse_max_seconds: float = 900.0
    # Serverless limits: one run must finish inside the function's maxDuration (300s on Vercel Hobby).
    run_deadline_seconds: float = 270.0  # global deadline for a whole run, below maxDuration
    report_reserve_seconds: float = 35.0  # time kept for risk, conflicts and the report once agents stop
    stale_after_seconds: float = 360.0  # a running task with no progress for this long was cut off: marked partial

    model_config = SettingsConfigDict(env_prefix="SUPERVISOR_", env_file=".env", extra="ignore")

    @property
    def max_attempts(self) -> int:
        return self.max_retries + 1

    def backoff_seconds(self, retry_number: int) -> float:
        """Exponential backoff before retry N (1-based): base, 2*base, 4*base..."""
        return self.backoff_base_seconds * (2 ** (retry_number - 1))


supervisor_settings = SupervisorSettings()
