"""
outreach.reply_poster — Direct platform reply system.

Posts value-first replies to social-media threads:
  • Reddit via PRAW (asyncpraw not required — wraps sync calls in executor)
  • Extensible to other platforms

Every reply leads with genuinely helpful content before any
product mention or pitch, to maximise acceptance and avoid
spam-flag heuristics.
"""

from __future__ import annotations

import asyncio
import os
import time
from dataclasses import dataclass, field
from typing import Optional

from loguru import logger

try:
    import praw  # type: ignore[import-untyped]
except ImportError:
    praw = None  # type: ignore[assignment]


# ── Configuration ───────────────────────────────────────────────────
@dataclass
class ReplyConfig:
    """Rate-limiting & safety knobs for platform replies."""
    min_delay_seconds: float = 120.0     # ≥ 2 min between replies
    max_daily_replies: int = 10          # per platform
    value_first: bool = True             # enforce value-first formatting


@dataclass
class RedditCredentials:
    """Reddit API credentials — populated from env vars."""
    client_id: str = ""
    client_secret: str = ""
    user_agent: str = ""
    username: str = ""
    password: str = ""

    @classmethod
    def from_env(cls) -> "RedditCredentials":
        return cls(
            client_id=os.getenv("REDDIT_CLIENT_ID", ""),
            client_secret=os.getenv("REDDIT_CLIENT_SECRET", ""),
            user_agent=os.getenv(
                "REDDIT_USER_AGENT",
                "SocialListeningBot/1.0",
            ),
            username=os.getenv("REDDIT_USERNAME", ""),
            password=os.getenv("REDDIT_PASSWORD", ""),
        )


# ── Reply Poster ────────────────────────────────────────────────────
class ReplyPoster:
    """
    Posts replies on social platforms with built-in rate limiting.

    Usage::

        poster = ReplyPoster()
        ok = await poster.reply_reddit(
            post_id="abc123",
            message="Great question! Here's how I'd approach this …",
        )
    """

    def __init__(
        self,
        config: ReplyConfig | None = None,
        reddit_creds: RedditCredentials | None = None,
    ) -> None:
        self.config = config or ReplyConfig()
        self._reddit_creds = reddit_creds or RedditCredentials.from_env()
        self._reddit: Optional[object] = None   # lazy init

        # Per-platform tracking: {platform: [timestamps]}
        self._send_history: dict[str, list[float]] = {}
        self._last_send: dict[str, float] = {}

    # ── Reddit ──────────────────────────────────────────────────────
    async def reply_reddit(self, post_id: str, message: str) -> bool:
        """
        Post a reply to a Reddit submission or comment.

        Args:
            post_id: The Reddit fullname (e.g. ``t3_abc123``) or just the id.
            message: Markdown-formatted reply body.

        Returns:
            ``True`` if the reply was posted successfully.
        """
        if not self._can_send("reddit"):
            logger.warning("Rate-limited on Reddit — skipping reply to {}", post_id)
            return False

        if self.config.value_first and not self._validate_value_first(message):
            logger.warning(
                "Message doesn't follow value-first approach — "
                "ensure helpful content precedes any pitch"
            )

        reddit = self._get_reddit_client()
        if reddit is None:
            logger.error("Reddit client unavailable — check credentials")
            return False

        try:
            # Run synchronous PRAW call in thread executor
            loop = asyncio.get_running_loop()
            await loop.run_in_executor(
                None,
                self._post_reddit_reply,
                reddit,
                post_id,
                message,
            )
            self._record_send("reddit")
            logger.info("Reddit reply posted to {}", post_id)
            return True

        except Exception as exc:
            logger.error("Failed to post Reddit reply to {}: {}", post_id, exc)
            return False

    # ── Extensibility stubs ─────────────────────────────────────────
    async def reply_discord(self, channel_id: str, message: str) -> bool:
        """Post a reply in a Discord channel (stub — implement with discord.py)."""
        logger.warning("Discord reply_poster not yet implemented")
        return False

    async def reply_twitter(self, tweet_id: str, message: str) -> bool:
        """Post a reply to a tweet (stub — implement when API available)."""
        logger.warning("Twitter reply_poster not yet implemented")
        return False

    # ── Private helpers ─────────────────────────────────────────────
    def _get_reddit_client(self):
        """Lazily initialise the PRAW Reddit client."""
        if praw is None:
            logger.error("praw is not installed — `pip install praw`")
            return None

        if self._reddit is not None:
            return self._reddit

        creds = self._reddit_creds
        if not creds.client_id or not creds.client_secret:
            logger.error("Reddit credentials not configured")
            return None

        try:
            self._reddit = praw.Reddit(
                client_id=creds.client_id,
                client_secret=creds.client_secret,
                user_agent=creds.user_agent,
                username=creds.username,
                password=creds.password,
            )
            logger.info("Reddit client initialised as /u/{}", creds.username)
            return self._reddit
        except Exception as exc:
            logger.error("Failed to create Reddit client: {}", exc)
            return None

    @staticmethod
    def _post_reddit_reply(reddit, post_id: str, message: str) -> None:
        """Synchronous helper — called inside ``run_in_executor``."""
        # Normalise ID: accept bare id or fullname
        if post_id.startswith("t1_"):
            # It's a comment
            comment = reddit.comment(post_id[3:])
            comment.reply(message)
        elif post_id.startswith("t3_"):
            submission = reddit.submission(post_id[3:])
            submission.reply(message)
        else:
            # Assume it's a submission id without prefix
            submission = reddit.submission(post_id)
            submission.reply(message)

    # ── Rate limiting ───────────────────────────────────────────────
    def _can_send(self, platform: str) -> bool:
        """Check delay + daily cap for *platform*."""
        now = time.monotonic()

        # Enforce minimum delay
        last = self._last_send.get(platform, 0.0)
        if now - last < self.config.min_delay_seconds:
            return False

        # Enforce daily cap
        today_count = self._count_today(platform)
        if today_count >= self.config.max_daily_replies:
            return False

        return True

    def _record_send(self, platform: str) -> None:
        now = time.monotonic()
        self._last_send[platform] = now
        self._send_history.setdefault(platform, []).append(time.time())

    def _count_today(self, platform: str) -> int:
        """Count sends in the current UTC day."""
        import datetime as _dt

        today_start = _dt.datetime.utcnow().replace(
            hour=0, minute=0, second=0, microsecond=0,
        ).timestamp()
        history = self._send_history.get(platform, [])
        return sum(1 for ts in history if ts >= today_start)

    @staticmethod
    def _validate_value_first(message: str) -> bool:
        """
        Heuristic: the first ~60 % of the message should be helpful
        content (no links / pitch keywords).  This is a soft check.
        """
        pitch_keywords = {
            "check out", "sign up", "our product", "our tool",
            "try it", "get started", "promo", "discount",
            "http://", "https://",
        }
        # Split at rough midpoint
        midpoint = len(message) // 2
        first_half = message[:midpoint].lower()
        pitch_in_first_half = any(kw in first_half for kw in pitch_keywords)
        return not pitch_in_first_half
