"""
PostgreSQL loader.
Creates tables on first run, then upserts records.
All DB operations are traced and timed via OTel.
"""

import os
import time
import logging
import psycopg2
import psycopg2.extras
from opentelemetry import trace
import metrics as m

logger = logging.getLogger(__name__)


def get_connection():
    """Return a new psycopg2 connection from environment variables."""
    return psycopg2.connect(
        host=os.environ["POSTGRES_HOST"],
        port=int(os.getenv("POSTGRES_PORT", "5432")),
        dbname=os.environ["POSTGRES_DB"],
        user=os.environ["POSTGRES_USER"],
        password=os.environ["POSTGRES_PASSWORD"],
        connect_timeout=10,
    )


DDL = """
CREATE TABLE IF NOT EXISTS repo_stats (
    repo_full_name  TEXT PRIMARY KEY,
    description     TEXT,
    stars           INT,
    forks           INT,
    open_issues     INT,
    watchers        INT,
    default_branch  TEXT,
    language        TEXT,
    created_at      TIMESTAMPTZ,
    updated_at      TIMESTAMPTZ,
    pushed_at       TIMESTAMPTZ,
    size_kb         INT,
    archived        BOOLEAN,
    ingested_at     TIMESTAMPTZ DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS commits (
    sha             TEXT PRIMARY KEY,
    repo_full_name  TEXT NOT NULL,
    message         TEXT,
    author_name     TEXT,
    author_email    TEXT,
    author_login    TEXT,
    committed_at    TIMESTAMPTZ,
    additions       INT,
    deletions       INT,
    files_changed   INT,
    html_url        TEXT,
    ingested_at     TIMESTAMPTZ DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS pull_requests (
    pr_id           BIGINT PRIMARY KEY,
    pr_number       INT,
    repo_full_name  TEXT NOT NULL,
    title           TEXT,
    state           TEXT,
    author_login    TEXT,
    base_branch     TEXT,
    head_branch     TEXT,
    created_at      TIMESTAMPTZ,
    updated_at      TIMESTAMPTZ,
    merged_at       TIMESTAMPTZ,
    closed_at       TIMESTAMPTZ,
    draft           BOOLEAN,
    comments        INT,
    review_comments INT,
    commits_count   INT,
    additions       INT,
    deletions       INT,
    changed_files   INT,
    html_url        TEXT,
    labels          TEXT,
    ingested_at     TIMESTAMPTZ DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS issues (
    issue_id        BIGINT PRIMARY KEY,
    issue_number    INT,
    repo_full_name  TEXT NOT NULL,
    title           TEXT,
    state           TEXT,
    author_login    TEXT,
    assignee_login  TEXT,
    created_at      TIMESTAMPTZ,
    updated_at      TIMESTAMPTZ,
    closed_at       TIMESTAMPTZ,
    comments        INT,
    labels          TEXT,
    html_url        TEXT,
    ingested_at     TIMESTAMPTZ DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS releases (
    release_id      BIGINT PRIMARY KEY,
    repo_full_name  TEXT NOT NULL,
    tag_name        TEXT,
    name            TEXT,
    author_login    TEXT,
    draft           BOOLEAN,
    prerelease      BOOLEAN,
    created_at      TIMESTAMPTZ,
    published_at    TIMESTAMPTZ,
    asset_count     INT,
    html_url        TEXT,
    ingested_at     TIMESTAMPTZ DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS pipeline_runs (
    id              SERIAL PRIMARY KEY,
    repo_full_name  TEXT,
    run_at          TIMESTAMPTZ DEFAULT NOW(),
    duration_sec    FLOAT,
    commits_loaded  INT DEFAULT 0,
    prs_loaded      INT DEFAULT 0,
    issues_loaded   INT DEFAULT 0,
    releases_loaded INT DEFAULT 0,
    status          TEXT DEFAULT 'success',
    error_message   TEXT
);
"""


def ensure_schema(conn):
    """Create tables if they don't exist."""
    with conn.cursor() as cur:
        cur.execute(DDL)
    conn.commit()
    logger.info("Schema ready")


def _upsert(conn, table: str, rows: list[dict], conflict_col: str, entity: str):
    """Generic upsert: INSERT … ON CONFLICT DO UPDATE for all columns."""
    if not rows:
        return 0

    start = time.perf_counter()
    cols = list(rows[0].keys())
    # Build SET clause for every non-PK column
    update_cols = [c for c in cols if c != conflict_col]
    set_clause = ", ".join(f"{c} = EXCLUDED.{c}" for c in update_cols)

    sql = (
        f"INSERT INTO {table} ({', '.join(cols)}) "
        f"VALUES %s "
        f"ON CONFLICT ({conflict_col}) DO UPDATE SET {set_clause}, "
        f"ingested_at = NOW()"
    )

    values = [[row[c] for c in cols] for row in rows]

    with m.tracer.start_as_current_span(
        f"db.upsert.{table}",
        attributes={"db.table": table, "db.rows": len(rows)},
    ):
        with conn.cursor() as cur:
            psycopg2.extras.execute_values(cur, sql, values, page_size=500)
        conn.commit()

    elapsed = time.perf_counter() - start
    m.db_load_duration.record(elapsed, {"entity": entity})
    m.db_rows_upserted.add(len(rows), {"table": table})
    logger.info("Upserted %d rows into %s (%.2fs)", len(rows), table, elapsed)
    return len(rows)


def load_repo_stats(conn, row: dict) -> int:
    return _upsert(conn, "repo_stats", [row], "repo_full_name", "repo_stats")


def load_commits(conn, rows: list[dict]) -> int:
    return _upsert(conn, "commits", rows, "sha", "commits")


def load_pull_requests(conn, rows: list[dict]) -> int:
    return _upsert(conn, "pull_requests", rows, "pr_id", "pull_requests")


def load_issues(conn, rows: list[dict]) -> int:
    return _upsert(conn, "issues", rows, "issue_id", "issues")


def load_releases(conn, rows: list[dict]) -> int:
    return _upsert(conn, "releases", rows, "release_id", "releases")


def record_pipeline_run(conn, repo: str, duration: float, counts: dict,
                        status: str = "success", error: str = None):
    """Write a row to pipeline_runs for auditability."""
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO pipeline_runs
              (repo_full_name, duration_sec,
               commits_loaded, prs_loaded, issues_loaded, releases_loaded,
               status, error_message)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s)
            """,
            (
                repo, round(duration, 3),
                counts.get("commits", 0),
                counts.get("pull_requests", 0),
                counts.get("issues", 0),
                counts.get("releases", 0),
                status, error,
            ),
        )
    conn.commit()
