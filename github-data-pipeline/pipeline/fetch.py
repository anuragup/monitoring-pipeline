"""
GitHub API fetcher.
Pulls commits, pull requests, issues, and releases for a given repository.
All HTTP calls are traced via OpenTelemetry and counted via metrics.
"""

import os
import time
import logging
import requests
from datetime import datetime, timezone, timedelta
from opentelemetry import trace

import metrics as m

logger = logging.getLogger(__name__)

GITHUB_API_BASE = "https://api.github.com"
DEFAULT_LOOKBACK_HOURS = int(os.getenv("LOOKBACK_HOURS", "24"))


class GitHubClient:
    """Thin wrapper around the GitHub REST API."""

    def __init__(self, token: str):
        self.session = requests.Session()
        self.session.headers.update({
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        })

    # ── internal helpers ─────────────────────────────────────────────────────

    def _get(self, path: str, params: dict = None) -> list:
        """Paginated GET; returns all items across pages."""
        url = f"{GITHUB_API_BASE}{path}"
        items = []
        page = 1
        while True:
            p = dict(params or {})
            p.update({"per_page": 100, "page": page})

            with m.tracer.start_as_current_span(
                f"github.get {path}",
                attributes={"http.url": url, "http.page": page},
            ) as span:
                m.github_api_calls.add(1, {"endpoint": path})
                try:
                    resp = self.session.get(url, params=p, timeout=30)
                    span.set_attribute("http.status_code", resp.status_code)

                    # Track rate limit
                    remaining = int(resp.headers.get("X-RateLimit-Remaining", 0))
                    # Reset UpDownCounter to current value (approximate)
                    m.github_rate_limit_remaining.add(
                        remaining - getattr(self, "_last_rl", remaining),
                        {"resource": path.split("/")[3] if len(path.split("/")) > 3 else "api"},
                    )
                    self._last_rl = remaining

                    if resp.status_code == 422:
                        logger.warning("422 from GitHub for %s — skipping page", path)
                        break

                    resp.raise_for_status()
                except requests.HTTPError as exc:
                    m.github_api_errors.add(1, {"endpoint": path, "status": str(resp.status_code)})
                    span.set_status(trace.StatusCode.ERROR, str(exc))
                    logger.error("GitHub API error %s: %s", path, exc)
                    raise

                batch = resp.json()
                if not isinstance(batch, list) or not batch:
                    break
                items.extend(batch)
                page += 1

        return items

    # ── public fetch methods ─────────────────────────────────────────────────

    def fetch_commits(self, owner: str, repo: str, since: datetime = None) -> list:
        """Return commits since `since` (default: last LOOKBACK_HOURS hours)."""
        if since is None:
            since = datetime.now(timezone.utc) - timedelta(hours=DEFAULT_LOOKBACK_HOURS)

        start = time.perf_counter()
        with m.tracer.start_as_current_span(
            "fetch.commits",
            attributes={"repo": f"{owner}/{repo}"},
        ):
            data = self._get(
                f"/repos/{owner}/{repo}/commits",
                params={"since": since.isoformat()},
            )
        elapsed = time.perf_counter() - start
        m.fetch_duration.record(elapsed, {"entity": "commits"})
        logger.info("Fetched %d commits from %s/%s", len(data), owner, repo)
        return data

    def fetch_pull_requests(self, owner: str, repo: str, state: str = "all") -> list:
        """Return pull requests (open + closed by default)."""
        start = time.perf_counter()
        with m.tracer.start_as_current_span(
            "fetch.pull_requests",
            attributes={"repo": f"{owner}/{repo}", "state": state},
        ):
            data = self._get(
                f"/repos/{owner}/{repo}/pulls",
                params={"state": state, "sort": "updated", "direction": "desc"},
            )
        elapsed = time.perf_counter() - start
        m.fetch_duration.record(elapsed, {"entity": "pull_requests"})
        logger.info("Fetched %d PRs from %s/%s", len(data), owner, repo)
        return data

    def fetch_issues(self, owner: str, repo: str, state: str = "all") -> list:
        """Return issues (GitHub issues, not PRs — filtered server-side)."""
        start = time.perf_counter()
        with m.tracer.start_as_current_span(
            "fetch.issues",
            attributes={"repo": f"{owner}/{repo}", "state": state},
        ):
            raw = self._get(
                f"/repos/{owner}/{repo}/issues",
                params={"state": state, "sort": "updated", "direction": "desc"},
            )
        # GitHub /issues returns PRs too; filter them out
        data = [i for i in raw if "pull_request" not in i]
        elapsed = time.perf_counter() - start
        m.fetch_duration.record(elapsed, {"entity": "issues"})
        logger.info("Fetched %d issues from %s/%s", len(data), owner, repo)
        return data

    def fetch_releases(self, owner: str, repo: str) -> list:
        """Return all releases."""
        start = time.perf_counter()
        with m.tracer.start_as_current_span(
            "fetch.releases",
            attributes={"repo": f"{owner}/{repo}"},
        ):
            data = self._get(f"/repos/{owner}/{repo}/releases")
        elapsed = time.perf_counter() - start
        m.fetch_duration.record(elapsed, {"entity": "releases"})
        logger.info("Fetched %d releases from %s/%s", len(data), owner, repo)
        return data

    def fetch_repo_stats(self, owner: str, repo: str) -> dict:
        """Return repository metadata (stars, forks, open issues count, etc.)."""
        with m.tracer.start_as_current_span(
            "fetch.repo_stats",
            attributes={"repo": f"{owner}/{repo}"},
        ):
            m.github_api_calls.add(1, {"endpoint": f"/repos/{owner}/{repo}"})
            resp = self.session.get(
                f"{GITHUB_API_BASE}/repos/{owner}/{repo}", timeout=30
            )
            resp.raise_for_status()
        return resp.json()
