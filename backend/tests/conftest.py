"""Test settings: isolated in-memory database, provider cache off, development mode."""

import os

os.environ.setdefault("DATABASE_URL", "sqlite://")
os.environ["DATA_CACHE_ENABLED"] = "false"
os.environ["ENVIRONMENT"] = "development"
os.environ.pop("VERCEL", None)
os.environ.pop("VERCEL_ENV", None)
