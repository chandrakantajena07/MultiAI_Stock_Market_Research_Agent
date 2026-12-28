"""One-time database setup: create all tables that do not exist yet. Safe to run again.

    cd backend && DATABASE_URL=<pooled or direct Postgres URL> python -m app.init_db
"""

from sqlalchemy import inspect

from . import models  # noqa: F401 - registers every table on Base.metadata
from .db import DATABASE_URL, Base, engine


def main() -> None:
    before = set(inspect(engine).get_table_names())
    Base.metadata.create_all(bind=engine)
    after = set(inspect(engine).get_table_names())
    target = DATABASE_URL.split("@")[-1].split("?")[0] if "@" in DATABASE_URL else DATABASE_URL
    print(f"Database {target}: {len(after)} tables ({len(after - before)} created)")


if __name__ == "__main__":
    main()
