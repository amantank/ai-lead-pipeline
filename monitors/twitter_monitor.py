"""
twitter_monitor.py — Twitter/X monitor via RSS (Nitter) for the AI Social
Listening & Outreach Pipeline.

**No API key required.**  This monitor polls public RSS feeds from Nitter
instances for keyword-based search results.  If the RSS route fails it
falls back to a lightweight ``httpx``-based HTML scrape of the Nitter
search page.

Configuration (environment variables):
    NITTER_INSTANCES        — comma-separated base URLs (default: a curated list)
    TWITTER_KEYWORDS        — comma-separated search terms (overridden by constructor)
    TWITTER_POLL_INTERVAL   — seconds between polls (default 60)
    TWITTER_RATE_LIMIT_DELAY — seconds between individual requests (default 5)

Quick test::

    python -m monitors.twitter_monitor
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import re
from datetime import datetime, timezone
from typing import Any, AsyncIterator, Sequence
from urllib.parse import quote_plus

import feedparser  # type: ignore[import-untyped]
import httpx
from bs4 import BeautifulSoup  # type: ignore[import-untyped]
from loguru import logger

from monitors.base_monitor import BaseMonitor, Lead, LeadCallback


# ── Nitter instance pool ────────────────────────────────────────────────────
# Nitter is decentralised; instances come and go.  We rotate through them.
_DEFAULT_NITTER_INSTANCES: list[str] = [
    "https://nitter.privacydev.net",
    "https://nitter.poast.org",
    "https://nitter.woodland.cafe",
]


def _get_nitter_instances() -> list[str]:
    """Return the configured (or default) list of Nitter base URLs."""
    env = os.getenv("NITTER_INSTANCES", "")
    if env.strip():
        return [u.strip().rstrip("/") for u in env.split(",") if u.strip()]
    return _DEFAULT_NITTER_INSTANCES


class TwitterMonitor(BaseMonitor):
    """Monitor Twitter/X for keyword mentions via RSS (Nitter).

    The monitor iterates over Nitter instances and, for each keyword, fetches
    the search RSS feed.  When a feed is unavailable it falls back to scraping
    the search HTML page with ``httpx`` + ``BeautifulSoup``.

    Args:
        keywords: Search terms (or regex patterns).
        poll_interval: Seconds to sleep between full poll rounds.
        nitter_instances: Base URLs of Nitter mirrors.
        rate_limit_delay: Seconds between individual HTTP requests.
        dedup_db_path: SQLite dedup path.
        webhook_url: Pipeline webhook endpoint.
        lead_callback: Async in-process callback.
    """

    def __init__(
        self,
        keywords: Sequence[str],
        poll_interval: float | None = None,
        nitter_instances: Sequence[str] | None = None,
        rate_limit_delay: float | None = None,
        dedup_db_path: str | None = None,
        webhook_url: str | None = None,
        lead_callback: LeadCallback | None = None,
    ) -> None:
        _delay = (
            rate_limit_delay
            if rate_limit_delay is not None
            else float(os.getenv("TWITTER_RATE_LIMIT_DELAY", "5.0"))
        )

        super().__init__(
            platform_name="twitter",
            keywords=keywords,
            rate_limit_delay=_delay,
            dedup_db_path=dedup_db_path,
            webhook_url=webhook_url,
            lead_callback=lead_callback,
        )

        self.poll_interval: float = (
            poll_interval
            if poll_interval is not None
            else float(os.getenv("TWITTER_POLL_INTERVAL", "60"))
        )
        self.nitter_instances: list[str] = (
            list(nitter_instances) if nitter_instances else _get_nitter_instances()
        )
        self._instance_idx = 0  # round-robin pointer

        logger.info(
            "[twitter] Monitoring via {} Nitter instance(s), poll every {}s",
            len(self.nitter_instances),
            self.poll_interval,
        )

    # ── helpers ─────────────────────────────────────────────────────────────

    def _next_instance(self) -> str:
        """Return the next Nitter instance URL (round-robin)."""
        url = self.nitter_instances[self._instance_idx % len(self.nitter_instances)]
        self._instance_idx += 1
        return url

    @staticmethod
    def _make_id(url: str) -> str:
        """Deterministic ID from a tweet URL for dedup."""
        return f"twitter_{hashlib.sha256(url.encode()).hexdigest()[:16]}"

    @staticmethod
    def _parse_nitter_date(date_str: str) -> datetime:
        """Best-effort parse of dates found in Nitter feeds / HTML."""
        for fmt in (
            "%a, %d %b %Y %H:%M:%S %z",
            "%a, %d %b %Y %H:%M:%S GMT",
            "%Y-%m-%dT%H:%M:%S%z",
            "%b %d, %Y · %I:%M %p %Z",
        ):
            try:
                return datetime.strptime(date_str.strip(), fmt).astimezone(timezone.utc)
            except ValueError:
                continue
        return datetime.now(timezone.utc)

    # ── RSS feed fetcher ────────────────────────────────────────────────────

    async def _fetch_rss(self, keyword: str) -> list[dict[str, Any]]:
        """Fetch search results for *keyword* from a Nitter RSS feed.

        Returns a list of dicts with keys ``title``, ``link``, ``author``,
        ``published``, and ``summary``.
        """
        instance = self._next_instance()
        rss_url = f"{instance}/search/rss?f=tweets&q={quote_plus(keyword)}"
        results: list[dict[str, Any]] = []

        try:
            async with httpx.AsyncClient(
                timeout=15.0,
                follow_redirects=True,
                headers={"User-Agent": "Mozilla/5.0 (SocialListeningBot/1.0)"},
            ) as client:
                resp = await client.get(rss_url)
                resp.raise_for_status()

            feed = feedparser.parse(resp.text)

            for entry in feed.entries:
                results.append({
                    "title": getattr(entry, "title", ""),
                    "link": getattr(entry, "link", ""),
                    "author": getattr(entry, "author", getattr(entry, "dc_creator", "unknown")),
                    "published": getattr(entry, "published", ""),
                    "summary": getattr(entry, "summary", getattr(entry, "description", "")),
                    "source": "rss",
                })

            logger.debug(
                "[twitter] RSS {} returned {} items for '{}'",
                instance,
                len(results),
                keyword,
            )

        except (httpx.HTTPError, Exception) as exc:
            logger.warning(
                "[twitter] RSS failed on {} for '{}': {} — falling back to HTML scrape",
                instance,
                keyword,
                exc,
            )
            results = await self._fallback_scrape(keyword)

        return results

    # ── HTML scrape fallback ────────────────────────────────────────────────

    async def _fallback_scrape(self, keyword: str) -> list[dict[str, Any]]:
        """Scrape Nitter search HTML as a fallback when RSS is unavailable.

        Returns the same dict shape as :meth:`_fetch_rss`.
        """
        instance = self._next_instance()
        search_url = f"{instance}/search?f=tweets&q={quote_plus(keyword)}"
        results: list[dict[str, Any]] = []

        try:
            async with httpx.AsyncClient(
                timeout=15.0,
                follow_redirects=True,
                headers={"User-Agent": "Mozilla/5.0 (SocialListeningBot/1.0)"},
            ) as client:
                resp = await client.get(search_url)
                resp.raise_for_status()

            soup = BeautifulSoup(resp.text, "html.parser")
            tweet_divs = soup.select(".timeline-item")

            for div in tweet_divs:
                # Author handle
                author_tag = div.select_one(".username")
                author = author_tag.get_text(strip=True) if author_tag else "unknown"

                # Tweet content
                content_tag = div.select_one(".tweet-content")
                content = content_tag.get_text(strip=True) if content_tag else ""

                # Link
                link_tag = div.select_one(".tweet-link")
                link = ""
                if link_tag and link_tag.get("href"):
                    link = f"{instance}{link_tag['href']}"

                # Timestamp
                time_tag = div.select_one(".tweet-date a")
                published = ""
                if time_tag:
                    published = time_tag.get("title", "")

                results.append({
                    "title": content[:120],
                    "link": link,
                    "author": author,
                    "published": published,
                    "summary": content,
                    "source": "scrape",
                })

            logger.debug(
                "[twitter] HTML scrape {} returned {} items for '{}'",
                instance,
                len(results),
                keyword,
            )

        except (httpx.HTTPError, Exception) as exc:
            logger.error(
                "[twitter] HTML scrape also failed on {} for '{}': {}",
                instance,
                keyword,
                exc,
            )

        return results

    # ── abstract implementations ────────────────────────────────────────────

    async def scan(self) -> AsyncIterator[Any]:
        """Poll Nitter for each keyword and yield raw result dicts."""
        for keyword in self.keywords:
            items = await self._fetch_rss(keyword)
            for item in items:
                yield item

            # Small courtesy delay between keywords.
            await asyncio.sleep(1.0)

    async def extract_lead(self, raw: Any) -> Lead | None:
        """Convert a raw search-result dict into a :class:`Lead`.

        Returns ``None`` if essential fields are missing.
        """
        item: dict[str, Any] = raw

        link: str = item.get("link", "")
        if not link:
            return None

        content = item.get("summary", "") or item.get("title", "")
        if not content:
            return None

        author_raw: str = item.get("author", "unknown")
        # Strip leading '@' that Nitter sometimes includes.
        author = author_raw.lstrip("@").strip()

        # Convert Nitter link to real twitter.com link (best-effort).
        real_url = link
        for inst in self.nitter_instances:
            if link.startswith(inst):
                real_url = link.replace(inst, "https://x.com", 1)
                break

        # Parse timestamp
        ts = self._parse_nitter_date(item.get("published", ""))

        # Remove HTML tags from content (feeds sometimes include them).
        clean_content = re.sub(r"<[^>]+>", "", content).strip()

        lead_id = self._make_id(real_url)

        return Lead(
            id=lead_id,
            platform="twitter",
            author=author,
            author_url=f"https://x.com/{author}" if author != "unknown" else "",
            content=clean_content,
            url=real_url,
            timestamp=ts,
            metadata={
                "nitter_link": link,
                "source_method": item.get("source", "rss"),
                "title": item.get("title", ""),
            },
        )

    async def on_match(self, lead: Lead) -> None:
        """Log the matched Twitter/X lead."""
        logger.success(
            "[twitter] 🐦 New lead — @{author} | {url}",
            author=lead.author,
            url=lead.url,
        )

    # ── override run() to add poll_interval sleep ───────────────────────────

    async def run(self) -> None:
        """Run the Twitter monitor with a configurable poll interval.

        Overrides the base ``run()`` to add a longer sleep between full poll
        rounds (each round checks every keyword across RSS + fallback).
        """
        self._running = True
        logger.info("[twitter] Monitor loop started (poll every {}s)", self.poll_interval)

        try:
            while self._running:
                try:
                    async for raw in self.scan():
                        if not self._running:
                            break

                        lead = await self.extract_lead(raw)
                        if lead is None:
                            continue

                        if self._is_duplicate(lead.id):
                            continue

                        matched = self.matches_keywords(lead.content)
                        if not matched:
                            continue

                        lead.matched_keywords = matched
                        self._mark_seen(lead.id)

                        logger.info(
                            "[twitter] ✓ Lead matched — id={} keywords={} author={}",
                            lead.id,
                            matched,
                            lead.author,
                        )

                        await self.on_match(lead)
                        await self._notify_pipeline(lead)

                except Exception:
                    logger.exception("[twitter] Error during scan cycle")

                # Wait before next full poll round.
                logger.debug("[twitter] Sleeping {}s until next poll", self.poll_interval)
                await asyncio.sleep(self.poll_interval)

        finally:
            self._dedup.close()
            logger.info("[twitter] Monitor loop stopped")


# ═══════════════════════════════════════════════════════════════════════════════
#  Stand-alone quick test
# ═══════════════════════════════════════════════════════════════════════════════

async def _main() -> None:
    """Quick smoke-test: run one poll cycle of the Twitter monitor."""
    from dotenv import load_dotenv

    load_dotenv()

    keywords = os.getenv(
        "MONITOR_KEYWORDS",
        "looking for a developer,need a website,need an app",
    ).split(",")

    monitor = TwitterMonitor(keywords=keywords, poll_interval=30)

    logger.info("── Twitter monitor smoke test ──")
    async for raw in monitor.scan():
        lead = await monitor.extract_lead(raw)
        if lead:
            logger.info("Lead: {} | @{} | {}", lead.id, lead.author, lead.url)

    logger.info("── Done ──")


if __name__ == "__main__":
    asyncio.run(_main())
