"""Shared test setup. Runs before any test module is imported."""
import os

# Dummy values so core.config can load. These tests never connect to a database.
os.environ.setdefault("DATABASE_URL", "postgresql+psycopg://test:test@localhost:5432/test")
os.environ.setdefault("SECRET_KEY", "test-secret")


# --- Integration tests against a real PostgreSQL -------------------------------------------
# They use a separate "<db>_test" database, so they never touch your real data.
# Without a reachable database (plain `pytest` outside Docker) they are skipped.
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

APP_DIR = Path(__file__).resolve().parent.parent


@pytest.fixture(scope="session")
def db_engine():
    from alembic import command
    from alembic.config import Config

    url = make_url(os.environ["DATABASE_URL"])
    test_url = url.set(database=f"{url.database}_test")
    admin = create_engine(url.set(database="postgres"), isolation_level="AUTOCOMMIT")
    try:
        with admin.connect() as conn:
            if not conn.scalar(text("SELECT 1 FROM pg_database WHERE datname = :n"), {"n": test_url.database}):
                conn.execute(text(f'CREATE DATABASE "{test_url.database}"'))
    except Exception as exc:  # no database available
        pytest.skip(f"PostgreSQL not reachable: {type(exc).__name__}")
    finally:
        admin.dispose()

    config = Config(str(APP_DIR / "alembic.ini"))
    config.set_main_option("script_location", str(APP_DIR / "migrations"))
    config.attributes["database_url"] = test_url.render_as_string(hide_password=False)
    command.upgrade(config, "head")  # the same migrations as production, views included

    engine = create_engine(test_url)
    yield engine
    engine.dispose()


@pytest.fixture
def db(db_engine):
    """A session whose changes are rolled back after each test."""
    with db_engine.connect() as conn:
        transaction = conn.begin()
        with Session(bind=conn, join_transaction_mode="create_savepoint") as session:
            yield session
        transaction.rollback()
