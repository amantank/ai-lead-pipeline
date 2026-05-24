import asyncio
import httpx
from datetime import datetime, timezone
from typing import Any, AsyncIterator, Sequence
from loguru import logger

from monitors.base_monitor import BaseMonitor, Lead, LeadCallback

class HackerNewsMonitor(BaseMonitor):
    """Monitor Hacker News 'Ask HN' or recent stories for keywords without needing API keys."""
    
    def __init__(
        self,
        keywords: Sequence[str],
        poll_interval: float = 30.0,
        rate_limit_delay: float = 1.0,
        dedup_db_path: str | None = None,
        webhook_url: str | None = None,
        lead_callback: LeadCallback | None = None,
    ) -> None:
        super().__init__(
            platform_name="hackernews",
            keywords=keywords,
            rate_limit_delay=rate_limit_delay,
            dedup_db_path=dedup_db_path,
            webhook_url=webhook_url,
            lead_callback=lead_callback,
        )
        self.poll_interval = poll_interval
        self._seen_items = set()

    async def scan(self) -> AsyncIterator[Any]:
        # HN Algolia API allows searching recent posts without an API key!
        for keyword in self.keywords:
            url = f"https://hn.algolia.com/api/v1/search_by_date?query={keyword}&tags=story"
            try:
                async with httpx.AsyncClient(timeout=10.0) as client:
                    resp = await client.get(url)
                    resp.raise_for_status()
                    data = resp.json()
                    
                    for item in data.get("hits", []):
                        item_id = str(item.get("objectID"))
                        if item_id not in self._seen_items:
                            self._seen_items.add(item_id)
                            yield item
            except Exception as exc:
                logger.error("[hackernews] API search failed for {}: {}", keyword, exc)
            
            await asyncio.sleep(1.0)

    async def extract_lead(self, raw: Any) -> Lead | None:
        item: dict[str, Any] = raw
        
        content = item.get("story_text") or item.get("title") or ""
        if not content:
            return None
            
        author = item.get("author", "unknown")
        item_id = str(item.get("objectID"))
        url = f"https://news.ycombinator.com/item?id={item_id}"
        
        try:
            ts = datetime.fromisoformat(item.get("created_at", "").replace("Z", "+00:00"))
        except:
            ts = datetime.now(timezone.utc)

        return Lead(
            id=f"hn_{item_id}",
            platform="hackernews",
            author=author,
            author_url=f"https://news.ycombinator.com/user?id={author}",
            content=content,
            url=url,
            timestamp=ts,
            metadata={"title": item.get("title", "")}
        )

    async def on_match(self, lead: Lead) -> None:
        logger.success("[hackernews] 🚀 New HN lead — {} | {}", lead.author, lead.url)

    async def run(self) -> None:
        self._running = True
        logger.info("[hackernews] Monitor loop started (poll every {}s)", self.poll_interval)
        try:
            while self._running:
                try:
                    async for raw in self.scan():
                        if not self._running: break
                        lead = await self.extract_lead(raw)
                        if not lead or self._is_duplicate(lead.id): continue
                        
                        # We skip strict `matches_keywords` here because Algolia already did a fuzzy 
                        # search for the keywords, and strict substring matching fails on multi-word phrases.
                        lead.matched_keywords = self.keywords
                        self._mark_seen(lead.id)
                        await self.on_match(lead)
                        await self._notify_pipeline(lead)
                except Exception as exc:
                    logger.exception("[hackernews] Error during scan cycle: {}", exc)
                
                await asyncio.sleep(self.poll_interval)
        finally:
            self._dedup.close()
            logger.info("[hackernews] Monitor loop stopped")
