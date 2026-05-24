"""
reddit_monitor.py — Reddit monitor for the AI Social Listening & Outreach Pipeline.

Streams new submissions from configurable subreddits (or ``r/all``) using
`PRAW <https://praw.readthedocs.io/>`_, matches them against keywords, and
emits :class:`~monitors.base_monitor.Lead` objects into the pipeline.

PRAW is synchronous, so every blocking call is wrapped with
:func:`asyncio.to_thread` to keep the event-loop responsive.

Configuration (environment variables):
    REDDIT_CLIENT_ID        — OAuth2 client ID
    REDDIT_CLIENT_SECRET    — OAuth2 client secret
    REDDIT_USER_AGENT       — descriptive user-agent string
    REDDIT_USERNAME         — (optional) for authenticated browsing
    REDDIT_PASSWORD          — (optional)
    REDDIT_SUBREDDITS       — comma-separated, default see below
    REDDIT_MIN_UPVOTES      — minimum score filter (default 1)
    REDDIT_MIN_ACCOUNT_AGE_DAYS — minimum author account age (default 7)
    REDDIT_RATE_LIMIT_DELAY — seconds between polls (default 3.0)

Quick test::

    python -m monitors.reddit_monitor
"""

from __future__ import annotations

import asyncio
import os
import time
from datetime import datetime, timezone
from typing import Any, AsyncIterator, Sequence

import praw  # type: ignore[import-untyped]
from loguru import logger

from monitors.base_monitor import BaseMonitor, Lead, LeadCallback


# Default subreddits to watch when none are configured.
_DEFAULT_SUBREDDITS: list[str] = [
    "webdev",
    "smallbusiness",
    "Entrepreneur",
    "startups",
    "forhire",
]


class RedditMonitor(BaseMonitor):
    """Scan Reddit submissions for keyword-matched leads.

    Uses PRAW's ``subreddit.stream.submissions()`` wrapped in
    ``asyncio.to_thread`` so the monitor can coexist with other async
    tasks on the same event-loop.

    Args:
        keywords: Keyword strings (or regex patterns) to match.
        subreddits: Subreddit names to watch.  Pass ``["all"]`` for r/all.
        min_upvotes: Ignore submissions with fewer upvotes than this.
        min_account_age_days: Ignore authors whose account is younger.
        rate_limit_delay: Min seconds between stream poll ticks.
        dedup_db_path: SQLite dedup path.  ``None`` → default.
        webhook_url: Pipeline webhook endpoint.
        lead_callback: Async callback for in-process pipelines.
    """

    def __init__(
        self,
        keywords: Sequence[str],
        subreddits: Sequence[str] | None = None,
        min_upvotes: int | None = None,
        min_account_age_days: int | None = None,
        rate_limit_delay: float | None = None,
        dedup_db_path: str | None = None,
        webhook_url: str | None = None,
        lead_callback: LeadCallback | None = None,
    ) -> None:
        # ── resolve config from env ─────────────────────────────────────
        self.subreddits = list(
            subreddits
            or os.getenv("REDDIT_SUBREDDITS", "").split(",")
            or _DEFAULT_SUBREDDITS
        )
        # Strip whitespace; drop empties.
        self.subreddits = [s.strip() for s in self.subreddits if s.strip()]
        if not self.subreddits:
            self.subreddits = _DEFAULT_SUBREDDITS

        self.min_upvotes: int = (
            min_upvotes
            if min_upvotes is not None
            else int(os.getenv("REDDIT_MIN_UPVOTES", "1"))
        )
        self.min_account_age_days: int = (
            min_account_age_days
            if min_account_age_days is not None
            else int(os.getenv("REDDIT_MIN_ACCOUNT_AGE_DAYS", "7"))
        )
        _delay = (
            rate_limit_delay
            if rate_limit_delay is not None
            else float(os.getenv("REDDIT_RATE_LIMIT_DELAY", "3.0"))
        )

        super().__init__(
            platform_name="reddit",
            keywords=keywords,
            rate_limit_delay=_delay,
            dedup_db_path=dedup_db_path,
            webhook_url=webhook_url,
            lead_callback=lead_callback,
        )

        # ── create PRAW instance ────────────────────────────────────────
        self._reddit = praw.Reddit(
            client_id=os.getenv("REDDIT_CLIENT_ID", ""),
            client_secret=os.getenv("REDDIT_CLIENT_SECRET", ""),
            user_agent=os.getenv(
                "REDDIT_USER_AGENT",
                "SocialListeningBot/1.0 (by /u/pipeline_bot)",
            ),
            username=os.getenv("REDDIT_USERNAME"),
            password=os.getenv("REDDIT_PASSWORD"),
        )
        # Read-only mode if credentials aren't fully provided.
        self._reddit.read_only = not (
            os.getenv("REDDIT_USERNAME") and os.getenv("REDDIT_PASSWORD")
        )

        logger.info(
            "[reddit] Monitoring r/{} — min_upvotes={}, min_account_age={}d",
            "+".join(self.subreddits),
            self.min_upvotes,
            self.min_account_age_days,
        )

    # ── helpers ─────────────────────────────────────────────────────────────

    def _subreddit_handle(self) -> praw.models.Subreddit:
        """Return a multi-reddit handle for all configured subreddits."""
        return self._reddit.subreddit("+".join(self.subreddits))

    @staticmethod
    def _account_age_days(author: praw.models.Redditor | None) -> int:
        """Return the author's account age in days, or 0 if unavailable."""
        if author is None:
            return 0
        try:
            created = datetime.fromtimestamp(author.created_utc, tz=timezone.utc)
            return (datetime.now(timezone.utc) - created).days
        except Exception:
            return 0

    # ── abstract implementations ────────────────────────────────────────────

    async def scan(self) -> AsyncIterator[Any]:
        """Yield new Reddit submissions from the configured subreddits.

        PRAW's ``stream.submissions()`` is blocking, so we pull items in
        batches via ``asyncio.to_thread``.
        """

        def _fetch_batch(limit: int = 25) -> list[praw.models.Submission]:
            """Fetch the newest *limit* submissions (non-streaming, safe for threads)."""
            try:
                return list(self._subreddit_handle().new(limit=limit))
            except Exception:
                logger.exception("[reddit] Error fetching submissions")
                return []

        submissions = await asyncio.to_thread(_fetch_batch)
        for submission in submissions:
            yield submission

    async def extract_lead(self, raw: Any) -> Lead | None:
        """Convert a PRAW ``Submission`` to a :class:`Lead`.

        Returns ``None`` if the submission should be skipped (low upvotes,
        young account, deleted author, etc.).
        """
        submission: praw.models.Submission = raw

        # ── filters ─────────────────────────────────────────────────────
        if submission.score < self.min_upvotes:
            return None

        # Author may be None for deleted posts.
        author = submission.author
        if author is None:
            return None

        # Account-age filter (fetched in a thread to avoid blocking).
        try:
            age = await asyncio.to_thread(self._account_age_days, author)
            if age < self.min_account_age_days:
                logger.trace(
                    "[reddit] Skipping {} — account age {}d < {}d",
                    submission.id,
                    age,
                    self.min_account_age_days,
                )
                return None
        except Exception:
            pass  # be permissive if the check fails

        # ── keyword pre-filter (title + selftext) ───────────────────────
        combined_text = f"{submission.title} {submission.selftext}"
        matched = self.matches_keywords(combined_text)
        if not matched:
            return None

        # ── build Lead ──────────────────────────────────────────────────
        author_name = str(author)
        created_utc = datetime.fromtimestamp(submission.created_utc, tz=timezone.utc)

        return Lead(
            id=f"reddit_{submission.id}",
            platform="reddit",
            author=author_name,
            author_url=f"https://www.reddit.com/user/{author_name}",
            content=combined_text,
            url=f"https://www.reddit.com{submission.permalink}",
            timestamp=created_utc,
            matched_keywords=matched,
            metadata={
                "title": submission.title,
                "selftext": submission.selftext,
                "subreddit": str(submission.subreddit),
                "upvotes": submission.score,
                "num_comments": submission.num_comments,
                "link_flair_text": submission.link_flair_text,
                "is_self": submission.is_self,
                "account_age_days": age if "age" in dir() else None,
            },
        )

    async def on_match(self, lead: Lead) -> None:
        """Log the matched Reddit lead with contextual detail."""
        logger.success(
            "[reddit] 🎯 New lead from r/{sub} — u/{author} | ↑{score} | {url}",
            sub=lead.metadata.get("subreddit", "?"),
            author=lead.author,
            score=lead.metadata.get("upvotes", 0),
            url=lead.url,
        )


# ═══════════════════════════════════════════════════════════════════════════════
#  Stand-alone quick test
# ═══════════════════════════════════════════════════════════════════════════════

async def _main() -> None:
    """Quick smoke-test: run the Reddit monitor for one scan cycle."""
    from dotenv import load_dotenv

    load_dotenv()

    keywords = os.getenv(
        "MONITOR_KEYWORDS",
        "looking for a developer,need a website,need an app,who can build,freelance developer",
    ).split(",")

    monitor = RedditMonitor(keywords=keywords)

    # Run a single scan instead of the infinite loop for testing.
    logger.info("── Reddit monitor smoke test ──")
    async for raw in monitor.scan():
        lead = await monitor.extract_lead(raw)
        if lead:
            logger.info("Lead: {} | {}", lead.id, lead.matched_keywords)

    logger.info("── Done ──")


if __name__ == "__main__":
    asyncio.run(_main())
