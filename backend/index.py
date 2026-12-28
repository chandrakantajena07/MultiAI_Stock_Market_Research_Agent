"""Vercel entrypoint: the FastAPI app as one Python function (routes keep their /api prefix)."""

from app.main import app

__all__ = ["app"]
