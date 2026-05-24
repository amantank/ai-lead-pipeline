"""
dashboard.api.server — FastAPI backend for the AI Social Listening Pipeline.

This is the **main entry point** (``uvicorn dashboard.api.server:app``).
It wires together monitors/, brain/, and outreach/ packages and exposes:

  • REST API for leads, keywords, config, and pipeline control
  • WebSocket endpoint for real-time lead notifications
  • Static file serving for the dashboard UI
  • Background pipeline orchestration (monitor → qualify → enrich → draft)
"""

from __future__ import annotations

import asyncio
import json
import os
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, date, timedelta
from pathlib import Path
from typing import Any, AsyncGenerator, Optional

import aiosqlite
from fastapi import (
    FastAPI,
    HTTPException,
    Query,
    WebSocket,
    WebSocketDisconnect,
    BackgroundTasks,
)
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from loguru import logger
from pydantic import BaseModel, Field

# ── Project-root resolution ─────────────────────────────────────────
# Resolve project root: 3 levels up from dashboard/api/server.py
PROJECT_ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = Path(os.getenv("DATABASE_PATH", str(PROJECT_ROOT / "data" / "leads.db"))).parent
DB_PATH = Path(os.getenv("DATABASE_PATH", str(PROJECT_ROOT / "data" / "leads.db")))
STATIC_DIR = PROJECT_ROOT / "dashboard" / "static"
INDEX_HTML = STATIC_DIR / "index.html"


# ═══════════════════════════════════════════════════════════════════
#  Pydantic Schemas
# ═══════════════════════════════════════════════════════════════════

class LeadOut(BaseModel):
    """Schema returned for a single lead."""
    id: str
    platform: str
    source_url: str = ""
    author: str = ""
    title: str = ""
    content: str = ""
    score: float = 0.0
    status: str = "new"               # new | qualified | approved | rejected | messaged
    drafted_message: str = ""
    created_at: str = ""
    updated_at: str = ""


class LeadUpdate(BaseModel):
    """Payload for ``PATCH /api/leads/{id}``."""
    status: Optional[str] = None
    drafted_message: Optional[str] = None


class KeywordIn(BaseModel):
    """Payload for ``POST /api/keywords``."""
    keyword: str
    platform: str = "all"             # reddit | twitter | discord | all


class KeywordOut(BaseModel):
    id: str
    keyword: str
    platform: str
    created_at: str = ""


class PipelineConfigIn(BaseModel):
    """Payload for ``PUT /api/config``."""
    lead_score_threshold: Optional[int] = None
    outreach_delay_seconds: Optional[int] = None
    max_daily_messages: Optional[int] = None
    require_approval: Optional[bool] = None
    ollama_model: Optional[str] = None
    icp_description: Optional[str] = None
    tone: Optional[str] = None


class PipelineConfigOut(BaseModel):
    lead_score_threshold: int = 60
    outreach_delay_seconds: int = 300
    max_daily_messages: int = 20
    require_approval: bool = True
    ollama_model: str = "llama3.1:8b"
    icp_description: str = ""
    tone: str = "professional"


class StatsOut(BaseModel):
    total_leads: int = 0
    qualified: int = 0
    approved: int = 0
    rejected: int = 0
    messaged: int = 0
    by_platform: dict[str, int] = {}
    today: int = 0
    this_week: int = 0
    this_month: int = 0


class PipelineStatusOut(BaseModel):
    running: bool = False
    last_run: Optional[str] = None
    next_run: Optional[str] = None
    leads_found_last_run: int = 0


# ═══════════════════════════════════════════════════════════════════
#  WebSocket connection manager
# ═══════════════════════════════════════════════════════════════════

class ConnectionManager:
    """Manages active WebSocket connections for real-time lead updates."""

    def __init__(self) -> None:
        self._connections: list[WebSocket] = []

    async def connect(self, ws: WebSocket) -> None:
        await ws.accept()
        self._connections.append(ws)
        logger.info("WebSocket client connected (total={})", len(self._connections))

    def disconnect(self, ws: WebSocket) -> None:
        self._connections.remove(ws)
        logger.info("WebSocket client disconnected (total={})", len(self._connections))

    async def broadcast(self, data: dict[str, Any]) -> None:
        """Send *data* to every connected client."""
        dead: list[WebSocket] = []
        for ws in self._connections:
            try:
                await ws.send_json(data)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self._connections.remove(ws)


ws_manager = ConnectionManager()


# ═══════════════════════════════════════════════════════════════════
#  Database helpers
# ═══════════════════════════════════════════════════════════════════

async def get_db() -> aiosqlite.Connection:
    """Return the global database connection (set during lifespan)."""
    return app.state.db  # type: ignore[return-value]


async def init_database(db: aiosqlite.Connection) -> None:
    """Create all tables if they don't already exist."""
    await db.execute("PRAGMA journal_mode=WAL;")
    await db.execute("PRAGMA foreign_keys=ON;")
    await db.executescript(
        """
        CREATE TABLE IF NOT EXISTS leads (
            id              TEXT PRIMARY KEY,
            platform        TEXT NOT NULL DEFAULT '',
            source_url      TEXT NOT NULL DEFAULT '',
            author          TEXT NOT NULL DEFAULT '',
            title           TEXT NOT NULL DEFAULT '',
            content         TEXT NOT NULL DEFAULT '',
            score           REAL NOT NULL DEFAULT 0.0,
            status          TEXT NOT NULL DEFAULT 'new',
            drafted_message TEXT NOT NULL DEFAULT '',
            created_at      TEXT NOT NULL DEFAULT (datetime('now')),
            updated_at      TEXT NOT NULL DEFAULT (datetime('now'))
        );

        CREATE INDEX IF NOT EXISTS idx_leads_status   ON leads(status);
        CREATE INDEX IF NOT EXISTS idx_leads_platform ON leads(platform);
        CREATE INDEX IF NOT EXISTS idx_leads_score    ON leads(score);

        CREATE TABLE IF NOT EXISTS keywords (
            id         TEXT PRIMARY KEY,
            keyword    TEXT NOT NULL,
            platform   TEXT NOT NULL DEFAULT 'all',
            created_at TEXT NOT NULL DEFAULT (datetime('now'))
        );

        CREATE UNIQUE INDEX IF NOT EXISTS idx_kw_unique
            ON keywords(keyword, platform);

        CREATE TABLE IF NOT EXISTS config (
            key   TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS outreach_log (
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            lead_id    TEXT    NOT NULL,
            channel    TEXT    NOT NULL DEFAULT 'email',
            status     TEXT    NOT NULL DEFAULT 'pending',
            error      TEXT,
            sent_at    TEXT,
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            FOREIGN KEY (lead_id) REFERENCES leads(id)
        );

        CREATE INDEX IF NOT EXISTS idx_ol_lead ON outreach_log(lead_id);
        """
    )
    await db.commit()
    logger.info("Database tables initialised at {}", DB_PATH)

    # Seed default config values if missing
    defaults: dict[str, str] = {
        "lead_score_threshold": os.getenv("LEAD_SCORE_THRESHOLD", "60"),
        "outreach_delay_seconds": os.getenv("OUTREACH_DELAY_SECONDS", "300"),
        "max_daily_messages": os.getenv("MAX_DAILY_MESSAGES", "20"),
        "require_approval": os.getenv("REQUIRE_APPROVAL", "true"),
        "ollama_model": os.getenv("OLLAMA_MODEL", "llama3.1:8b"),
        "icp_description": "",
        "tone": "professional",
    }
    for key, val in defaults.items():
        await db.execute(
            "INSERT OR IGNORE INTO config (key, value) VALUES (?, ?)",
            (key, val),
        )
    await db.commit()


async def load_config(db: aiosqlite.Connection) -> PipelineConfigOut:
    """Load pipeline config from the ``config`` table."""
    rows = await db.execute_fetchall("SELECT key, value FROM config")
    kv = {r[0]: r[1] for r in rows}
    return PipelineConfigOut(
        lead_score_threshold=int(kv.get("lead_score_threshold", 60)),
        outreach_delay_seconds=int(kv.get("outreach_delay_seconds", 300)),
        max_daily_messages=int(kv.get("max_daily_messages", 20)),
        require_approval=kv.get("require_approval", "true").lower() == "true",
        ollama_model=kv.get("ollama_model", "llama3.1:8b"),
        icp_description=kv.get("icp_description", ""),
        tone=kv.get("tone", "professional"),
    )


# ═══════════════════════════════════════════════════════════════════
#  Pipeline orchestration (background task)
# ═══════════════════════════════════════════════════════════════════

class PipelineRunner:
    """
    Background pipeline that orchestrates the monitors and processes leads.
    """

    def __init__(self) -> None:
        self.running: bool = False
        self.last_run: Optional[str] = None
        self.leads_found_last_run: int = 0
        self._tasks: list[asyncio.Task] = []
        self._monitors: list[Any] = []
        self._db: Optional[aiosqlite.Connection] = None

    async def start(self, db: aiosqlite.Connection) -> None:
        if self.running:
            logger.warning("Pipeline already running")
            return
        
        self.running = True
        self.last_run = datetime.utcnow().isoformat()
        self.leads_found_last_run = 0
        self._db = db
        self._tasks = []
        self._monitors = []

        # Load monitored keywords
        rows = await db.execute_fetchall("SELECT keyword, platform FROM keywords")
        keywords = [r[0] for r in rows] if rows else ["need a developer"]
        
        # Unified callback
        async def on_new_lead(lead: Any) -> None:
            await self._process_lead(lead)

        # Temporarily disabling Reddit, Twitter, and Discord for the demo
        # because they crash without valid API keys.
        
        try:
            from monitors.hacker_news_monitor import HackerNewsMonitor
            hn_monitor = HackerNewsMonitor(keywords=keywords, lead_callback=on_new_lead)
            self._monitors.append(hn_monitor)
            self._tasks.append(asyncio.create_task(hn_monitor.run()))
        except Exception as e:
            logger.warning(f"HackerNews monitor failed to start: {e}")

        logger.info("Pipeline started with {} monitors", len(self._monitors))

    async def stop(self) -> None:
        self.running = False
        for m in self._monitors:
            if hasattr(m, 'stop'):
                m.stop()
        
        for task in self._tasks:
            if not task.done():
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
        self._tasks = []
        self._monitors = []
        logger.info("Pipeline stopped")

    def status(self) -> PipelineStatusOut:
        return PipelineStatusOut(
            running=self.running,
            last_run=self.last_run,
            next_run=None,
            leads_found_last_run=self.leads_found_last_run,
        )

    async def _process_lead(self, lead: Any) -> None:
        if not self._db:
            return
            
        config = await load_config(self._db)
        
        # Qualify
        score = 0.0
        drafted = ""
        try:
            from brain.lead_qualifier import LeadQualifier
            qualifier = LeadQualifier()
            result = await qualifier.qualify(lead, config.icp_description)
            score = result.score
            lead.score = score
        except Exception as exc:
            logger.error("Qualification error: {}", exc)
            score = 50.0

        is_qualified = score >= config.lead_score_threshold
        status = "qualified" if is_qualified else "rejected"

        # Draft
        if is_qualified:
            try:
                from brain.message_drafter import MessageDrafter
                drafter = MessageDrafter()
                dossier = {"author": lead.author, "platform": lead.platform, "original_content": lead.content}
                
                # The signature is draft(dossier, service_description, tone)
                # where service_description in the config is typically just part of icp_description if missing
                draft_result = await drafter.draft(
                    dossier, 
                    config.icp_description, 
                    config.tone if config.tone in ["casual", "professional", "consultative"] else "professional"
                )
                drafted = draft_result.body
                lead.drafted_message = drafted
            except Exception as exc:
                logger.error("Drafting error: {}", exc)
        else:
            logger.debug("Lead {} score {} below threshold {}. Marked as rejected.", lead.id, score, config.lead_score_threshold)

        # Persist
        try:
            await self._db.execute(
                """
                INSERT INTO leads
                    (id, platform, source_url, author, title, content,
                     score, status, drafted_message)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    lead.id,
                    lead.platform,
                    lead.url,
                    lead.author,
                    lead.metadata.get("title", "") if hasattr(lead, 'metadata') else "",
                    lead.content,
                    score,
                    status,
                    drafted,
                ),
            )
            await self._db.commit()
        except Exception as exc:
            logger.error("Database persist error for lead {}: {}", lead.id, exc)

        self.leads_found_last_run += 1

        lead_data = {
            "id": lead.id,
            "platform": lead.platform,
            "source_url": lead.url,
            "author": lead.author,
            "title": lead.metadata.get("title", "") if hasattr(lead, 'metadata') else "",
            "score": score,
            "status": status,
            "drafted_message": drafted,
        }
        await ws_manager.broadcast({"type": "new_lead", "lead": lead_data})


pipeline = PipelineRunner()


# ═══════════════════════════════════════════════════════════════════
#  FastAPI application
# ═══════════════════════════════════════════════════════════════════

@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    """Startup / shutdown lifecycle manager."""
    # ── Startup ─────────────────────────────────────────────────────
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    db = await aiosqlite.connect(str(DB_PATH))
    db.row_factory = aiosqlite.Row
    await init_database(db)
    app.state.db = db
    logger.info("🚀 Dashboard API started — DB at {}", DB_PATH)

    yield

    # ── Shutdown ────────────────────────────────────────────────────
    await pipeline.stop()
    await db.close()
    logger.info("Dashboard API shut down cleanly")


app = FastAPI(
    title="AI Social Listening & Outreach Pipeline",
    description="REST + WebSocket API for lead management and pipeline control",
    version="0.1.0",
    lifespan=lifespan,
)

# ── CORS (allow all for local dev) ──────────────────────────────────
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# ── Static files ────────────────────────────────────────────────────
if STATIC_DIR.is_dir():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


# ═══════════════════════════════════════════════════════════════════
#  Routes — Dashboard UI
# ═══════════════════════════════════════════════════════════════════

@app.get("/", response_class=HTMLResponse, include_in_schema=False)
async def serve_dashboard():
    """Serve the static dashboard HTML."""
    if INDEX_HTML.is_file():
        return FileResponse(str(INDEX_HTML))
    return HTMLResponse(
        "<h1>Dashboard UI not built yet</h1>"
        "<p>Place your <code>index.html</code> in "
        "<code>dashboard/static/</code></p>",
        status_code=200,
    )


# ═══════════════════════════════════════════════════════════════════
#  Routes — Leads
# ═══════════════════════════════════════════════════════════════════

@app.get("/api/leads", response_model=list[LeadOut])
async def list_leads(
    platform: Optional[str] = Query(None, description="Filter by platform"),
    status: Optional[str] = Query(None, description="Filter by status"),
    min_score: Optional[float] = Query(None, ge=0, le=100, description="Minimum score"),
    max_score: Optional[float] = Query(None, ge=0, le=100, description="Maximum score"),
    date_from: Optional[str] = Query(None, description="Start date (YYYY-MM-DD)"),
    date_to: Optional[str] = Query(None, description="End date (YYYY-MM-DD)"),
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
):
    """List leads with optional filtering."""
    db = await get_db()
    clauses: list[str] = []
    params: list[Any] = []

    if platform:
        clauses.append("platform = ?")
        params.append(platform)
    if status:
        clauses.append("status = ?")
        params.append(status)
    if min_score is not None:
        clauses.append("score >= ?")
        params.append(min_score)
    if max_score is not None:
        clauses.append("score <= ?")
        params.append(max_score)
    if date_from:
        clauses.append("date(created_at) >= ?")
        params.append(date_from)
    if date_to:
        clauses.append("date(created_at) <= ?")
        params.append(date_to)

    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    query = (
        f"SELECT * FROM leads{where} "
        f"ORDER BY created_at DESC LIMIT ? OFFSET ?"
    )
    params.extend([limit, offset])

    rows = await db.execute_fetchall(query, params)
    return [_row_to_lead(r) for r in rows]


@app.get("/api/leads/{lead_id}", response_model=LeadOut)
async def get_lead(lead_id: str):
    """Get a single lead by ID."""
    db = await get_db()
    cursor = await db.execute("SELECT * FROM leads WHERE id = ?", (lead_id,))
    row = await cursor.fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Lead not found")
    return _row_to_lead(row)


@app.patch("/api/leads/{lead_id}", response_model=LeadOut)
async def update_lead(lead_id: str, body: LeadUpdate):
    """Update a lead's status and/or drafted message."""
    db = await get_db()

    # Verify lead exists
    cursor = await db.execute("SELECT * FROM leads WHERE id = ?", (lead_id,))
    row = await cursor.fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Lead not found")

    updates: list[str] = []
    params: list[Any] = []

    if body.status is not None:
        valid_statuses = {"new", "qualified", "approved", "rejected", "messaged"}
        if body.status not in valid_statuses:
            raise HTTPException(
                status_code=400,
                detail=f"Invalid status. Must be one of: {valid_statuses}",
            )
        updates.append("status = ?")
        params.append(body.status)
    if body.drafted_message is not None:
        updates.append("drafted_message = ?")
        params.append(body.drafted_message)

    if not updates:
        raise HTTPException(status_code=400, detail="No fields to update")

    updates.append("updated_at = datetime('now')")
    params.append(lead_id)

    await db.execute(
        f"UPDATE leads SET {', '.join(updates)} WHERE id = ?",
        params,
    )
    await db.commit()

    # Broadcast the update
    await ws_manager.broadcast(
        {"type": "lead_updated", "lead_id": lead_id, "status": body.status}
    )

    cursor = await db.execute("SELECT * FROM leads WHERE id = ?", (lead_id,))
    row = await cursor.fetchone()
    return _row_to_lead(row)


# ═══════════════════════════════════════════════════════════════════
#  Routes — Stats
# ═══════════════════════════════════════════════════════════════════

@app.get("/api/stats", response_model=StatsOut)
async def get_stats():
    """Pipeline statistics — leads found, qualified, messaged, etc."""
    db = await get_db()

    # Total and by-status counts
    total_row = await db.execute_fetchall("SELECT COUNT(*) FROM leads")
    total = total_row[0][0]

    status_rows = await db.execute_fetchall(
        "SELECT status, COUNT(*) FROM leads GROUP BY status"
    )
    by_status = {r[0]: r[1] for r in status_rows}

    # By-platform counts
    platform_rows = await db.execute_fetchall(
        "SELECT platform, COUNT(*) FROM leads GROUP BY platform"
    )
    by_platform = {r[0]: r[1] for r in platform_rows}

    # Time-based counts
    today_str = date.today().isoformat()
    week_ago = (date.today() - timedelta(days=7)).isoformat()
    month_ago = (date.today() - timedelta(days=30)).isoformat()

    today_row = await db.execute_fetchall(
        "SELECT COUNT(*) FROM leads WHERE date(created_at) = ?", (today_str,)
    )
    week_row = await db.execute_fetchall(
        "SELECT COUNT(*) FROM leads WHERE date(created_at) >= ?", (week_ago,)
    )
    month_row = await db.execute_fetchall(
        "SELECT COUNT(*) FROM leads WHERE date(created_at) >= ?", (month_ago,)
    )

    return StatsOut(
        total_leads=total,
        qualified=by_status.get("qualified", 0),
        approved=by_status.get("approved", 0),
        rejected=by_status.get("rejected", 0),
        messaged=by_status.get("messaged", 0),
        by_platform=by_platform,
        today=today_row[0][0],
        this_week=week_row[0][0],
        this_month=month_row[0][0],
    )


# ═══════════════════════════════════════════════════════════════════
#  Routes — Keywords
# ═══════════════════════════════════════════════════════════════════

@app.get("/api/keywords", response_model=list[KeywordOut])
async def list_keywords():
    """List all monitored keywords."""
    db = await get_db()
    rows = await db.execute_fetchall(
        "SELECT id, keyword, platform, created_at FROM keywords ORDER BY created_at"
    )
    return [
        KeywordOut(id=r[0], keyword=r[1], platform=r[2], created_at=r[3])
        for r in rows
    ]


@app.post("/api/keywords", response_model=KeywordOut, status_code=201)
async def add_keyword(body: KeywordIn):
    """Add a new monitored keyword."""
    db = await get_db()
    kw_id = str(uuid.uuid4())
    try:
        await db.execute(
            "INSERT INTO keywords (id, keyword, platform) VALUES (?, ?, ?)",
            (kw_id, body.keyword.strip(), body.platform.strip()),
        )
        await db.commit()
    except aiosqlite.IntegrityError:
        raise HTTPException(
            status_code=409,
            detail=f"Keyword '{body.keyword}' already exists for platform '{body.platform}'",
        )

    cursor = await db.execute(
        "SELECT id, keyword, platform, created_at FROM keywords WHERE id = ?",
        (kw_id,),
    )
    row = await cursor.fetchone()
    return KeywordOut(id=row[0], keyword=row[1], platform=row[2], created_at=row[3])


@app.delete("/api/keywords/{keyword_id}", status_code=204)
async def delete_keyword(keyword_id: str):
    """Remove a monitored keyword."""
    db = await get_db()
    result = await db.execute("DELETE FROM keywords WHERE id = ?", (keyword_id,))
    await db.commit()
    if result.rowcount == 0:
        raise HTTPException(status_code=404, detail="Keyword not found")


# ═══════════════════════════════════════════════════════════════════
#  Routes — Config
# ═══════════════════════════════════════════════════════════════════

@app.get("/api/config", response_model=PipelineConfigOut)
async def get_config():
    """Get current pipeline configuration."""
    db = await get_db()
    return await load_config(db)


@app.put("/api/config", response_model=PipelineConfigOut)
async def update_config(body: PipelineConfigIn):
    """Update pipeline configuration."""
    db = await get_db()

    updates = body.model_dump(exclude_none=True)
    if not updates:
        raise HTTPException(status_code=400, detail="No config values provided")

    for key, value in updates.items():
        str_val = str(value).lower() if isinstance(value, bool) else str(value)
        await db.execute(
            "INSERT OR REPLACE INTO config (key, value) VALUES (?, ?)",
            (key, str_val),
        )
    await db.commit()
    logger.info("Config updated: {}", updates)
    return await load_config(db)


# ═══════════════════════════════════════════════════════════════════
#  Routes — Pipeline control
# ═══════════════════════════════════════════════════════════════════

@app.post("/api/pipeline/start")
async def start_pipeline():
    """Start the monitoring pipeline."""
    db = await get_db()
    await pipeline.start(db)
    return {"message": "Pipeline started", "status": pipeline.status().model_dump()}


@app.post("/api/pipeline/stop")
async def stop_pipeline():
    """Stop the monitoring pipeline."""
    await pipeline.stop()
    return {"message": "Pipeline stopped", "status": pipeline.status().model_dump()}


@app.get("/api/pipeline/status", response_model=PipelineStatusOut)
async def get_pipeline_status():
    """Get current pipeline status."""
    return pipeline.status()


# ═══════════════════════════════════════════════════════════════════
#  WebSocket — Real-time lead notifications
# ═══════════════════════════════════════════════════════════════════

@app.websocket("/ws/leads")
async def ws_leads(ws: WebSocket):
    """
    WebSocket endpoint for real-time lead notifications.

    Clients receive JSON messages of the form::

        {"type": "new_lead",     "lead": { ... }}
        {"type": "lead_updated", "lead_id": "...", "status": "..."}
    """
    await ws_manager.connect(ws)
    try:
        while True:
            # Keep the connection alive; optionally handle client messages
            data = await ws.receive_text()
            # Echo / acknowledge
            await ws.send_json({"type": "ack", "data": data})
    except WebSocketDisconnect:
        ws_manager.disconnect(ws)


# ═══════════════════════════════════════════════════════════════════
#  Helpers
# ═══════════════════════════════════════════════════════════════════

def _row_to_lead(row) -> LeadOut:
    """Convert a DB row to a ``LeadOut`` schema."""
    return LeadOut(
        id=row[0],
        platform=row[1],
        source_url=row[2],
        author=row[3],
        title=row[4],
        content=row[5],
        score=row[6],
        status=row[7],
        drafted_message=row[8],
        created_at=row[9],
        updated_at=row[10],
    )


# ═══════════════════════════════════════════════════════════════════
#  Entrypoint (for ``python -m dashboard.api.server``)
# ═══════════════════════════════════════════════════════════════════

if __name__ == "__main__":
    import uvicorn

    port = int(os.getenv("DASHBOARD_PORT", "3000"))
    uvicorn.run(
        "dashboard.api.server:app",
        host="0.0.0.0",
        port=port,
        reload=True,
    )
