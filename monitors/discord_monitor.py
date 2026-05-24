"""
discord_monitor.py — Discord monitor for the AI Social Listening & Outreach Pipeline.

A ``discord.py`` bot that joins configured servers, listens to specified
channels, matches messages against keywords, and pushes
:class:`~monitors.base_monitor.Lead` objects into the pipeline.

Configuration (environment variables):
    DISCORD_BOT_TOKEN       — bot token (required)
    DISCORD_CHANNEL_IDS     — comma-separated channel IDs to watch (empty = all)
    DISCORD_GUILD_IDS       — comma-separated guild/server IDs to restrict to
    DISCORD_RATE_LIMIT_DELAY — seconds between processing batches (default 1)

Quick test::

    python -m monitors.discord_monitor
"""

from __future__ import annotations

import asyncio
import os
from datetime import datetime, timezone
from typing import Any, AsyncIterator, Sequence

import discord  # type: ignore[import-untyped]
from loguru import logger

from monitors.base_monitor import BaseMonitor, Lead, LeadCallback


class DiscordMonitor(BaseMonitor):
    """Listen for keyword-matched messages on Discord servers.

    Internally runs a ``discord.Client`` that receives the ``on_message``
    event.  Matched messages are queued into an :class:`asyncio.Queue` so
    the standard :meth:`scan` → :meth:`extract_lead` → :meth:`on_match`
    flow works exactly as for the other monitors.

    Args:
        keywords: Keyword strings (or regex patterns) to match.
        bot_token: Discord bot token.  Falls back to ``DISCORD_BOT_TOKEN``.
        channel_ids: Optional allowlist of channel IDs to watch.
        guild_ids: Optional allowlist of guild (server) IDs.
        rate_limit_delay: Min seconds between message processing ticks.
        dedup_db_path: SQLite dedup path.
        webhook_url: Pipeline webhook endpoint.
        lead_callback: Async in-process callback.
    """

    def __init__(
        self,
        keywords: Sequence[str],
        bot_token: str | None = None,
        channel_ids: Sequence[int] | None = None,
        guild_ids: Sequence[int] | None = None,
        rate_limit_delay: float | None = None,
        dedup_db_path: str | None = None,
        webhook_url: str | None = None,
        lead_callback: LeadCallback | None = None,
    ) -> None:
        _delay = (
            rate_limit_delay
            if rate_limit_delay is not None
            else float(os.getenv("DISCORD_RATE_LIMIT_DELAY", "1.0"))
        )

        super().__init__(
            platform_name="discord",
            keywords=keywords,
            rate_limit_delay=_delay,
            dedup_db_path=dedup_db_path,
            webhook_url=webhook_url,
            lead_callback=lead_callback,
        )

        self.bot_token: str = bot_token or os.getenv("DISCORD_BOT_TOKEN", "")
        if not self.bot_token:
            logger.warning(
                "[discord] DISCORD_BOT_TOKEN not set — the bot will fail to connect"
            )

        # ── channel / guild allowlists ──────────────────────────────────
        self.channel_ids: set[int] = set(channel_ids or [])
        if not self.channel_ids:
            env_channels = os.getenv("DISCORD_CHANNEL_IDS", "")
            if env_channels.strip():
                self.channel_ids = {
                    int(c.strip()) for c in env_channels.split(",") if c.strip()
                }

        self.guild_ids: set[int] = set(guild_ids or [])
        if not self.guild_ids:
            env_guilds = os.getenv("DISCORD_GUILD_IDS", "")
            if env_guilds.strip():
                self.guild_ids = {
                    int(g.strip()) for g in env_guilds.split(",") if g.strip()
                }

        # ── internal message queue ──────────────────────────────────────
        self._message_queue: asyncio.Queue[discord.Message] = asyncio.Queue()

        # ── discord.py client setup ─────────────────────────────────────
        intents = discord.Intents.default()
        intents.message_content = True  # Privileged intent — must be enabled in portal
        intents.guilds = True
        intents.members = False  # Not needed for message monitoring

        self._client = discord.Client(intents=intents)

        # Register event handlers on the client.
        self._register_events()

        logger.info(
            "[discord] Monitor initialised — channel_filter={}, guild_filter={}",
            self.channel_ids or "all",
            self.guild_ids or "all",
        )

    # ── discord.py event wiring ─────────────────────────────────────────────

    def _register_events(self) -> None:
        """Attach ``on_ready`` and ``on_message`` handlers to the client."""

        @self._client.event
        async def on_ready() -> None:
            assert self._client.user is not None
            logger.info(
                "[discord] Bot connected as {} (id={})",
                self._client.user.name,
                self._client.user.id,
            )
            guilds = [g.name for g in self._client.guilds]
            logger.info("[discord] Guilds: {}", guilds)

        @self._client.event
        async def on_message(message: discord.Message) -> None:
            # Ignore messages from the bot itself.
            if message.author == self._client.user:
                return

            # Ignore DMs.
            if message.guild is None:
                return

            # Guild filter.
            if self.guild_ids and message.guild.id not in self.guild_ids:
                return

            # Channel filter.
            if self.channel_ids and message.channel.id not in self.channel_ids:
                return

            # Quick keyword pre-check before queuing.
            matched = self.matches_keywords(message.content)
            if matched:
                logger.debug(
                    "[discord] Message queued from #{} — keywords={}",
                    getattr(message.channel, "name", "?"),
                    matched,
                )
                await self._message_queue.put(message)

    # ── abstract implementations ────────────────────────────────────────────

    async def scan(self) -> AsyncIterator[Any]:
        """Yield queued Discord messages.

        The ``on_message`` handler pushes keyword-matched messages into
        ``_message_queue``; this method drains whatever is waiting.
        """
        # Drain everything currently in the queue without blocking.
        drained: list[discord.Message] = []
        while True:
            try:
                msg = self._message_queue.get_nowait()
                drained.append(msg)
            except asyncio.QueueEmpty:
                break

        # If nothing was ready, wait for at most one message (with timeout)
        # so the monitor loop doesn't spin-lock.
        if not drained:
            try:
                msg = await asyncio.wait_for(self._message_queue.get(), timeout=5.0)
                drained.append(msg)
            except asyncio.TimeoutError:
                pass

        for msg in drained:
            yield msg

    async def extract_lead(self, raw: Any) -> Lead | None:
        """Convert a ``discord.Message`` into a :class:`Lead`.

        Returns ``None`` for bot messages or empty content.
        """
        message: discord.Message = raw

        if message.author.bot:
            return None

        content = message.content.strip()
        if not content:
            return None

        # Build a jump-link URL.
        jump_url = message.jump_url

        guild_name = message.guild.name if message.guild else "DM"
        channel_name = getattr(message.channel, "name", "unknown")

        author_name = str(message.author)
        author_id = str(message.author.id)

        # Account creation date (from snowflake).
        created_at = message.author.created_at.replace(tzinfo=timezone.utc)

        return Lead(
            id=f"discord_{message.id}",
            platform="discord",
            author=author_name,
            author_url=f"https://discord.com/users/{author_id}",
            content=content,
            url=jump_url,
            timestamp=message.created_at.replace(tzinfo=timezone.utc),
            metadata={
                "guild_name": guild_name,
                "guild_id": str(message.guild.id) if message.guild else None,
                "channel_name": channel_name,
                "channel_id": str(message.channel.id),
                "author_id": author_id,
                "author_display_name": message.author.display_name,
                "account_created_at": created_at.isoformat(),
                "has_attachments": len(message.attachments) > 0,
                "attachment_count": len(message.attachments),
            },
        )

    async def on_match(self, lead: Lead) -> None:
        """Log the matched Discord lead."""
        logger.success(
            "[discord] 💬 New lead in #{channel} ({guild}) — {author} | {url}",
            channel=lead.metadata.get("channel_name", "?"),
            guild=lead.metadata.get("guild_name", "?"),
            author=lead.author,
            url=lead.url,
        )

    # ── main loop (overridden) ──────────────────────────────────────────────

    async def run(self) -> None:
        """Start the Discord bot **and** the scan → match → notify loop.

        ``discord.Client.start()`` drives event reception; we run the
        processing loop concurrently so that leads are handled as messages
        arrive.
        """
        self._running = True

        async def _process_loop() -> None:
            """Continuously drain the message queue and process leads."""
            # Wait a moment for the bot to connect.
            await asyncio.sleep(3.0)
            logger.info("[discord] Processing loop started")

            while self._running:
                await self._respect_rate_limit()

                try:
                    async for raw in self.scan():
                        if not self._running:
                            break

                        lead = await self.extract_lead(raw)
                        if lead is None:
                            continue

                        if self._is_duplicate(lead.id):
                            logger.trace("[discord] Duplicate skipped: {}", lead.id)
                            continue

                        matched = self.matches_keywords(lead.content)
                        if not matched:
                            continue

                        lead.matched_keywords = matched
                        self._mark_seen(lead.id)

                        logger.info(
                            "[discord] ✓ Lead matched — id={} keywords={} author={}",
                            lead.id,
                            matched,
                            lead.author,
                        )

                        await self.on_match(lead)
                        await self._notify_pipeline(lead)

                except Exception:
                    logger.exception("[discord] Error during scan cycle")
                    await asyncio.sleep(self.rate_limit_delay * 2)

        async def _run_bot() -> None:
            """Start the discord.py client (blocking until closed)."""
            try:
                await self._client.start(self.bot_token)
            except discord.LoginFailure:
                logger.error("[discord] Invalid bot token — cannot connect")
            except Exception:
                logger.exception("[discord] Bot crashed")
            finally:
                self._running = False

        logger.info("[discord] Monitor loop started")
        try:
            # Run bot + processing loop concurrently.
            await asyncio.gather(_run_bot(), _process_loop())
        finally:
            self._dedup.close()
            if not self._client.is_closed():
                await self._client.close()
            logger.info("[discord] Monitor loop stopped")

    def stop(self) -> None:
        """Signal the monitor and the Discord client to shut down."""
        super().stop()
        # Schedule client close on the running loop (if any).
        try:
            loop = asyncio.get_running_loop()
            loop.create_task(self._client.close())
        except RuntimeError:
            pass


# ═══════════════════════════════════════════════════════════════════════════════
#  Stand-alone quick test
# ═══════════════════════════════════════════════════════════════════════════════

async def _main() -> None:
    """Quick smoke-test: start the Discord bot and print matched leads."""
    from dotenv import load_dotenv

    load_dotenv()

    keywords = os.getenv(
        "MONITOR_KEYWORDS",
        "looking for a developer,need a website,need an app,who can build",
    ).split(",")

    token = os.getenv("DISCORD_BOT_TOKEN", "")
    if not token:
        logger.error("Set DISCORD_BOT_TOKEN in .env to run this test")
        return

    async def _print_lead(lead: Lead) -> None:
        logger.info("CALLBACK lead: {} | {}", lead.id, lead.matched_keywords)

    monitor = DiscordMonitor(keywords=keywords, lead_callback=_print_lead)

    logger.info("── Discord monitor smoke test (Ctrl+C to stop) ──")
    try:
        await monitor.run()
    except KeyboardInterrupt:
        monitor.stop()
    logger.info("── Done ──")


if __name__ == "__main__":
    asyncio.run(_main())
