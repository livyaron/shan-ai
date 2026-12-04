from fastapi import FastAPI, HTTPException
from starlette.middleware.gzip import GZipMiddleware
from fastapi.responses import RedirectResponse
from fastapi.requests import Request
import logging
import asyncio
from app.config import settings

from fastapi.staticfiles import StaticFiles


logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
)
# httpx logs every request URL at INFO — and the Telegram bot token sits in the
# URL path, the Google AI key in its query string. Both were found in plain text
# in the Railway logs (2026-10-07). Warnings and errors still come through, and
# those pass through gemma_client.redact where they carry a URL.
logging.getLogger("httpx").setLevel(logging.WARNING)


class _RedactKeys(logging.Filter):
    """Last line of defence: an httpx error's text is its URL, and a module that
    logs `{e}` without gemma_client.redact put the live Google key into the
    Railway logs (llm_router, 2026-10-20). Every record through the root handlers
    is scrubbed — message and traceback alike."""

    def filter(self, record: logging.LogRecord) -> bool:
        from app.services.gemma_client import redact
        try:
            msg = record.getMessage()
        except Exception:
            return True
        clean = redact(msg)
        if clean != msg:
            record.msg, record.args = clean, None
        if record.exc_info and not record.exc_text:
            record.exc_text = logging.Formatter().formatException(record.exc_info)
        if record.exc_text:
            record.exc_text = redact(record.exc_text)
        return True


for _h in logging.getLogger().handlers:
    _h.addFilter(_RedactKeys())
from app.database import engine  # noqa: E402
from app.models import Base  # noqa: E402
from app.routers import telegram, dashboard, login  # noqa: E402
from app.routers.dashboard import profile_router  # noqa: E402
from app.routers import files as files_router  # noqa: E402
from app.routers import ask as ask_router  # noqa: E402
from app.routers import logs as logs_router  # noqa: E402
from app.routers import projects as projects_router  # noqa: E402
from app.routers import inventory as inventory_router  # noqa: E402
from app.routers import missions_api as missions_api_router  # noqa: E402
from app.routers import llm_config as llm_config_router  # noqa: E402
from app.routers import eval_loop as eval_loop_router  # noqa: E402
from app.routers import learning_rules as learning_rules_router  # noqa: E402
from app.routers import project_reports as project_reports_router  # noqa: E402
from app.routers import war_room as war_room_router  # noqa: E402
from app.routers import lessons_admin as lessons_admin_router  # noqa: E402
from app.routers import lessons_gateway as lessons_gateway_router  # noqa: E402
from app.routers import lessons_spa as lessons_spa_router  # noqa: E402
from app.services.telegram_polling import telegram_bot  # noqa: E402
from app.services.feedback_service import run_feedback_scheduler  # noqa: E402

logger = logging.getLogger(__name__)

# The interactive API docs list every route and schema to anyone who asks; on
# Railway they are off. Locally (no public domain) they stay at /docs.
_ON_RAILWAY = bool(settings.RAILWAY_PUBLIC_DOMAIN)
app = FastAPI(
    title=settings.PROJECT_NAME,
    version=settings.PROJECT_VERSION,
    docs_url=None if _ON_RAILWAY else "/docs",
    redoc_url=None,
    openapi_url=None if _ON_RAILWAY else "/openapi.json",
)


@app.exception_handler(HTTPException)
async def _analysis_refusal_as_page(request: Request, exc: HTTPException):
    """An analysis page a viewer has no role for (insight_access.NO_ACCESS) is a
    page saying why — not a bare JSON line on an iPad. Every other error as before."""
    from fastapi.exception_handlers import http_exception_handler
    from app.services.insight_access import NO_ACCESS
    if exc.status_code == 403 and exc.detail == NO_ACCESS and "text/html" in request.headers.get("accept", ""):
        from fastapi.responses import HTMLResponse
        from html import escape
        return HTMLResponse(status_code=403, content=(
            '<!doctype html><html lang="he" dir="rtl"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1"><title>Shan-AI — אין שיוך</title>'
            '<style>body{margin:0;min-height:100vh;display:grid;place-items:center;background:#0b0a08;color:#f3eee4;'
            'font-family:Heebo,Arial,sans-serif;padding:16px}main{max-width:34rem;text-align:center}'
            'h1{font-size:1.6rem}p{color:#b9b1a3;line-height:1.6}a{color:#ffb020}</style></head><body><main>'
            '<h1>🔒 עדיין אין לך שיוך לדפי הניתוח</h1>'
            f'<p>{escape(NO_ACCESS)}.<br>מנהל המערכת משייך מגזר או שם מנהל פרויקט בדף ״הרשאות דפוסים״, ומיד אחר כך הדף ייפתח.</p>'
            '<p><a href="/dashboard/projects">← חזרה לפרויקטים</a></p></main></body></html>'))
    return await http_exception_handler(request, exc)


class _TextGZip(GZipMiddleware):
    """gzip for what compresses — pages, JSON, scripts, styles. Nothing was
    compressed before: the lessons app alone is a 3.2MB script on a phone.
    Pictures, PDFs, spreadsheets and fonts are already compressed (gzip would
    only burn CPU), and event streams must not be buffered."""

    SKIP_SUFFIXES = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".woff", ".woff2",
                     ".pdf", ".xlsx", ".docx", ".pptx", ".zip", ".mp3", ".mp4", ".ogg")
    SKIP_PREFIXES = ("/telegram/", "/lessons/api/storage/", "/dashboard/files/")
    STREAM_MARKERS = ("stream", "/functions/v1/")

    @classmethod
    def compresses(cls, path: str) -> bool:
        p = path.lower()
        return not (p.endswith(cls.SKIP_SUFFIXES) or p.startswith(cls.SKIP_PREFIXES)
                    or any(m in p for m in cls.STREAM_MARKERS))

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and not self.compresses(scope.get("path", "")):
            await self.app(scope, receive, send)
            return
        await super().__call__(scope, receive, send)


app.add_middleware(_TextGZip, minimum_size=1024, compresslevel=5)


@app.middleware("http")
async def _security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    # SAMEORIGIN, not DENY: the file preview embeds its own PDFs.
    response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    response.headers.setdefault("Referrer-Policy", "same-origin")
    if request.url.scheme == "https" or request.headers.get("x-forwarded-proto") == "https":
        response.headers.setdefault("Strict-Transport-Security", "max-age=31536000")
    return response

# Add this line after your app = FastAPI() definition
app.mount("/static", StaticFiles(directory="static"), name="static")

# Register routers
app.include_router(login.router)
app.include_router(telegram.router)
app.include_router(dashboard.router)
app.include_router(files_router.router)
app.include_router(ask_router.router)
app.include_router(logs_router.router)
app.include_router(projects_router.router)
app.include_router(inventory_router.router)
app.include_router(missions_api_router.router)
app.include_router(llm_config_router.router)
app.include_router(eval_loop_router.router)
app.include_router(learning_rules_router.router)
app.include_router(project_reports_router.router)
app.include_router(war_room_router.router)
# Before the gateway: its /lessons/api/* catch-all would answer these with 404.
app.include_router(lessons_admin_router.router)
app.include_router(lessons_admin_router.links_router)
app.include_router(lessons_admin_router.people_router)
app.include_router(lessons_admin_router.project_links_router)
app.include_router(lessons_gateway_router.router)
# After the gateway: its /lessons/api/* catch-all must win over the SPA fallback.
app.include_router(lessons_spa_router.router)
app.include_router(profile_router)

# How often to ask Telegram whether it still points at this container.
WEBHOOK_WATCHDOG_SECONDS = 300

# The event loop only keeps weak references to tasks, so a fire-and-forget
# watchdog can be garbage-collected mid-sleep. Holding it here is what keeps
# it alive for the life of the container.
_webhook_watchdog_task = None


async def _webhook_watchdog() -> None:
    """Keep Telegram pointed at this container for as long as it lives.

    The webhook is registered once at startup, and anything outside this
    process can drop it — a local instance starting polling, an overlapping
    deploy shutting down, a domain change. When that happens FastAPI stays
    perfectly healthy (the web app answers, /health is green) and the bot goes
    silent with nothing in the app able to see why. This re-registers it.
    """
    while True:
        await asyncio.sleep(WEBHOOK_WATCHDOG_SECONDS)
        try:
            status = await telegram_bot.ensure_webhook()
            if status.get("repaired"):
                print(
                    "Telegram webhook re-registered "
                    f"(was {status.get('previous_url')!r})."
                )
        except Exception as e:
            from app.services.gemma_client import redact
            logger.warning(f"Telegram webhook watchdog check failed: {redact(str(e))}")


# Seconds between attempts to start a bot that failed at boot; the last value repeats.
TELEGRAM_START_RETRY_SECONDS = (15, 30, 60, 120, 300)
_telegram_retry_task = None
# Held so the event loop does not garbage-collect it mid-sleep.
_lessons_nightly_task = None


async def _start_telegram_bot() -> bool:
    """Start the bot once. True on success; never raises."""
    global _webhook_watchdog_task
    try:
        await telegram_bot.initialize()
        await telegram_bot.start()

        use_polling = settings.USE_POLLING or (
            not settings.RAILWAY_PUBLIC_DOMAIN and
            not settings.TELEGRAM_WEBHOOK_URL and
            any(h in (settings.BASE_URL or "") for h in ["localhost", "127.0.0.1", "0.0.0.0"])
        )

        if use_polling:
            await telegram_bot.start_polling()
            print("Telegram bot started in polling mode (local).")
        else:
            await telegram_bot.set_webhook()
            print("Telegram bot started and webhook registered.")
            _webhook_watchdog_task = asyncio.create_task(_webhook_watchdog())

        # Start 48-hour feedback scheduler
        asyncio.create_task(run_feedback_scheduler(telegram_bot.application.bot))
        print("Feedback scheduler started.")
        return True
    except Exception as e:
        print(f"Warning: Telegram bot failed to start: {e}")
        logger.error(f"Telegram bot startup error: {e}")
        return False


async def _retry_telegram_start() -> None:
    """Keep trying until the bot is up — the container may live for days."""
    attempt = 0
    while True:
        delay = TELEGRAM_START_RETRY_SECONDS[min(attempt, len(TELEGRAM_START_RETRY_SECONDS) - 1)]
        await asyncio.sleep(delay)
        attempt += 1
        if await _start_telegram_bot():
            print(f"Telegram bot started on retry {attempt}.")
            return


@app.on_event("startup")
async def startup():
    """Initialize database tables and start Telegram bot polling."""
    global _polling_task, _webhook_watchdog_task
    import datetime as _startup_dt
    from app.utils.migrations import migrate_user_passwords

    # Stamped before anything can fail, so /health reports uptime even on a
    # partially-degraded boot.
    app.state.started_at = _startup_dt.datetime.utcnow()
    print(f"Booting commit {settings.RAILWAY_GIT_COMMIT_SHA[:12] or 'unknown'} "
          f"on branch {settings.RAILWAY_GIT_BRANCH or 'unknown'}")

    # Retry DB connection up to 10 times (Railway internal DNS may take a moment)
    for attempt in range(10):
        try:
            async with engine.begin() as conn:
                await conn.execute(__import__("sqlalchemy").text("CREATE EXTENSION IF NOT EXISTS vector"))
                await conn.run_sync(Base.metadata.create_all)
                from sqlalchemy import text as _text

                # Lessons learned table
                await conn.execute(_text("""
                    CREATE TABLE IF NOT EXISTS lessons_learned (
                        id            SERIAL PRIMARY KEY,
                        decision_id   INTEGER NOT NULL REFERENCES decisions(id) ON DELETE CASCADE,
                        lesson_text   TEXT NOT NULL,
                        decision_type VARCHAR(20),
                        tags          TEXT,
                        embedding     vector(384),
                        created_at    TIMESTAMP DEFAULT NOW()
                    )
                """))
                await conn.execute(_text(
                    "CREATE INDEX IF NOT EXISTS ix_lessons_decision ON lessons_learned (decision_id)"
                ))

                # Phase 4 — knowledge summaries
                await conn.execute(_text("""
                    CREATE TABLE IF NOT EXISTS knowledge_summaries (
                        id            SERIAL PRIMARY KEY,
                        decision_type VARCHAR(20) NOT NULL UNIQUE,
                        summary_text  TEXT NOT NULL,
                        lesson_count  INTEGER DEFAULT 0,
                        updated_at    TIMESTAMP DEFAULT NOW()
                    )
                """))

                # Phase A — ensure RACI table exists on already-running DBs
                await conn.execute(_text("""
                    CREATE TABLE IF NOT EXISTS decision_raci_roles (
                        id             SERIAL PRIMARY KEY,
                        decision_id    INTEGER NOT NULL REFERENCES decisions(id) ON DELETE CASCADE,
                        user_id        INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                        role           VARCHAR(1) NOT NULL,
                        assigned_by_ai BOOLEAN NOT NULL DEFAULT TRUE,
                        created_at     TIMESTAMP DEFAULT NOW()
                    )
                """))
                await conn.execute(_text(
                    "CREATE INDEX IF NOT EXISTS ix_raci_decision ON decision_raci_roles (decision_id)"
                ))
                await conn.execute(_text(
                    "CREATE INDEX IF NOT EXISTS ix_raci_user ON decision_raci_roles (user_id)"
                ))
                await conn.execute(_text(
                    "ALTER TABLE knowledge_files ADD COLUMN IF NOT EXISTS is_master BOOLEAN NOT NULL DEFAULT FALSE;"
                ))
                await conn.execute(_text(
                    "ALTER TABLE query_logs ADD COLUMN IF NOT EXISTS llm_provider VARCHAR(50);"
                ))
                await conn.execute(_text(
                    "ALTER TABLE query_logs ADD COLUMN IF NOT EXISTS is_fallback BOOLEAN;"
                ))
                await conn.execute(_text(
                    "ALTER TABLE users ADD COLUMN IF NOT EXISTS photo_path VARCHAR(512);"
                ))
                await conn.execute(_text(
                    "ALTER TABLE users ADD COLUMN IF NOT EXISTS avatar_path VARCHAR(512);"
                ))
                await conn.execute(_text(
                    "ALTER TABLE raci_suggestions ADD COLUMN IF NOT EXISTS reason_analyzed BOOLEAN NOT NULL DEFAULT FALSE;"
                ))

                # Eval-loop: judge_verdict on existing query_logs rows
                await conn.execute(_text(
                    "ALTER TABLE query_logs ADD COLUMN IF NOT EXISTS judge_verdict VARCHAR(10);"
                ))

                # Phase 0 (rag-quality): rollback pointer on repair_proposals
                await conn.execute(_text(
                    "ALTER TABLE repair_proposals ADD COLUMN IF NOT EXISTS applied_artifact_id INTEGER;"
                ))

                # Phase 2 (rag-quality): per-click thumbs feedback
                await conn.execute(_text("""
                    CREATE TABLE IF NOT EXISTS answer_feedback (
                        id              SERIAL PRIMARY KEY,
                        query_log_id    INTEGER NOT NULL REFERENCES query_logs(id) ON DELETE CASCADE,
                        user_id         INTEGER REFERENCES users(id),
                        vote            VARCHAR(4) NOT NULL,
                        correction_text TEXT,
                        gold_id         INTEGER REFERENCES eval_gold_answers(id),
                        created_at      TIMESTAMP DEFAULT NOW()
                    )
                """))
                await conn.execute(_text(
                    "CREATE INDEX IF NOT EXISTS ix_answer_feedback_log "
                    "ON answer_feedback (query_log_id)"
                ))
                await conn.execute(_text(
                    "CREATE INDEX IF NOT EXISTS ix_answer_feedback_created "
                    "ON answer_feedback (created_at)"
                ))

                # Phase 3 (rag-quality): correction-pin verbatim answers
                await conn.execute(_text("""
                    CREATE TABLE IF NOT EXISTS correction_pins (
                        id               SERIAL PRIMARY KEY,
                        question_hash    VARCHAR(64) NOT NULL UNIQUE,
                        pinned_answer    TEXT NOT NULL,
                        scope_project_id INTEGER REFERENCES projects(id) ON DELETE SET NULL,
                        expires_at       TIMESTAMP,
                        source           VARCHAR(32) NOT NULL DEFAULT 'manual',
                        created_by_id    INTEGER REFERENCES users(id),
                        created_at       TIMESTAMP DEFAULT NOW()
                    )
                """))
                await conn.execute(_text(
                    "CREATE INDEX IF NOT EXISTS ix_correction_pins_hash "
                    "ON correction_pins (question_hash)"
                ))
                await conn.execute(_text(
                    "CREATE INDEX IF NOT EXISTS ix_correction_pins_expires "
                    "ON correction_pins (expires_at)"
                ))

                # Phase 4 (rag-quality): per-answer routing trace
                await conn.execute(_text("""
                    CREATE TABLE IF NOT EXISTS route_traces (
                        id               SERIAL PRIMARY KEY,
                        query_log_id     INTEGER NOT NULL REFERENCES query_logs(id) ON DELETE CASCADE,
                        path             VARCHAR(32) NOT NULL,
                        intent           VARCHAR(32),
                        param            VARCHAR(255),
                        applied_rule_ids JSONB,
                        ms_total         INTEGER,
                        ms_llm           INTEGER,
                        created_at       TIMESTAMP DEFAULT NOW()
                    )
                """))
                await conn.execute(_text(
                    "CREATE INDEX IF NOT EXISTS ix_route_traces_log "
                    "ON route_traces (query_log_id)"
                ))
                await conn.execute(_text(
                    "CREATE INDEX IF NOT EXISTS ix_route_traces_created "
                    "ON route_traces (created_at)"
                ))

                # חדר מבצעים: 'התחל ביצוע' was replaced by free-text status
                # updates, so the board is open/closed only. Retire legacy rows
                # still parked in the old intermediate state. Idempotent.
                await conn.execute(_text(
                    "UPDATE missions SET status = 'open' WHERE status = 'in_progress'"
                ))

                # Gender-neutral PM title (user 2026-10-20): "מנהלת פרויקט" was
                # showing under male PMs. Saves already store the neutral form
                # (job_titles.neutral_title); this rewrites the existing rows. Idempotent.
                from app.services.job_titles import migration_statements as _title_migrations
                for _sql, _params in _title_migrations():
                    await conn.execute(_text(_sql), _params)

                # חדר מבצעים: the note written while closing a mission is stored as
                # an ordinary status update tagged kind='close'. create_all does not
                # ALTER an existing table, so this column needs its own migration.
                await conn.execute(_text(
                    "ALTER TABLE mission_updates ADD COLUMN IF NOT EXISTS kind VARCHAR(16)"
                ))

                # חדר מבצעים: משימת המשך — the mission a follow-up grew out of.
                # create_all never ALTERs an existing table, so the link column
                # and its index need their own migration. SET NULL, never
                # CASCADE: losing a parent must not delete open work.
                await conn.execute(_text(
                    "ALTER TABLE missions ADD COLUMN IF NOT EXISTS parent_id INTEGER "
                    "REFERENCES missions(id) ON DELETE SET NULL"
                ))
                await conn.execute(_text(
                    "CREATE INDEX IF NOT EXISTS ix_missions_parent_id ON missions (parent_id)"
                ))

                # Optional project link on a mission / decision (project_links).
                # SET NULL: a project row going away never deletes the work.
                for _tbl in ("missions", "decisions"):
                    await conn.execute(_text(
                        f"ALTER TABLE {_tbl} ADD COLUMN IF NOT EXISTS project_id INTEGER "
                        "REFERENCES projects(id) ON DELETE SET NULL"
                    ))
                    await conn.execute(_text(
                        f"CREATE INDEX IF NOT EXISTS ix_{_tbl}_project_id ON {_tbl} (project_id)"
                    ))

                # חדר מבצעים: per-user board layout. NULL means "the default
                # style", so existing users keep exactly the screen they know.
                await conn.execute(_text(
                    "ALTER TABLE users ADD COLUMN IF NOT EXISTS war_room_style VARCHAR(16)"
                ))

                # "עדיין סיסמת ברירת המחדל?" — cached answer to a bcrypt check
                # that is far too slow to run per page load. NULL = not checked
                # yet; the startup backfill fills it in once.
                await conn.execute(_text(
                    "ALTER TABLE users ADD COLUMN IF NOT EXISTS password_is_default BOOLEAN"
                ))

                # Patterns view (PLAN.md P3): which sector a user manages. NULL =
                # no sector view; the key set lives in stage_sectors.SECTORS.
                await conn.execute(_text(
                    "ALTER TABLE users ADD COLUMN IF NOT EXISTS sector VARCHAR(16)"
                ))

                # Pattern engine (PLAN.md P0): master-file columns the sync used
                # to drop. Same five on the live row and on every snapshot, so a
                # snapshot is a full picture of the file on its report date.
                for _tbl in ("projects", "project_snapshots"):
                    await conn.execute(_text(
                        f"ALTER TABLE {_tbl} "
                        "ADD COLUMN IF NOT EXISTS finish_date_text TEXT, "
                        "ADD COLUMN IF NOT EXISTS controller VARCHAR(255), "
                        "ADD COLUMN IF NOT EXISTS short_supervisors BOOLEAN, "
                        "ADD COLUMN IF NOT EXISTS short_testers BOOLEAN, "
                        "ADD COLUMN IF NOT EXISTS critical_tier VARCHAR(32), "
                        # the approved target (user request 2026-10-16) — target_reading.compare
                        "ADD COLUMN IF NOT EXISTS approved_date DATE, "
                        "ADD COLUMN IF NOT EXISTS approved_text TEXT"
                    ))

                # LLM config table
                await conn.execute(_text("""
                    CREATE TABLE IF NOT EXISTS llm_config (
                        usage_name  VARCHAR(64) PRIMARY KEY,
                        provider    VARCHAR(16) NOT NULL DEFAULT 'groq',
                        fallback    BOOLEAN NOT NULL DEFAULT TRUE,
                        label_he    VARCHAR(128),
                        updated_at  TIMESTAMP DEFAULT NOW(),
                        updated_by  VARCHAR(255)
                    )
                """))

            # Seed default LLM config rows (outside the conn block, use session)
            from app.database import async_session_maker
            from app.models import LLMConfig
            from app.services.llm_router import USAGE_LABELS
            from sqlalchemy import select as _select
            async with async_session_maker() as _seed_session:
                for usage_name, label_he in USAGE_LABELS.items():
                    existing = await _seed_session.execute(
                        _select(LLMConfig).where(LLMConfig.usage_name == usage_name)
                    )
                    if existing.scalar_one_or_none() is None:
                        _seed_session.add(LLMConfig(
                            usage_name=usage_name,
                            provider="groq",
                            fallback=True,
                            label_he=label_he,
                        ))
                await _seed_session.commit()

            # Clean up stale eval runs left over from a previous crash/restart
            from app.models import EvalRun as _EvalRun
            from datetime import datetime as _dt
            async with async_session_maker() as _es:
                _stale = (await _es.execute(
                    __import__("sqlalchemy").select(_EvalRun).where(_EvalRun.status == "running")
                )).scalars().all()
                for _r in _stale:
                    _r.status = "failed"
                    _r.error = "interrupted by server restart"
                    _r.finished_at = _dt.utcnow()
                if _stale:
                    await _es.commit()
                    print(f"Marked {len(_stale)} stale eval run(s) as failed.")

            # Perf: ANN indexes for pgvector similarity search (cosine distance).
            # Without these, every `ORDER BY embedding.cosine_distance(...)` does a
            # full sequential scan + sort over the table — the cost grows linearly
            # with the data and shows up directly in bot response time. HNSW keeps
            # retrieval fast as the knowledge base grows.
            # Best-effort + per-index transaction: a build failure (e.g. an older
            # pgvector without HNSW) must not abort startup, so each runs on its own
            # connection and is swallowed on error. IF NOT EXISTS makes it a no-op
            # on every restart after the first successful build.
            from sqlalchemy import text as _vtext
            _VECTOR_INDEXES = [
                ("ix_knowledge_chunks_embedding_hnsw", "knowledge_chunks"),
                ("ix_memory_notes_embedding_hnsw",     "memory_notes"),
                ("ix_lessons_learned_embedding_hnsw",  "lessons_learned"),
                ("ix_decisions_embedding_hnsw",        "decisions"),
            ]
            for _idx_name, _tbl in _VECTOR_INDEXES:
                try:
                    async with engine.begin() as _vconn:
                        # A parallel build allocates its workspace in /dev/shm,
                        # which the Railway Postgres container caps at 64MB — the
                        # knowledge_chunks build died there with DiskFullError on
                        # every boot (seen 2026-11-10). A serial build uses plain
                        # process memory instead.
                        await _vconn.execute(_vtext("SET LOCAL max_parallel_maintenance_workers = 0"))
                        await _vconn.execute(_vtext(
                            f"CREATE INDEX IF NOT EXISTS {_idx_name} "
                            f"ON {_tbl} USING hnsw (embedding vector_cosine_ops)"
                        ))
                except Exception as _ve:
                    print(f"Warning: could not create vector index {_idx_name}: {_ve}")

            print("Database tables initialized.")
            break
        except Exception as e:
            if attempt < 9:
                print(f"DB connection attempt {attempt + 1}/10 failed: {e}. Retrying in 5s...")
                await asyncio.sleep(5)
            else:
                print(f"DB connection failed after 10 attempts: {e}")
                raise

    # Ensure uploads directory exists
    from pathlib import Path
    Path("uploads").mkdir(exist_ok=True)

    # מערכת לקחים: its own schema, roles and grants (PLAN-lessons-module.md
    # §2.2). Never raises — a lessons failure must not take Shan-AI down.
    from app.services.lessons_schema import ensure_schema as _ensure_lessons_schema
    lessons_gateway_router.SCHEMA_STATUS.update(await _ensure_lessons_schema(engine))
    # Nightly: lessons notifications older than 30 days (owner decision 2026-10-10).
    from app.services.lessons_maintenance import run_nightly as _lessons_nightly
    global _lessons_nightly_task
    _lessons_nightly_task = asyncio.create_task(_lessons_nightly(engine))

    # Warm the fastembed model in the background so the FIRST user question doesn't
    # pay the one-time model load (download + init) inside its own latency budget.
    async def _warm_embeddings():
        try:
            from app.services.embedding_service import embed
            _t = __import__("time").perf_counter()
            await embed("warmup")
            print(f"Embedding model warmed in {int((__import__('time').perf_counter() - _t) * 1000)}ms")
        except Exception as e:
            print(f"Warning: embedding warmup failed: {e}")
    asyncio.create_task(_warm_embeddings())

    # Warm the חדר מבצעים day-cache. The 04:10 prewarm runs once and claims its run
    # key for the whole day, so before this the 🧠 סיכום AI button was cold — and
    # paying a full board scan + Groq call on every press — after any redeploy.
    # Normally this is a single SELECT against mission_report_cache.
    async def _warm_missions_cache():
        try:
            from app.database import async_session_maker
            from app.services import missions_report_service as mrs
            async with async_session_maker() as session:
                loaded = await mrs.load_caches_from_db(session)
                if loaded.get("summary"):
                    print("חדר מבצעים: day cache restored from DB.")
                    return
                print("חדר מבצעים: no cached summary for today — building it now.")
                await mrs.build_focus_summary(session, force=True, strict=True)
                print("חדר מבצעים: summary cache warmed.")
        except Exception as e:
            # Never fatal: a cold cache only costs latency on the first press, and
            # the hourly watchdog retries. SummaryNotBuilt means the LLM was down.
            from app.services.missions_report_service import SummaryNotBuilt
            if isinstance(e, SummaryNotBuilt):
                print("Warning: חדר מבצעים summary still cold (LLM unavailable) — "
                      "the hourly watchdog will retry.")
            else:
                print(f"Warning: חדר מבצעים cache warmup failed: {e}")
    asyncio.create_task(_warm_missions_cache())

    # Warm the pattern engine: the main dashboard, the patterns page and the
    # projects page all read it, and the first visitor after a deploy used to wait
    # for the whole computation (about two seconds) before the page appeared.
    async def _warm_patterns():
        try:
            from app.database import async_session_maker
            from app.services import pattern_service
            _t = __import__("time").perf_counter()
            async with async_session_maker() as session:
                await pattern_service.compute_cached(session)
            print(f"Pattern engine warmed in {int((__import__('time').perf_counter() - _t) * 1000)}ms")
        except Exception as e:
            print(f"Warning: pattern engine warmup failed: {e}")
    asyncio.create_task(_warm_patterns())

    # One line of lessons-process numbers in the log after each start (counts and
    # days only — lessons_process_metrics). It is how the process can be measured
    # from a session that cannot reach the database.
    async def _log_lessons_process():
        try:
            await asyncio.sleep(45)          # after the warm-ups; nothing waits for it
            from app.database import async_session_maker
            from app.services import lessons_process_metrics
            async with async_session_maker() as session:
                await lessons_process_metrics.snapshot(session)
            from app.services import lessons_project_link    # stage הסכם- אגירת אנרגיה → type, no upload needed
            async with async_session_maker() as session:
                print(f"STORAGE_TYPES aligned: {await lessons_project_link.align_storage_types(session)}", flush=True)
            import json as _json
            from collections import Counter as _Counter
            from app.services import load_engine                 # counts only — placed / why not / flags
            async with async_session_maker() as session:
                _base = await load_engine.snapshot(session)
            if _base["as_of"]:
                _r = load_engine.run(_base)
                print("LOAD_ENGINE " + _json.dumps({
                    "as_of": _base["as_of"].isoformat(), "live": len(_base["projects"]), "placed": _r["placed"],
                    "unplaced": dict(_Counter(u["reason"] for u in _r["unplaced"])),
                    "late_vs_target": len(_r["late"]), "past_due": _r["past_due_n"]}, ensure_ascii=False), flush=True)
                from app.services import load_scenarios               # counts only — how many projects each rule takes
                async with async_session_maker() as session:
                    _sc = await load_scenarios.compute(session)
                print("LOAD_SCENARIOS " + _json.dumps({s["key"]: {"affected": s["affected"], "placed": s["placed"]}
                                                       for s in _sc.get("scenarios", [])}), flush=True)
                from app.services import load_alternatives            # counts only — every anchor × placement
                async with async_session_maker() as session:
                    _alt = await load_alternatives.compute(session)
                print("LOAD_ALTERNATIVES " + _json.dumps(_alt, ensure_ascii=False, default=str), flush=True)
                from app.services import fc_feasibility                # counts only — chance to meet FC
                async with async_session_maker() as session:
                    _ff = await fc_feasibility.compute(session)
                print("FC_FEASIBILITY " + _json.dumps({"portfolio": _ff.get("portfolio"), "by_type": _ff.get("by_type")},
                                                      ensure_ascii=False), flush=True)
            from app.services import load_population             # counts only — who the engine sees, and why not
            async with async_session_maker() as session:
                await load_population.snapshot(session)
            async with async_session_maker() as session:          # P0 fixes in shadow — live pages unchanged
                await load_population.compare_snapshot(session)
            from app.services import forecast_reliability      # same idea, for the projects' forecasts
            async with async_session_maker() as session:
                await forecast_reliability.snapshot(session)
            from app.services import load_baseline               # what the planned load page can stand on
            async with async_session_maker() as session:
                await load_baseline.snapshot(session)
            # the summary cards: which of the file's formulas could be re-run (a card
            # whose formula could not opens no project list) — labels and formulas only
            import json as _json
            from app.services import exec_summary
            async with async_session_maker() as session:
                if await exec_summary.reread_if_unresolved(session):
                    print("exec_summary: re-read the master file — more summary cards now open their projects")
                summary = await exec_summary.latest(session) or {}
            print("EXEC_SUMMARY_CARDS " + _json.dumps(
                {"sheet": summary.get("sheet"), "cards": [
                    {"label": k.get("label"), "value": k.get("value"), "formula": k.get("formula"),
                     "listed": None if k.get("ids") is None else len(k["ids"]), "rule": k.get("rule")}
                    for k in summary.get("kpis") or []]}, ensure_ascii=False), flush=True)
        except Exception as e:
            print(f"Warning: lessons process metrics failed: {e}")
    asyncio.create_task(_log_lessons_process())

    # Migrate user passwords (set default for users without password_hash)
    try:
        from app.database import async_session_maker
        async with async_session_maker() as session:
            await migrate_user_passwords(session)
    except Exception as e:
        print(f"Warning: User password migration failed: {e}")

    # Fill in "עדיין סיסמת ברירת המחדל?" for users that predate the column.
    # One bcrypt verify each, so it runs in the background — a cold flag only
    # means the 🔓 badge is missing for a minute, never a failed startup.
    async def _backfill_password_flags():
        try:
            from app.database import async_session_maker
            from app.utils.migrations import backfill_password_is_default
            async with async_session_maker() as session:
                await backfill_password_is_default(session)
        except Exception as e:
            print(f"Warning: password default-flag backfill failed: {e}")
    asyncio.create_task(_backfill_password_flags())

    # Learned answer rules: drop the ones the quality gate rejects (idempotent).
    async def _tidy_learned_rules():
        try:
            from app.database import async_session_maker
            from app.services.optimization_service import tidy_stored_instructions
            async with async_session_maker() as session:
                before, after = await tidy_stored_instructions(session)
            print(f"Learned rules tidy: {before} → {after}")
        except Exception as e:
            print(f"Warning: learned rules tidy failed: {e}")
    asyncio.create_task(_tidy_learned_rules())

    # Start Telegram bot — polling locally, webhook on Railway. A failed start
    # (one network blip to api.telegram.org at boot) used to leave the bot dead
    # until the next deploy, with the site itself green (2026-10-10). It now
    # retries in the background until it is up.
    if not await _start_telegram_bot():
        global _telegram_retry_task
        _telegram_retry_task = asyncio.create_task(_retry_telegram_start())

    # Start eval-loop nightly cron (03:00 UTC) + abbrev sync (03:30 UTC)
    try:
        from app.services.eval_cron import start_scheduler as start_eval_scheduler
        start_eval_scheduler()
    except Exception as e:
        logger.error(f"Eval cron scheduler failed to start: {e}", exc_info=True)

@app.on_event("shutdown")
async def shutdown():
    """Gracefully stop the Telegram bot."""
    try:
        try:
            await telegram_bot.application.updater.stop()
        except Exception:
            pass
        # NEVER delete the webhook here. The registration is global to the bot
        # token, not to this container: on a Railway deploy the new container
        # boots and registers the webhook while the old one is still shutting
        # down, so a deleteWebhook on the way out wipes the registration the
        # new container just made — the site stays up, the deploy goes green
        # and the bot is silent until someone restarts it by hand.
        await telegram_bot.stop()
        print("Telegram bot stopped (webhook left registered on purpose).")
    except Exception as e:
        print(f"Error stopping bot: {e}")
        logger.error(f"Telegram bot shutdown error: {e}")
    try:
        from app.services.eval_cron import stop_scheduler as stop_eval_scheduler
        stop_eval_scheduler()
    except Exception:
        pass


@app.get("/favicon.ico", include_in_schema=False)
@app.get("/apple-touch-icon.png", include_in_schema=False)
@app.get("/apple-touch-icon-precomposed.png", include_in_schema=False)
async def site_icon(request: Request):
    """The tab / home-screen icon (the logo's emblem). Browsers ask for these at
    the site root on every first visit; they used to get a 404 each time."""
    from fastapi.responses import FileResponse

    name = "favicon.ico" if request.url.path.endswith(".ico") else "apple-touch-icon.png"
    return FileResponse(f"static/{name}", headers={"Cache-Control": "public, max-age=604800"})


@app.get("/")
async def root(request: Request):
    """Redirect to login or dashboard depending on authentication."""
    from app.utils.session import verify_token

    token = request.cookies.get("access_token")
    if token and verify_token(token):
        return RedirectResponse(url="/dashboard/", status_code=303)   # the route itself — "/dashboard" costs one more redirect
    return RedirectResponse(url="/login", status_code=303)

def _scheduler_running() -> bool:
    from app.services.eval_cron import scheduler_running
    return scheduler_running()


@app.get("/health")
async def health_check():
    """Liveness + build provenance.

    The commit is the answer to "is my code actually deployed?" — without it a
    404 on a new route is indistinguishable from a route that was never added.
    """
    import datetime as _dt

    started = getattr(app.state, "started_at", None)
    return {
        "status": "healthy",
        "service": "shan-ai-api",
        "commit": (settings.RAILWAY_GIT_COMMIT_SHA or settings.BUILD_COMMIT_SHA or "unknown")[:12],
        "branch": settings.RAILWAY_GIT_BRANCH or "unknown",
        "deployment_id": settings.RAILWAY_DEPLOYMENT_ID or "unknown",
        "started_at": started.isoformat() + "Z" if started else None,
        "uptime_seconds": (
            int((_dt.datetime.utcnow() - started).total_seconds()) if started else None
        ),
        # False = no digest, no overdue alerts, no weekly report: the scheduler
        # failed to start for weeks with the site green and nothing saying so.
        "scheduler_running": _scheduler_running(),
    }

@app.get("/api/v1/status")
async def api_status():
    return {
        "api": "operational",
        "database": "configured",
        "pgvector": "available"
    }

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000)
