"""
GitHub Data Pipeline — main entry point.

Flow:
  1. Read config from environment variables
  2. Connect to PostgreSQL, ensure schema
  3. Fetch data from GitHub API (commits, PRs, issues, releases, repo stats)
  4. Transform raw JSON into clean dicts
  5. Upsert into PostgreSQL
  6. Record run metadata and emit OTel metrics/traces

Environment variables (required):
  GITHUB_TOKEN       — Personal Access Token with `repo` scope
  GITHUB_OWNER       — GitHub org or user (e.g. "kubernetes")
  GITHUB_REPO        — Repository name (e.g. "kubernetes")
  POSTGRES_HOST      — PostgreSQL host (e.g. "postgres")
  POSTGRES_DB        — Database name
  POSTGRES_USER      — DB user
  POSTGRES_PASSWORD  — DB password

Optional:
  POSTGRES_PORT      — default 5432
  LOOKBACK_HOURS     — how far back to fetch commits (default 24)
  OTEL_EXPORTER_OTLP_ENDPOINT — default http://otel-collector:4317
"""

import os
import sys
import time
import logging

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s — %(message)s",
)
logger = logging.getLogger("pipeline.main")

import metrics as m
from fetch import GitHubClient
from transform import (
    transform_commits,
    transform_pull_requests,
    transform_issues,
    transform_releases,
    transform_repo_stats,
)
import load as db


def run():
    owner = os.environ["GITHUB_OWNER"]
    repo  = os.environ["GITHUB_REPO"]
    token = os.environ["GITHUB_TOKEN"]
    repo_full = f"{owner}/{repo}"

    logger.info("=== Pipeline starting: %s ===", repo_full)
    pipeline_start = time.perf_counter()
    status = "success"
    error_msg = None
    counts = {}

    with m.tracer.start_as_current_span(
        "pipeline.run",
        attributes={"repo": repo_full},
    ) as root_span:
        try:
            # ── DB connection & schema ─────────────────────────────────────
            logger.info("Connecting to PostgreSQL …")
            conn = db.get_connection()
            db.ensure_schema(conn)

            # ── GitHub API client ──────────────────────────────────────────
            client = GitHubClient(token)

            # ── Repo stats ─────────────────────────────────────────────────
            logger.info("Fetching repo stats …")
            raw_stats = client.fetch_repo_stats(owner, repo)
            stats_row  = transform_repo_stats(raw_stats, owner, repo)
            db.load_repo_stats(conn, stats_row)

            # ── Commits ────────────────────────────────────────────────────
            logger.info("Fetching commits …")
            raw_commits = client.fetch_commits(owner, repo)
            commit_rows = transform_commits(raw_commits, owner, repo)
            counts["commits"] = db.load_commits(conn, commit_rows)

            # ── Pull Requests ──────────────────────────────────────────────
            logger.info("Fetching pull requests …")
            raw_prs  = client.fetch_pull_requests(owner, repo)
            pr_rows  = transform_pull_requests(raw_prs, owner, repo)
            counts["pull_requests"] = db.load_pull_requests(conn, pr_rows)

            # ── Issues ─────────────────────────────────────────────────────
            logger.info("Fetching issues …")
            raw_issues  = client.fetch_issues(owner, repo)
            issue_rows  = transform_issues(raw_issues, owner, repo)
            counts["issues"] = db.load_issues(conn, issue_rows)

            # ── Releases ───────────────────────────────────────────────────
            logger.info("Fetching releases …")
            raw_releases = client.fetch_releases(owner, repo)
            release_rows = transform_releases(raw_releases, owner, repo)
            counts["releases"] = db.load_releases(conn, release_rows)

            conn.close()

        except Exception as exc:
            status = "error"
            error_msg = str(exc)
            root_span.set_status(m.trace.StatusCode.ERROR, error_msg)
            logger.exception("Pipeline failed: %s", exc)

    duration = time.perf_counter() - pipeline_start

    # Record run in DB (best-effort)
    try:
        conn2 = db.get_connection()
        db.record_pipeline_run(conn2, repo_full, duration, counts, status, error_msg)
        conn2.close()
    except Exception as exc:
        logger.warning("Could not write pipeline_run record: %s", exc)

    # Push pipeline duration metric
    m.pipeline_duration.record(duration, {"repo": repo_full, "status": status})

    # Flush OTel buffers
    m.shutdown()

    logger.info(
        "=== Pipeline finished in %.1fs — %s | commits=%d PRs=%d issues=%d releases=%d ===",
        duration, status,
        counts.get("commits", 0),
        counts.get("pull_requests", 0),
        counts.get("issues", 0),
        counts.get("releases", 0),
    )

    if status == "error":
        sys.exit(1)


if __name__ == "__main__":
    run()
