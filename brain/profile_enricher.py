"""
Profile enricher — fetches publicly available data about a lead author
and compiles it into a dossier for personalised outreach.

Supports Reddit (via PRAW) and Twitter (from available metadata).
Uses ``httpx`` for async HTTP requests.
"""

from __future__ import annotations

import asyncio
import os
from datetime import datetime, timezone
from typing import Any, Optional

import httpx
from loguru import logger
from pydantic_settings import BaseSettings

from monitors.base_monitor import Lead, Platform


# ── Configuration ────────────────────────────────────────────────────────────

class EnricherSettings(BaseSettings):
    """Environment-driven enricher config."""

    reddit_client_id: str = ""
    reddit_client_secret: str = ""
    reddit_user_agent: str = "SocialListeningBot/1.0"
    reddit_username: str = ""
    reddit_password: str = ""
    twitter_bearer_token: str = ""
    enricher_timeout: int = 30  # seconds per external request

    class Config:
        env_file = ".env"
        extra = "ignore"


# ── Enricher ─────────────────────────────────────────────────────────────────

class ProfileEnricher:
    """
    Asynchronously enriches a :class:`Lead` with publicly available profile
    data and returns a *dossier* dict suitable for downstream prompt rendering.

    Enrichment is platform-aware:
    * **Reddit** — uses PRAW (run in a thread-pool) to fetch karma,
      account age, and recent post history.
    * **Twitter** — extracts bio, follower count, and recent tweets from
      available metadata or the bearer-token API.
    * **Other** — returns a minimal dossier with just the lead's own data.
    """

    def __init__(self, settings: EnricherSettings | None = None) -> None:
        self.settings = settings or EnricherSettings()
        self._http: httpx.AsyncClient | None = None
        logger.info("ProfileEnricher initialised")

    async def _get_http(self) -> httpx.AsyncClient:
        """Lazy-init a shared httpx client."""
        if self._http is None or self._http.is_closed:
            self._http = httpx.AsyncClient(
                timeout=httpx.Timeout(self.settings.enricher_timeout),
                follow_redirects=True,
            )
        return self._http

    async def close(self) -> None:
        """Close the underlying HTTP client."""
        if self._http and not self._http.is_closed:
            await self._http.aclose()

    # ── Public API ───────────────────────────────────────────────────────

    async def enrich(self, lead: Lead) -> dict[str, Any]:
        """
        Build an enriched dossier for *lead*.

        Returns a dict with keys like ``author``, ``platform``,
        ``account_age_days``, ``karma``, ``recent_posts``, ``bio``, etc.
        The exact shape depends on the platform.
        """

        base_dossier: dict[str, Any] = {
            "author": lead.author,
            "platform": lead.platform,
            "original_post_url": lead.url,
            "original_content": lead.content,
            "original_title": lead.title,
            "keyword_matched": lead.keyword_matched,
            "channel": lead.subreddit or lead.channel,
        }

        try:
            if lead.platform == Platform.REDDIT or lead.platform == "reddit":
                platform_data = await self._enrich_reddit(lead)
            elif lead.platform == Platform.TWITTER or lead.platform == "twitter":
                platform_data = await self._enrich_twitter(lead)
            else:
                platform_data = await self._enrich_generic(lead)

            base_dossier.update(platform_data)

        except Exception as exc:
            logger.warning(
                "Enrichment failed for @{author} on {platform}: {err}",
                author=lead.author,
                platform=lead.platform,
                err=exc,
            )
            base_dossier["enrichment_error"] = str(exc)

        logger.info(
            "Dossier built for @{author} — keys: {keys}",
            author=lead.author,
            keys=list(base_dossier.keys()),
        )
        return base_dossier

    # ── Reddit ───────────────────────────────────────────────────────────

    async def _enrich_reddit(self, lead: Lead) -> dict[str, Any]:
        """Fetch Reddit author profile via PRAW (blocking — offloaded to thread)."""

        settings = self.settings
        if not settings.reddit_client_id:
            logger.debug("Reddit credentials not configured, returning minimal data")
            return {"enrichment_note": "Reddit credentials not configured"}

        def _fetch_sync() -> dict[str, Any]:
            import praw  # imported here to avoid hard-dep if unused

            reddit = praw.Reddit(
                client_id=settings.reddit_client_id,
                client_secret=settings.reddit_client_secret,
                user_agent=settings.reddit_user_agent,
                username=settings.reddit_username,
                password=settings.reddit_password,
            )

            try:
                redditor = reddit.redditor(lead.author)
                # Force-load to detect suspended / deleted accounts
                _ = redditor.id
            except Exception as exc:
                logger.debug("Could not fetch Reddit user {u}: {e}", u=lead.author, e=exc)
                return {"enrichment_note": f"Reddit user fetch failed: {exc}"}

            account_created = datetime.fromtimestamp(redditor.created_utc, tz=timezone.utc)
            account_age_days = (datetime.now(timezone.utc) - account_created).days

            # Gather recent submissions & comments
            recent_posts: list[dict[str, str]] = []
            try:
                for submission in redditor.submissions.new(limit=10):
                    recent_posts.append(
                        {
                            "type": "submission",
                            "subreddit": str(submission.subreddit),
                            "title": submission.title,
                            "score": submission.score,
                            "url": f"https://reddit.com{submission.permalink}",
                        }
                    )
            except Exception:
                pass

            recent_comments: list[dict[str, str]] = []
            try:
                for comment in redditor.comments.new(limit=10):
                    recent_comments.append(
                        {
                            "type": "comment",
                            "subreddit": str(comment.subreddit),
                            "body": comment.body[:300],
                            "score": comment.score,
                        }
                    )
            except Exception:
                pass

            return {
                "link_karma": redditor.link_karma,
                "comment_karma": redditor.comment_karma,
                "account_age_days": account_age_days,
                "account_created": account_created.isoformat(),
                "is_verified": getattr(redditor, "has_verified_email", False),
                "recent_posts": recent_posts,
                "recent_comments": recent_comments,
                "active_subreddits": list(
                    {p["subreddit"] for p in recent_posts + recent_comments}
                ),
            }

        return await asyncio.to_thread(_fetch_sync)

    # ── Twitter ──────────────────────────────────────────────────────────

    async def _enrich_twitter(self, lead: Lead) -> dict[str, Any]:
        """
        Enrich a Twitter/X lead.

        If a bearer token is configured, fetches the user profile from the
        Twitter v2 API.  Otherwise, returns whatever metadata the lead already
        carries.
        """

        # Use metadata already attached to the lead (e.g. from RSS or scraper)
        enriched: dict[str, Any] = {}
        meta = lead.metadata or {}
        enriched["bio"] = meta.get("bio", "")
        enriched["followers_count"] = meta.get("followers_count", 0)
        enriched["following_count"] = meta.get("following_count", 0)
        enriched["tweet_count"] = meta.get("tweet_count", 0)

        bearer = self.settings.twitter_bearer_token
        if not bearer:
            enriched["enrichment_note"] = "No Twitter bearer token — using cached metadata only"
            return enriched

        # Attempt Twitter API v2 user lookup
        try:
            client = await self._get_http()
            resp = await client.get(
                f"https://api.twitter.com/2/users/by/username/{lead.author}",
                headers={"Authorization": f"Bearer {bearer}"},
                params={
                    "user.fields": "description,public_metrics,created_at,verified",
                },
            )
            resp.raise_for_status()
            data = resp.json().get("data", {})
            metrics = data.get("public_metrics", {})
            enriched.update(
                {
                    "bio": data.get("description", enriched.get("bio", "")),
                    "followers_count": metrics.get("followers_count", 0),
                    "following_count": metrics.get("following_count", 0),
                    "tweet_count": metrics.get("tweet_count", 0),
                    "verified": data.get("verified", False),
                    "account_created": data.get("created_at", ""),
                }
            )
        except Exception as exc:
            logger.warning("Twitter API enrichment failed: {err}", err=exc)
            enriched["enrichment_note"] = f"Twitter API error: {exc}"

        return enriched

    # ── Generic ──────────────────────────────────────────────────────────

    async def _enrich_generic(self, lead: Lead) -> dict[str, Any]:
        """Return whatever metadata is already available on the lead."""

        return {
            "enrichment_note": f"No dedicated enricher for platform '{lead.platform}'",
            "available_metadata": lead.metadata,
        }
