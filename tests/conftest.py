"""Shared fixtures.

Database tests run against VRA_TEST_DATABASE_URL, which devbox sets to a
local `vra_test` database. Each test gets an empty `vra_test` schema with the
migrations applied, so ids start at 1. Without the variable those tests skip.
"""

from __future__ import annotations

import os

import psycopg
import pytest
from psycopg.conninfo import make_conninfo

from app import db
from app.migrate import migrate

SCHEMA = "vra_test"


@pytest.fixture
def tmp_db(monkeypatch):
    url = os.getenv("VRA_TEST_DATABASE_URL", "").strip()
    if not url:
        pytest.skip("VRA_TEST_DATABASE_URL is not set")
    with psycopg.connect(url, autocommit=True) as conn:
        conn.execute(f"DROP SCHEMA IF EXISTS {SCHEMA} CASCADE")
        conn.execute(f"CREATE SCHEMA {SCHEMA}")
        # pgvector lives in public, as in the cluster, so it survives the schema reset.
        conn.execute("CREATE EXTENSION IF NOT EXISTS vector SCHEMA public")
    monkeypatch.setenv("DATABASE_URL", make_conninfo(url, options=f"-c search_path={SCHEMA},public"))
    db.close_pool()
    migrate()
    yield
    db.close_pool()
