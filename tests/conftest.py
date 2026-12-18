"""Optional per-test PostgreSQL schemas for running the original regression suite."""
import os
from uuid import uuid4

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import make_conninfo


@pytest.fixture(autouse=True)
def isolate_postgres_regression(request, monkeypatch):
    root = os.getenv("ROOMRENT_REGRESSION_POSTGRES_URL")
    if not root or request.module.__name__.split(".")[-1] not in {"test_accounts", "test_workflows"}:
        yield
        return
    # These explicitly exercise old SQLite DDL and the old SQLite upgrade path.
    if request.node.name in {
        "test_developer_migration_preserves_existing_accounts_and_links",
        "test_delete_account_removes_sign_in_access_and_preserves_property_history",
        "test_existing_database_migrates_and_owner_can_recover_using_saved_code_or_cli",
    }:
        pytest.skip("SQLite-specific migration regression")
    schema = "rr_regression_" + uuid4().hex
    with psycopg.connect(root, autocommit=True) as conn:
        conn.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
    monkeypatch.setenv("ROOMRENT_DATABASE_URL", make_conninfo(root, options=f"-csearch_path={schema}"))
    try:
        yield
    finally:
        with psycopg.connect(root, autocommit=True) as conn:
            conn.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))
