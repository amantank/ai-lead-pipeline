"""
base_monitor.py — Abstract base class & Lead data model for platform monitors.

Provides:
    • ``Lead`` — Pydantic model representing a captured social-media lead.
    • ``BaseMonitor`` — async-ready abstract base that every platform monitor
      inherits.  It bundles deduplication (backed by SQLite), configurable rate
      limiting, regex-capable keyword matching, and a webhook / callback hook
      so the rest of the pipeline is notified the moment a new lead lands.

Usage (subclass)::

    class RedditMonitor(BaseMonitor):
        async def scan(self) -> AsyncIterator[Lead]: ...
        async def extract_lead(self, raw) -> Lead: ...
        async def on_match(self, lead: Lead) -> None: ...
"""

from __future__ import annotations

import asyncio
import os
import re
import sqlite3
import time
from abc import ABC, abstractmethod
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, AsyncIterator, Callable, Coroutine, Optional, Sequence

import httpx
from loguru import logger
from pydantic import BaseModel, Field


# ═══════════════════════════════════════════════════════════════════════════════
#  Lead data model
# ═══════════════════════════════════════════════════════════════════════════════

class Lead(BaseModel):
    """Universal lead captured from any social platform.

    Every platform monitor *must* produce instances of this model.  Down-stream
    components (qualifier, drafter, dashboard) all consume it.

    Attributes:
        id: Unique identifier — usually the platform's native post / message ID.
        platform: One of ``'reddit'``, ``'twitter'``, ``'discord'``.
        author: Username or display name of the poster.
        author_url: Link to the author's public profile (best-effort).
        content: Full text body of the post / tweet / message.
        url: Direct, deep-link URL to the post.
        timestamp: When the post was originally created (UTC).
        matched_keywords: Which of the configured keywords matched.
        metadata: Platform-specific extras (subreddit, follower count …).
        score: Lead-qualification score filled by the AI qualifier (0–100).
        status: Pipeline state — ``new → qualified → drafted → approved → sent``.
        drafted_message: Outreach message composed by the AI drafter.
    """

    id: str = Field(..., description="Platform-native unique ID")
    platform: str = Field(
        ...,
        description="Source platform: 'reddit', 'twitter', 'discord'",
    )
    author: str = Field(..., description="Author username / handle")
    author_url: str = Field(default="", description="Link to author profile")
    content: str = Field(..., description="Full text body")
    url: str = Field(..., description="Direct link to the post")
    timestamp: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc),
        description="Post creation time (UTC)",
    )
    matched_keywords: list[str] = Field(
        default_factory=list,
        description="Keywords that triggered the match",
    )
    metadata: dict[str, Any] = Field(
        default_factory=dict,
        description="Platform-specific extras (subreddit, followers …)",
    )
    score: float = Field(default=0.0, description="Qualification score 0–100")
    status: str = Field(
        default="new",
        description="Pipeline status: new | qualified | drafted | approved | sent",
    )
    drafted_message: str = Field(
        default="",
        description="AI-drafted outreach message",
    )

    model_config = {"use_enum_values": True}


# ═══════════════════════════════════════════════════════════════════════════════
#  Dedup Store (SQLite-backed set of seen IDs)
# ═══════════════════════════════════════════════════════════════════════════════

class _DedupStore:
    """Persistent deduplication backed by a single-table SQLite database.

    Thread-safe for reads/writes — SQLite serializes them automatically.
    The table stores ``(post_id TEXT PRIMARY KEY, first_seen_at TEXT)``.
    """

    def __init__(self, db_path: str | Path) -> None:
        self._db_path = Path(db_path)
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self._db_path), check_same_thread=False)
        self._conn.execute(
            "CREATE TABLE IF NOT EXISTS seen_posts "
            "(post_id TEXT PRIMARY KEY, first_seen_at TEXT)"
        )
        self._conn.commit()
        # In-memory cache so hot-path checks avoid disk I/O.
        self._cache: set[str] = set(
            row[0] for row in self._conn.execute("SELECT post_id FROM seen_posts")
        )
        logger.debug(
            "DedupStore loaded {} existing IDs from {}", len(self._cache), self._db_path
        )

    def __contains__(self, post_id: str) -> bool:
        return post_id in self._cache

    def add(self, post_id: str) -> None:
        """Mark *post_id* as seen (idempotent)."""
        if post_id in self._cache:
            return
        self._cache.add(post_id)
        try:
            self._conn.execute(
                "INSERT OR IGNORE INTO seen_posts (post_id, first_seen_at) VALUES (?, ?)",
                (post_id, datetime.now(timezone.utc).isoformat()),
            )
            self._conn.commit()
        except sqlite3.Error:
            logger.exception("Failed to persist post_id={} to dedup DB", post_id)

    def close(self) -> None:
        """Close the underlying SQLite connection."""
        try:
            self._conn.close()
        except Exception:
            pass


# ═══════════════════════════════════════════════════════════════════════════════
#  Abstract Base Monitor
# ═══════════════════════════════════════════════════════════════════════════════

# Type alias for the webhook / callback that downstream components register.
LeadCallback = Callable[[Lead], Coroutine[Any, Any, None]]


class BaseMonitor(ABC):
    """Abstract base class for all platform monitors.

    Subclasses **must** implement:
        * :meth:`scan`         — yield raw items from the platform.
        * :meth:`extract_lead` — convert a raw item into a :class:`Lead`.
        * :meth:`on_match`     — react to a freshly matched lead (logging, etc.).

    Built-in features (inherited by every monitor):
        * **Deduplication** — SQLite-backed set of seen post IDs.
        * **Rate limiting** — configurable minimum delay between API calls.
        * **Keyword matching** — plain-string or regex-based, case-insensitive.
        * **Webhook callback** — push new leads to the pipeline in real time.
        * **Graceful shutdown** — cooperative ``_running`` flag checked each loop.

    Args:
        platform_name: Human-readable name (``'reddit'``, ``'twitter'`` …).
        keywords: Strings or regex patterns to match against post text.
        rate_limit_delay: Minimum seconds to wait between scan iterations.
        dedup_db_path: Path to the SQLite dedup database (default: ``data/dedup_{platform}.db``).
        webhook_url: Optional HTTP endpoint to POST new leads to.
        lead_callback: Optional async callable invoked with each new lead.
    """

    def __init__(
        self,
        platform_name: str,
        keywords: Sequence[str],
        rate_limit_delay: float = 2.0,
        dedup_db_path: str | Path | None = None,
        webhook_url: str | None = None,
        lead_callback: LeadCallback | None = None,
    ) -> None:
        self.platform_name = platform_name
        self.keywords = list(keywords)
        self.rate_limit_delay = rate_limit_delay
        self.webhook_url = webhook_url or os.getenv("PIPELINE_WEBHOOK_URL")
        self.lead_callback = lead_callback
        self._running = False

        # Compile keyword patterns once (case-insensitive).
        self._keyword_patterns: list[tuple[str, re.Pattern[str]]] = [
            (kw, re.compile(re.escape(kw) if not self._is_regex(kw) else kw, re.IGNORECASE))
            for kw in self.keywords
        ]

        # Dedup store
        if dedup_db_path is None:
            dedup_db_path = Path("data") / f"dedup_{platform_name}.db"
        self._dedup = _DedupStore(dedup_db_path)

        # Timestamp for rate-limit tracking
        self._last_scan_ts: float = 0.0

        logger.info(
            "[{}] Monitor initialised — {} keywords, rate_limit={:.1f}s",
            self.platform_name,
            len(self.keywords),
            self.rate_limit_delay,
        )

    # ── helpers ──────────────────────────────────────────────────────────────

    @staticmethod
    def _is_regex(pattern: str) -> bool:
        """Heuristic: treat the keyword as a regex if it contains regex meta-characters."""
        return bool(re.search(r"[\\()|+*?\[\]{}^$]", pattern))

    # ── keyword matching ────────────────────────────────────────────────────

    def matches_keywords(self, text: str, keywords: list[str] | None = None) -> list[str]:
        """Return the subset of *keywords* that match anywhere in *text*.

        If *keywords* is ``None``, the monitor's own keyword list is used.
        Matching is case-insensitive; keywords containing regex meta-characters
        are treated as regular expressions.

        Args:
            text: The text to search (post body, title, tweet …).
            keywords: Override keyword list.  Defaults to ``self.keywords``.

        Returns:
            A (possibly empty) list of matched keyword strings.
        """
        if not text:
            return []

        if keywords is not None:
            # Build ad-hoc patterns for the supplied list
            patterns = [
                (kw, re.compile(re.escape(kw) if not self._is_regex(kw) else kw, re.IGNORECASE))
                for kw in keywords
            ]
        else:
            patterns = self._keyword_patterns

        matched: list[str] = []
        for kw, pat in patterns:
            if pat.search(text):
                matched.append(kw)
        return matched

    # ── deduplication ───────────────────────────────────────────────────────

    def _is_duplicate(self, post_id: str) -> bool:
        """Return ``True`` if *post_id* has already been processed."""
        return post_id in self._dedup

    def _mark_seen(self, post_id: str) -> None:
        """Record *post_id* in the persistent dedup store."""
        self._dedup.add(post_id)

    # ── rate limiting ───────────────────────────────────────────────────────

    async def _respect_rate_limit(self) -> None:
        """Sleep if needed so that we don't exceed the configured rate limit."""
        elapsed = time.monotonic() - self._last_scan_ts
        remaining = self.rate_limit_delay - elapsed
        if remaining > 0:
            logger.trace("[{}] Rate-limit sleep {:.2f}s", self.platform_name, remaining)
            await asyncio.sleep(remaining)
        self._last_scan_ts = time.monotonic()

    # ── webhook / callback notification ─────────────────────────────────────

    async def _notify_pipeline(self, lead: Lead) -> None:
        """Push *lead* to the pipeline via webhook POST and/or callback.

        Both mechanisms are fire-and-forget; failures are logged but never
        interrupt the monitor loop.
        """
        # 1. Async callback (e.g., in-process pipeline handler)
        if self.lead_callback:
            try:
                await self.lead_callback(lead)
            except Exception:
                logger.exception(
                    "[{}] lead_callback failed for lead={}", self.platform_name, lead.id
                )

        # 2. HTTP webhook
        if self.webhook_url:
            try:
                async with httpx.AsyncClient(timeout=10.0) as client:
                    resp = await client.post(
                        self.webhook_url,
                        json=lead.model_dump(mode="json"),
                    )
                    resp.raise_for_status()
                    logger.debug(
                        "[{}] Webhook POST {} → {}", self.platform_name, self.webhook_url, resp.status_code
                    )
            except httpx.HTTPError:
                logger.exception(
                    "[{}] Webhook POST to {} failed", self.platform_name, self.webhook_url
                )

    # ── abstract interface ──────────────────────────────────────────────────

    @abstractmethod
    async def scan(self) -> AsyncIterator[Any]:
        """Yield raw items from the platform (submissions, tweets, messages …).

        The monitor loop calls this repeatedly.  Implementations should
        yield one raw object per post/tweet/message.

        Yields:
            Platform-specific raw objects (e.g., PRAW ``Submission``).
        """
        ...  # pragma: no cover
        # Make the type-checker happy — this *is* an async generator.
        if False:
            yield  # noqa: F841

    @abstractmethod
    async def extract_lead(self, raw: Any) -> Lead | None:
        """Convert a raw platform object into a :class:`Lead`.

        Return ``None`` to silently skip the item (e.g., below upvote
        threshold).

        Args:
            raw: The platform-specific raw object yielded by :meth:`scan`.

        Returns:
            A populated :class:`Lead` or ``None``.
        """
        ...  # pragma: no cover

    @abstractmethod
    async def on_match(self, lead: Lead) -> None:
        """Hook called right after a lead is matched and deduplicated.

        Subclasses can use this for platform-specific bookkeeping, extra
        logging, or enrichment.

        Args:
            lead: The freshly created lead.
        """
        ...  # pragma: no cover

    # ── main loop ───────────────────────────────────────────────────────────

    async def run(self) -> None:
        """Start the monitor's infinite scan → match → notify loop.

        Call :meth:`stop` (or cancel the task) to break out gracefully.
        """
        self._running = True
        logger.info("[{}] Monitor loop started", self.platform_name)

        try:
            while self._running:
                await self._respect_rate_limit()

                try:
                    async for raw in self.scan():
                        if not self._running:
                            break

                        lead = await self.extract_lead(raw)
                        if lead is None:
                            continue

                        # Dedup
                        if self._is_duplicate(lead.id):
                            logger.trace("[{}] Duplicate skipped: {}", self.platform_name, lead.id)
                            continue

                        # Keyword match
                        matched = self.matches_keywords(lead.content)
                        if not matched:
                            continue

                        lead.matched_keywords = matched
                        self._mark_seen(lead.id)

                        logger.info(
                            "[{}] ✓ Lead matched — id={} keywords={} author={}",
                            self.platform_name,
                            lead.id,
                            matched,
                            lead.author,
                        )

                        await self.on_match(lead)
                        await self._notify_pipeline(lead)

                except Exception:
                    logger.exception("[{}] Error during scan cycle", self.platform_name)
                    # Back off briefly on unexpected errors to avoid hot loops.
                    await asyncio.sleep(self.rate_limit_delay * 2)

        finally:
            self._dedup.close()
            logger.info("[{}] Monitor loop stopped", self.platform_name)

    def stop(self) -> None:
        """Signal the monitor to shut down gracefully after the current cycle."""
        logger.info("[{}] Stop requested", self.platform_name)
        self._running = False
