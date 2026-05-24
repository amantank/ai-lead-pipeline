"""
outreach.queue — SQLite-backed message queue for outreach management.

Tracks the full lifecycle of outreach messages:
  pending → approved → sending → sent → failed

Features:
  • Duplicate prevention per lead
  • Configurable rate limiting (delay between sends, daily cap)
  • Async throughout via aiosqlite
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Optional

import aiosqlite
from loguru import logger

# ── Defaults ────────────────────────────────────────────────────────
DEFAULT_DB_PATH = Path("data/outreach_queue.db")
DEFAULT_DELAY_SECONDS = 300        # 5 min between sends
DEFAULT_MAX_DAILY_MESSAGES = 20


class OutreachStatus(str, Enum):
    """Allowed statuses for outreach messages."""
    PENDING = "pending"
    APPROVED = "approved"
    SENDING = "sending"
    SENT = "sent"
    FAILED = "failed"


@dataclass
class QueuedMessage:
    """A single queued outreach message."""
    id: int
    lead_id: str
    message: str
    status: str
    error: Optional[str]
    created_at: str
    updated_at: str


@dataclass
class RateLimitConfig:
    """Rate-limiting knobs."""
    delay_seconds: int = DEFAULT_DELAY_SECONDS
    max_daily_messages: int = DEFAULT_MAX_DAILY_MESSAGES


class OutreachQueue:
    """
    SQLite-backed outreach message queue.

    Usage::

        queue = OutreachQueue()
        await queue.init()
        await queue.add_to_queue("lead-123", "Hey, we can help …")
        pending = await queue.get_pending()
    """

    def __init__(
        self,
        db_path: str | Path = DEFAULT_DB_PATH,
        rate_limit: RateLimitConfig | None = None,
    ) -> None:
        self.db_path = Path(db_path)
        self.rate_limit = rate_limit or RateLimitConfig()
        self._db: Optional[aiosqlite.Connection] = None
        self._last_send_ts: float = 0.0

    # ── lifecycle ───────────────────────────────────────────────────
    async def init(self) -> None:
        """Open the database and ensure the schema exists."""
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._db = await aiosqlite.connect(str(self.db_path))
        self._db.row_factory = aiosqlite.Row
        await self._db.execute("PRAGMA journal_mode=WAL;")
        await self._db.execute("PRAGMA foreign_keys=ON;")
        await self._create_tables()
        logger.info("OutreachQueue initialised (db={})", self.db_path)

    async def close(self) -> None:
        """Cleanly close the database connection."""
        if self._db:
            await self._db.close()
            self._db = None
            logger.info("OutreachQueue closed")

    # ── schema ──────────────────────────────────────────────────────
    async def _create_tables(self) -> None:
        assert self._db is not None
        await self._db.executescript(
            """
            CREATE TABLE IF NOT EXISTS outreach_queue (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                lead_id     TEXT    NOT NULL UNIQUE,
                message     TEXT    NOT NULL,
                status      TEXT    NOT NULL DEFAULT 'pending',
                error       TEXT,
                created_at  TEXT    NOT NULL DEFAULT (datetime('now')),
                updated_at  TEXT    NOT NULL DEFAULT (datetime('now'))
            );

            CREATE INDEX IF NOT EXISTS idx_oq_status
                ON outreach_queue(status);
            CREATE INDEX IF NOT EXISTS idx_oq_lead
                ON outreach_queue(lead_id);
            """
        )
        await self._db.commit()

    # ── public API ──────────────────────────────────────────────────
    async def add_to_queue(self, lead_id: str, message: str) -> int:
        """
        Enqueue an outreach message for *lead_id*.

        Raises ``ValueError`` if a message for this lead already exists
        (duplicate prevention).

        Returns:
            The row id of the new queue entry.
        """
        assert self._db is not None
        try:
            cursor = await self._db.execute(
                """
                INSERT INTO outreach_queue (lead_id, message, status)
                VALUES (?, ?, ?)
                """,
                (lead_id, message, OutreachStatus.PENDING.value),
            )
            await self._db.commit()
            row_id = cursor.lastrowid
            logger.info("Queued outreach for lead={} (id={})", lead_id, row_id)
            return row_id  # type: ignore[return-value]
        except aiosqlite.IntegrityError:
            raise ValueError(
                f"Outreach already queued for lead '{lead_id}' — duplicate prevented"
            )

    async def get_pending(self) -> list[QueuedMessage]:
        """Return all messages with status ``pending``."""
        return await self._fetch_by_status(OutreachStatus.PENDING)

    async def get_approved(self) -> list[QueuedMessage]:
        """Return all messages with status ``approved``."""
        return await self._fetch_by_status(OutreachStatus.APPROVED)

    async def approve(self, lead_id: str) -> None:
        """Move a lead's message from *pending* → *approved*."""
        await self._transition(lead_id, OutreachStatus.PENDING, OutreachStatus.APPROVED)
        logger.info("Approved outreach for lead={}", lead_id)

    async def mark_sending(self, lead_id: str) -> None:
        """Move a lead's message from *approved* → *sending*."""
        await self._transition(lead_id, OutreachStatus.APPROVED, OutreachStatus.SENDING)
        logger.debug("Sending outreach for lead={}", lead_id)

    async def mark_sent(self, lead_id: str) -> None:
        """Move a lead's message from *sending* → *sent*."""
        await self._transition(lead_id, OutreachStatus.SENDING, OutreachStatus.SENT)
        self._last_send_ts = time.monotonic()
        logger.info("Outreach sent for lead={}", lead_id)

    async def mark_failed(self, lead_id: str, error: str) -> None:
        """Move a lead's message to *failed* and record the error."""
        assert self._db is not None
        result = await self._db.execute(
            """
            UPDATE outreach_queue
               SET status     = ?,
                   error      = ?,
                   updated_at = datetime('now')
             WHERE lead_id = ?
               AND status IN (?, ?)
            """,
            (
                OutreachStatus.FAILED.value,
                error,
                lead_id,
                OutreachStatus.APPROVED.value,
                OutreachStatus.SENDING.value,
            ),
        )
        await self._db.commit()
        if result.rowcount == 0:
            raise ValueError(
                f"No approvable/sending message found for lead '{lead_id}'"
            )
        logger.warning("Outreach failed for lead={}: {}", lead_id, error)

    # ── rate limiting helpers ───────────────────────────────────────
    async def can_send_now(self) -> bool:
        """
        Check whether rate limits allow sending right now.

        Returns ``True`` when both:
          • enough time has elapsed since last send, AND
          • daily cap has not been reached.
        """
        elapsed = time.monotonic() - self._last_send_ts
        if elapsed < self.rate_limit.delay_seconds:
            logger.debug(
                "Rate-limited: {:.0f}s remaining",
                self.rate_limit.delay_seconds - elapsed,
            )
            return False

        sent_today = await self._count_sent_today()
        if sent_today >= self.rate_limit.max_daily_messages:
            logger.debug("Daily cap reached ({}/{})", sent_today, self.rate_limit.max_daily_messages)
            return False

        return True

    async def seconds_until_next_send(self) -> float:
        """Seconds the caller should wait before the next send is allowed."""
        elapsed = time.monotonic() - self._last_send_ts
        remaining = self.rate_limit.delay_seconds - elapsed
        return max(0.0, remaining)

    # ── introspection ───────────────────────────────────────────────
    async def get_queue_stats(self) -> dict[str, int]:
        """Return a dict of ``{status: count}`` for every status."""
        assert self._db is not None
        rows = await self._db.execute_fetchall(
            "SELECT status, COUNT(*) AS cnt FROM outreach_queue GROUP BY status"
        )
        return {row[0]: row[1] for row in rows}

    async def get_message(self, lead_id: str) -> Optional[QueuedMessage]:
        """Fetch the queue entry for a specific lead."""
        assert self._db is not None
        cursor = await self._db.execute(
            "SELECT * FROM outreach_queue WHERE lead_id = ?", (lead_id,)
        )
        row = await cursor.fetchone()
        return self._row_to_message(row) if row else None

    # ── private helpers ─────────────────────────────────────────────
    async def _transition(
        self,
        lead_id: str,
        from_status: OutreachStatus,
        to_status: OutreachStatus,
    ) -> None:
        assert self._db is not None
        result = await self._db.execute(
            """
            UPDATE outreach_queue
               SET status     = ?,
                   updated_at = datetime('now')
             WHERE lead_id = ?
               AND status  = ?
            """,
            (to_status.value, lead_id, from_status.value),
        )
        await self._db.commit()
        if result.rowcount == 0:
            raise ValueError(
                f"Cannot transition lead '{lead_id}' from "
                f"'{from_status.value}' → '{to_status.value}': "
                "no matching row"
            )

    async def _fetch_by_status(self, status: OutreachStatus) -> list[QueuedMessage]:
        assert self._db is not None
        rows = await self._db.execute_fetchall(
            "SELECT * FROM outreach_queue WHERE status = ? ORDER BY created_at",
            (status.value,),
        )
        return [self._row_to_message(r) for r in rows]

    async def _count_sent_today(self) -> int:
        assert self._db is not None
        cursor = await self._db.execute(
            """
            SELECT COUNT(*) FROM outreach_queue
             WHERE status = ?
               AND date(updated_at) = date('now')
            """,
            (OutreachStatus.SENT.value,),
        )
        row = await cursor.fetchone()
        return row[0] if row else 0

    @staticmethod
    def _row_to_message(row) -> QueuedMessage:
        return QueuedMessage(
            id=row[0],
            lead_id=row[1],
            message=row[2],
            status=row[3],
            error=row[4],
            created_at=row[5],
            updated_at=row[6],
        )
