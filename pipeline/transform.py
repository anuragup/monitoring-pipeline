"""
Data transformation layer.
Converts raw GitHub API JSON into clean, flat dicts ready for PostgreSQL.
"""

import logging
from datetime import datetime
from opentelemetry import trace
import metrics as m

logger = logging.getLogger(__name__)


def _parse_dt(value: str | None) -> datetime | None:
    """Parse ISO-8601 datetime string; return None if missing."""
    if not value:
        return None
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def transform_commits(raw: list, owner: str, repo: str) -> list[dict]:
    """
    Flatten commit objects into rows for the `commits` table.
    """
    rows = []
    with m.tracer.start_as_current_span(
        "transform.commits",
        attributes={"count": len(raw), "repo": f"{owner}/{repo}"},
    ):
        for item in raw:
            commit = item.get("commit", {})
            author = commit.get("author", {})
            gh_author = item.get("author") or {}
            rows.append({
                "sha":              item["sha"],
                "repo_full_name":   f"{owner}/{repo}",
                "message":          commit.get("message", "")[:2000],
                "author_name":      author.get("name"),
                "author_email":     author.get("email"),
                "author_login":     gh_author.get("login"),
                "committed_at":     _parse_dt(author.get("date")),
                "additions":        item.get("stats", {}).get("additions"),
                "deletions":        item.get("stats", {}).get("deletions"),
                "files_changed":    len(item.get("files", [])),
                "html_url":         item.get("html_url"),
            })
    m.records_ingested.add(len(rows), {"entity": "commits"})
    logger.info("Transformed %d commits", len(rows))
    return rows


def transform_pull_requests(raw: list, owner: str, repo: str) -> list[dict]:
    """
    Flatten PR objects into rows for the `pull_requests` table.
    """
    rows = []
    with m.tracer.start_as_current_span(
        "transform.pull_requests",
        attributes={"count": len(raw), "repo": f"{owner}/{repo}"},
    ):
        for item in raw:
            user = item.get("user") or {}
            rows.append({
                "pr_id":            item["id"],
                "pr_number":        item["number"],
                "repo_full_name":   f"{owner}/{repo}",
                "title":            item.get("title", "")[:500],
                "state":            item.get("state"),
                "author_login":     user.get("login"),
                "base_branch":      (item.get("base") or {}).get("ref"),
                "head_branch":      (item.get("head") or {}).get("ref"),
                "created_at":       _parse_dt(item.get("created_at")),
                "updated_at":       _parse_dt(item.get("updated_at")),
                "merged_at":        _parse_dt(item.get("merged_at")),
                "closed_at":        _parse_dt(item.get("closed_at")),
                "draft":            item.get("draft", False),
                "comments":         item.get("comments", 0),
                "review_comments":  item.get("review_comments", 0),
                "commits_count":    item.get("commits", 0),
                "additions":        item.get("additions"),
                "deletions":        item.get("deletions"),
                "changed_files":    item.get("changed_files"),
                "html_url":         item.get("html_url"),
                "labels":           ",".join(
                    lbl["name"] for lbl in item.get("labels", [])
                ),
            })
    m.records_ingested.add(len(rows), {"entity": "pull_requests"})
    logger.info("Transformed %d pull requests", len(rows))
    return rows


def transform_issues(raw: list, owner: str, repo: str) -> list[dict]:
    """
    Flatten issue objects into rows for the `issues` table.
    """
    rows = []
    with m.tracer.start_as_current_span(
        "transform.issues",
        attributes={"count": len(raw), "repo": f"{owner}/{repo}"},
    ):
        for item in raw:
            user = item.get("user") or {}
            assignee = item.get("assignee") or {}
            rows.append({
                "issue_id":         item["id"],
                "issue_number":     item["number"],
                "repo_full_name":   f"{owner}/{repo}",
                "title":            item.get("title", "")[:500],
                "state":            item.get("state"),
                "author_login":     user.get("login"),
                "assignee_login":   assignee.get("login"),
                "created_at":       _parse_dt(item.get("created_at")),
                "updated_at":       _parse_dt(item.get("updated_at")),
                "closed_at":        _parse_dt(item.get("closed_at")),
                "comments":         item.get("comments", 0),
                "labels":           ",".join(
                    lbl["name"] for lbl in item.get("labels", [])
                ),
                "html_url":         item.get("html_url"),
            })
    m.records_ingested.add(len(rows), {"entity": "issues"})
    logger.info("Transformed %d issues", len(rows))
    return rows


def transform_releases(raw: list, owner: str, repo: str) -> list[dict]:
    """
    Flatten release objects into rows for the `releases` table.
    """
    rows = []
    with m.tracer.start_as_current_span(
        "transform.releases",
        attributes={"count": len(raw), "repo": f"{owner}/{repo}"},
    ):
        for item in raw:
            author = item.get("author") or {}
            rows.append({
                "release_id":       item["id"],
                "repo_full_name":   f"{owner}/{repo}",
                "tag_name":         item.get("tag_name"),
                "name":             item.get("name", "")[:200],
                "author_login":     author.get("login"),
                "draft":            item.get("draft", False),
                "prerelease":       item.get("prerelease", False),
                "created_at":       _parse_dt(item.get("created_at")),
                "published_at":     _parse_dt(item.get("published_at")),
                "asset_count":      len(item.get("assets", [])),
                "html_url":         item.get("html_url"),
            })
    m.records_ingested.add(len(rows), {"entity": "releases"})
    logger.info("Transformed %d releases", len(rows))
    return rows


def transform_repo_stats(raw: dict, owner: str, repo: str) -> dict:
    """Flatten repository metadata into a single row."""
    return {
        "repo_full_name":   f"{owner}/{repo}",
        "description":      (raw.get("description") or "")[:500],
        "stars":            raw.get("stargazers_count", 0),
        "forks":            raw.get("forks_count", 0),
        "open_issues":      raw.get("open_issues_count", 0),
        "watchers":         raw.get("watchers_count", 0),
        "default_branch":   raw.get("default_branch", "main"),
        "language":         raw.get("language"),
        "created_at":       _parse_dt(raw.get("created_at")),
        "updated_at":       _parse_dt(raw.get("updated_at")),
        "pushed_at":        _parse_dt(raw.get("pushed_at")),
        "size_kb":          raw.get("size", 0),
        "archived":         raw.get("archived", False),
    }
