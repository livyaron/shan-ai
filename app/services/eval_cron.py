"""Nightly cron for the eval loop. 03:00 UTC kicks off run_cycle with a system user."""

import logging
from typing import Optional

logger = logging.getLogger(__name__)


def format_eval_summary(cur: dict, prev: Optional[dict], newly_failing: list) -> str:
    """Hebrew Telegram summary of a completed eval run vs the previous one."""
    rate = round(cur["n_pass"] / cur["n_probes"] * 100) if cur["n_probes"] else 0
    lines = [
        f"‏\U0001f9ea סיכום eval שבועי ({cur['started_at']})",
        f"‏הצלחה: {cur['n_pass']}/{cur['n_probes']} ({rate}%)",
    ]
    if prev and prev.get("n_probes"):
        prev_rate = round(prev["n_pass"] / prev["n_probes"] * 100)
        arrow = "\U0001f4c8" if rate >= prev_rate else "\U0001f4c9"
        lines.append(f"‏{arrow} ריצה קודמת: {prev_rate}%")
    if newly_failing:
        lines.append("‏❌ נכשלו הפעם:")
        lines.extend(f"‏• {q}" for q in newly_failing[:10])
    return "\n".join(lines)

_scheduler = None


# The Israeli work week. NOT "sun-thu": APScheduler counts mon=0..sun=6, so that
# range is inverted and CronTrigger raises — which aborted start_scheduler before
# sch.start() and silently left every job below unscheduled (found 2026-11-11).
WORK_WEEK = "sun,mon,tue,wed,thu"


# The three unattended gold-eval jobs (nightly repair loop, 6-hourly batch,
# Sunday summary) are OFF (user decision 2026-11-12). The first night the
# scheduler actually ran, the nightly loop spent the whole Groq day budget
# (200K tokens) by 05:50 and the bot answered from the fallback provider all
# morning. By design it cannot fit: every failing question re-answers the entire
# gold set twice per repair attempt, its judge scores 0 whenever the judge call
# itself fails, and gold answers are fixed text about project fields that change
# with every weekly master file. A manual run from /eval still works.
EVAL_JOBS_ENABLED = False


def scheduler_running() -> bool:
    return _scheduler is not None and _scheduler.running


def start_scheduler() -> None:
    global _scheduler
    if _scheduler is not None:
        return
    try:
        from apscheduler.schedulers.asyncio import AsyncIOScheduler
        from apscheduler.triggers.cron import CronTrigger
    except Exception as e:
        logger.warning(f"eval_cron: APScheduler not available ({e}); cron disabled")
        return

    sch = AsyncIOScheduler(timezone="UTC")
    if EVAL_JOBS_ENABLED:
        sch.add_job(_nightly_run, CronTrigger(hour=3, minute=0), id="eval_nightly", replace_existing=True)
    sch.add_job(
        _weekly_report_run,
        CronTrigger(day_of_week="thu", hour=17, minute=0, timezone="Asia/Jerusalem"),
        id="weekly_report",
        replace_existing=True,
    )
    sch.add_job(
        _project_report_cron,
        "interval", minutes=15,
        id="project_report_cron", replace_existing=True,
    )
    if EVAL_JOBS_ENABLED:
        sch.add_job(
            _weekly_eval_summary,
            CronTrigger(day_of_week="sun", hour=7, minute=0, timezone="Asia/Jerusalem"),
            id="weekly_eval_summary", replace_existing=True,
        )
        sch.add_job(_batch_eval_run, "interval", hours=6, id="batch_eval", replace_existing=True)
    # Retry decisions that were queued when all LLM providers were exhausted.
    sch.add_job(_pending_queue_run, "interval", minutes=5,
                id="pending_queue", replace_existing=True)
    # Operations room: morning digest (work week only) + overdue alerts.
    sch.add_job(
        _missions_daily_digest,
        CronTrigger(day_of_week=WORK_WEEK, hour=7, minute=0, timezone="Asia/Jerusalem"),
        id="missions_daily_digest", replace_existing=True,
    )
    sch.add_job(_missions_overdue_check, "interval", minutes=30,
                id="missions_overdue_check", replace_existing=True)
    # 04:10 — build the day's XLSX + AI focus summary once and cache them, so the
    # 07:10 send and every button press all day are served from memory instead of
    # re-scanning the board and re-calling Groq.
    sch.add_job(
        _missions_daily_prewarm,
        # Every day, not sun-thu: a Friday press used to be a guaranteed cold build.
        CronTrigger(hour=4, minute=10, timezone="Asia/Jerusalem"),
        id="missions_daily_prewarm", replace_existing=True,
    )
    # Safety net for the prewarm: a container recycle, a Groq hiccup at 04:10, or a
    # day the cron never got to all leave the board cold, and nothing used to notice.
    # This rebuilds only when today's summary is genuinely missing.
    sch.add_job(
        _missions_cache_watchdog, "interval", hours=1,
        id="missions_cache_watchdog", replace_existing=True,
    )
    # 07:10 (not 07:00): keeps the XLSX off the digest's heels so the two documents
    # don't land together. Sundays only (user decision 05/12/2026) — on other days
    # the prepared file is one button press away.
    sch.add_job(
        _missions_daily_xlsx,
        CronTrigger(day_of_week="sun", hour=7, minute=10, timezone="Asia/Jerusalem"),
        id="missions_daily_xlsx", replace_existing=True,
    )
    # Second brain: drip-regenerate dirty project dossiers (K per cycle,
    # hash-gated — protects the Groq TPD budget; see dossier_service).
    sch.add_job(_dossier_drip, "interval", minutes=15,
                id="dossier_drip", replace_existing=True)
    # Second brain phase 3: nightly fact extraction + pending expiry.
    # 01:15 UTC — away from the 03:00 eval nightly and the 6h batch-eval slots.
    sch.add_job(_memory_extraction_run, CronTrigger(hour=1, minute=15),
                id="memory_extraction", replace_existing=True)
    # Second brain phase 3: weekly batched review digest for admins.
    sch.add_job(
        _memory_weekly_digest,
        CronTrigger(day_of_week="sun", hour=7, minute=30, timezone="Asia/Jerusalem"),
        id="memory_weekly_digest", replace_existing=True,
    )
    # Second brain (Option D): nightly rolling conversation summaries.
    sch.add_job(_session_summaries_run, CronTrigger(hour=0, minute=45),
                id="session_summaries", replace_existing=True)
    # Learning from 👎 + the users' own words: turns the day's negative feedback into
    # learned answering rules (__global_instructions__, synonyms). Up to 50 logs →
    # ≤6 small LLM calls a night; it used to run only from the dashboard button.
    sch.add_job(_feedback_optimization_run, CronTrigger(hour=2, minute=30),
                id="feedback_optimization", replace_existing=True)
    sch.start()
    _scheduler = sch
    logger.info("eval_cron: scheduler started (%d jobs; gold-eval jobs %s)",
                len(sch.get_jobs()), "on" if EVAL_JOBS_ENABLED else "off")
    logger.info("eval_cron: weekly_report job registered (Thu 17:00 Asia/Jerusalem)")
    logger.info("eval_cron: project_report_cron job registered (every 15 min)")
    logger.info("eval_cron: missions_daily_digest job registered (Sun-Thu 07:00 Asia/Jerusalem)")
    logger.info("eval_cron: missions_overdue_check job registered (every 30 min, sends 07-20 IL)")
    logger.info("eval_cron: missions_daily_prewarm job registered (daily 04:10 Asia/Jerusalem)")
    logger.info("eval_cron: missions_cache_watchdog job registered (hourly)")
    logger.info("eval_cron: missions_daily_xlsx job registered (Sun 07:10 Asia/Jerusalem)")


def stop_scheduler() -> None:
    global _scheduler
    if _scheduler is None:
        return
    try:
        _scheduler.shutdown(wait=False)
    except Exception as e:
        logger.warning(f"eval_cron: shutdown error: {e}")
    _scheduler = None


async def _nightly_run() -> None:
    """Run a per-question cycle owned by user_id=None (system)."""
    from app.database import async_session_maker
    from app.services.per_question_loop_service import run_cycle

    async with async_session_maker() as s:
        try:
            await run_cycle(s, user_id=None)
        except Exception as e:
            logger.exception(f"eval_cron nightly run failed: {e}")


async def _batch_eval_run() -> None:
    """Judge-only batch of gold questions (spaced to avoid Groq rate-limit bursts)."""
    from app.database import async_session_maker
    from app.services.per_question_loop_service import run_cycle

    async with async_session_maker() as s:
        try:
            await run_cycle(s, user_id=None, repair=False, batch=8)
        except Exception as e:
            logger.exception(f"batch_eval run failed: {e}")


async def _pending_queue_run() -> None:
    """Retry decisions queued during LLM provider exhaustion (every 5 min)."""
    from app.services.pending_queue_service import process_pending_queue
    try:
        await process_pending_queue()
    except Exception as e:
        logger.exception(f"pending_queue run failed: {e}")


async def _dossier_drip() -> None:
    """Regenerate a small batch of dirty project dossiers (every 15 min)."""
    from app.services.dossier_service import process_dirty_dossiers
    try:
        await process_dirty_dossiers()
    except Exception as e:
        logger.exception(f"dossier_drip run failed: {e}")


async def _memory_extraction_run() -> None:
    """Nightly auto-extraction of durable facts from recent messages (01:15 UTC)."""
    from app.services.extraction_service import run_extraction
    try:
        await run_extraction()
    except Exception as e:
        logger.exception(f"memory_extraction run failed: {e}")


async def _memory_weekly_digest() -> None:
    """Weekly admin digest of auto-extracted facts (Sun 07:30 IL)."""
    from app.services.extraction_service import send_weekly_digest
    try:
        await send_weekly_digest()
    except Exception as e:
        logger.exception(f"memory_weekly_digest run failed: {e}")


async def _feedback_optimization_run() -> None:
    """Nightly learning from negative answer feedback (02:30 UTC)."""
    from app.database import async_session_maker
    from app.services.optimization_service import run_optimization
    try:
        async with async_session_maker() as s:
            result = await run_optimization(s)
        logger.info("feedback_optimization: %s — %s logs, %s instructions",
                    result.get("status"), result.get("logs_processed"),
                    result.get("instructions_collected", 0))
        # Quality gate on the whole stored list, nightly — also catches rules an
        # admin added by hand and runs when no new instruction triggered a merge.
        from app.services.optimization_service import tidy_stored_instructions
        async with async_session_maker() as s:
            before, after = await tidy_stored_instructions(s)
        logger.info("feedback_optimization: rules tidy %d → %d", before, after)
    except Exception as e:
        logger.exception(f"feedback_optimization run failed: {e}")


async def _session_summaries_run() -> None:
    """Nightly rolling conversation summaries (00:45 UTC)."""
    from app.services.session_summary_service import run_daily_summaries
    try:
        await run_daily_summaries()
    except Exception as e:
        logger.exception(f"session_summaries run failed: {e}")


async def _missions_daily_digest() -> None:
    """Operations room morning digest — per-owner active missions (Sun-Thu 07:00 IL)."""
    from app.database import async_session_maker
    from app.models import User, RoleEnum
    from app.services.telegram_polling import telegram_bot
    from app.services import missions_menu_service as oms

    bot = (telegram_bot.application.bot
           if telegram_bot.application and telegram_bot.application.bot else None)
    if bot is None:
        logger.warning("missions_daily_digest: bot not available, skipping")
        return

    manager_roles = {RoleEnum.DEPARTMENT_MANAGER, RoleEnum.DEPUTY_DIVISION_MANAGER, RoleEnum.DIVISION_MANAGER}
    from app.services import report_gate as rg

    today = oms.today_il()
    is_weekly_day = rg.dow_sun(today) == rg.WEEKLY_DOW_SUN
    async with async_session_maker() as session:
        counts, board_overdue = await oms.get_board_counts(session)
        board_open = sum(counts.values())
        owner_ids = await oms.get_users_with_active_missions(session)
        for owner_id in owner_ids:
            try:
                owner = await session.get(User, owner_id)
                if not owner or not owner.telegram_id:
                    continue
                missions, _total = await oms.query_missions(session, owner_id=owner_id, page=0)
                if not missions:
                    continue
                # Sunday always; other days only when his missions changed or one is
                # due tomorrow (board totals and date countdowns don't count).
                fp = rg.mission_fingerprint(missions)
                last = await rg.last_fingerprint(session, owner_id, rg.KIND_MISSIONS_DIGEST)
                if not rg.should_send(fp, last, is_weekly_day,
                                      extra_trigger=rg.has_due_tomorrow(missions, today)):
                    continue
                totals = (board_open, board_overdue) if owner.role in manager_roles else None
                await bot.send_message(
                    chat_id=owner.telegram_id,
                    text=oms.format_digest(missions, board_totals=totals),
                    parse_mode="HTML",
                    reply_markup=oms.build_digest_keyboard(missions),
                )
                await rg.record_sent(session, owner_id, rg.KIND_MISSIONS_DIGEST, fp)
            except Exception as e:
                logger.error(f"missions_daily_digest: send failed for user {owner_id}: {e}")


async def _missions_daily_prewarm() -> None:
    """Build the day's XLSX + AI focus summary into cache (Sun-Thu 04:10 IL).

    Costs one Groq call each, once a day. Everything after this — the 07:10 send,
    the Telegram buttons, the web downloads — is a cache hit.
    """
    from app.database import async_session_maker
    from app.services import job_guard
    from app.services import missions_menu_service as oms
    from app.services import missions_report_service as mrs

    async with async_session_maker() as session:
        if not await job_guard.claim(session, "missions_daily_prewarm", oms.today_il().isoformat()):
            return
        result = await mrs.prewarm_daily(session)
    logger.info(f"missions_daily_prewarm: report={result['report']} summary={result['summary']}")


async def _missions_cache_watchdog() -> None:
    """Rebuild today's AI summary when it is missing (hourly, 07:00-20:00 IL).

    The 04:10 prewarm claims its run key for the whole day, so it cannot retry
    itself: a restart after it — or a Groq rate-limit during it — used to leave
    the 🧠 סיכום AI button paying a full board scan + LLM call on every press for
    the rest of the day. This is the only thing that closes that hole.
    """
    from datetime import datetime as _dt
    from zoneinfo import ZoneInfo
    from app.database import async_session_maker
    from app.services import missions_report_service as mrs

    if not (7 <= _dt.now(tz=ZoneInfo("Asia/Jerusalem")).hour <= 20):
        return

    # Only the summary is worth an unattended Groq call — the XLSX is a much rarer
    # press and rebuilds cheaply on demand.
    async with async_session_maker() as session:
        try:
            if await mrs.is_summary_warm(session):
                return
            logger.info("missions_cache_watchdog: today's summary is cold — rebuilding")
            await mrs.build_focus_summary(session, force=True, strict=True)
            logger.info("missions_cache_watchdog: summary rebuilt")
        except mrs.SummaryNotBuilt:
            logger.warning(
                "missions_cache_watchdog: LLM still unavailable — will retry next hour"
            )
        except Exception as e:
            logger.exception(f"missions_cache_watchdog failed: {e}")


async def _missions_daily_xlsx() -> None:
    """Send the prepared board report to the war-room operators (Sun 07:10 IL)."""
    from io import BytesIO
    from app.database import async_session_maker
    from app.services.telegram_polling import telegram_bot
    from app.services import job_guard
    from app.services import missions_menu_service as oms
    from app.services import missions_report_service as mrs

    bot = (telegram_bot.application.bot
           if telegram_bot.application and telegram_bot.application.bot else None)
    if bot is None:
        logger.warning("missions_daily_xlsx: bot not available, skipping")
        return

    async with async_session_maker() as session:
        # Without this, a redeploy overlapping 07:10 double-sends the file and
        # double-burns the daily Groq budget.
        if not await job_guard.claim(session, "missions_daily_xlsx", oms.today_il().isoformat()):
            return

        recipients = await mrs.list_war_room_operators(session)
        if not recipients:
            logger.info("missions_daily_xlsx: no war-room operators to send to")
            return

        try:
            # Cache hit from the 04:10 prewarm; only builds here if that job was
            # skipped or the process restarted since.
            payload, filename, generated_at = await mrs.build_report_bytes(session)
        except Exception as e:
            logger.exception(f"missions_daily_xlsx: report build failed: {e}")
            return

        caption = ("‏📊 <b>דוח חדר מבצעים — בוקר טוב</b>\n"
                   "סיכום ותובנות · משימות פתוחות · משימות סגורות\n"
                   f"<i>נכון ל-{generated_at}</i>")
        for user in recipients:
            try:
                # Same bytes for everyone — the report is always board-wide.
                await bot.send_document(
                    chat_id=user.telegram_id,
                    document=BytesIO(payload),
                    filename=filename,
                    caption=caption,
                    parse_mode="HTML",
                )
            except Exception as e:
                logger.error(f"missions_daily_xlsx: send failed for user {user.id}: {e}")


async def _missions_overdue_check() -> None:
    """Alert owners of newly-overdue missions (every 30 min, sends only 07:00-20:00 IL, Sun-Thu)."""
    from zoneinfo import ZoneInfo
    from datetime import datetime as _dt
    from app.database import async_session_maker
    from app.services.telegram_polling import telegram_bot
    from app.services import missions_menu_service as oms

    now_il = _dt.now(tz=ZoneInfo("Asia/Jerusalem"))
    if not (7 <= now_il.hour < 20):
        return
    if now_il.weekday() in (4, 5):  # Friday, Saturday
        return

    bot = (telegram_bot.application.bot
           if telegram_bot.application and telegram_bot.application.bot else None)
    if bot is None:
        return

    async with async_session_maker() as session:
        missions = await oms.query_overdue_unnotified(session)
        for m in missions:
            try:
                owner = m.owner
                if not owner or not owner.telegram_id:
                    continue
                import html as _html
                fire = "🔥 " if (m.is_urgent and m.is_important) else ""
                await bot.send_message(
                    chat_id=owner.telegram_id,
                    text=(
                        f"‏{fire}⚠️ <b>משימה באיחור</b>\n"
                        f"<b>{_html.escape(m.title or '')}</b>\n"
                        f"📅 תאריך היעד היה {oms.format_due(m.due_date)}.\n"
                        f"עדכן סטטוס או תאריך בחדר המבצעים — /missions"
                    ),
                    parse_mode="HTML",
                )
                # Mark as notified only after a successful send so failures retry
                m.overdue_notified_at = _dt.utcnow()
                await session.commit()
            except Exception as e:
                logger.error(f"missions_overdue_check: alert failed for mission {m.id}: {e}")


async def _weekly_report_run() -> None:
    """Send weekly reports to all active users (Thursday 17:00 Israel time)."""
    from app.services.weekly_report_service import send_weekly_reports_cron
    from app.services.telegram_polling import telegram_bot
    if telegram_bot.application and telegram_bot.application.bot:
        await send_weekly_reports_cron(telegram_bot.application.bot)
    else:
        logger.warning("weekly_report_run: bot not available, skipping")


async def _project_report_cron() -> None:
    """Check project report schedules and send due reports (runs every 15 min)."""
    from zoneinfo import ZoneInfo
    from datetime import datetime, timedelta
    from app.database import async_session_maker
    from app.models import ProjectReportSchedule, User
    from app.services.project_report_service import auto_send_project_report
    from app.services.telegram_polling import telegram_bot
    from sqlalchemy import select

    tz_il = ZoneInfo("Asia/Jerusalem")
    now_il = datetime.now(tz=tz_il)
    # Python weekday(): 0=Mon…6=Sun → remap to 0=Sun…6=Sat
    current_dow_sun = (now_il.weekday() + 1) % 7
    current_hour    = now_il.hour
    current_minute  = now_il.minute

    from app.services import report_gate as rg

    project_rows: list[tuple] | None = None   # loaded once, only if an every-day schedule is due
    async with async_session_maker() as session:
        schedules = (await session.execute(
            select(ProjectReportSchedule).where(ProjectReportSchedule.enabled == True)
        )).scalars().all()

        bot = (telegram_bot.application.bot
               if telegram_bot.application and telegram_bot.application.bot else None)

        for sched in schedules:
            if sched.day_of_week is not None and sched.day_of_week != current_dow_sun:
                continue
            if sched.hour_il != current_hour:
                continue
            if not (sched.minute_il <= current_minute < sched.minute_il + 15):
                continue
            if sched.last_sent_at:
                if (datetime.utcnow() - sched.last_sent_at) < timedelta(minutes=30):
                    continue

            user = await session.get(User, sched.user_id)
            if not user:
                continue

            # "Every day" schedule: Sunday always, other days only when a project's
            # stage / target / manager / risks changed. A fixed-day schedule is weekly.
            fp = None
            if sched.day_of_week is None:
                if project_rows is None:
                    project_rows = await rg.load_active_project_rows(session)
                fp = rg.project_fingerprint(project_rows)
                last = await rg.last_fingerprint(session, user.id, rg.KIND_PROJECT_REPORT)
                if not rg.should_send(fp, last, current_dow_sun == rg.WEEKLY_DOW_SUN):
                    continue

            logger.info(f"project_report_cron: sending report for user {user.id} ({user.username})")
            ok = await auto_send_project_report(user, session, bot)
            if ok:
                sched.last_sent_at = datetime.utcnow()
                await session.commit()
                if fp is not None:
                    await rg.record_sent(session, user.id, rg.KIND_PROJECT_REPORT, fp)

        # ── User report schedules ─────────────────────────────────────
        for sched in schedules:
            if not sched.ur_enabled:
                continue
            if sched.ur_dow is not None and sched.ur_dow != current_dow_sun:
                continue
            if sched.ur_hour_il != current_hour:
                continue
            if not (sched.ur_minute_il <= current_minute < sched.ur_minute_il + 15):
                continue
            if sched.ur_last_sent_at:
                if (datetime.utcnow() - sched.ur_last_sent_at) < timedelta(minutes=30):
                    continue

            user = await session.get(User, sched.user_id)
            if not user or not user.telegram_id:
                continue

            from app.services.weekly_report_service import (
                generate_report_for_user, send_report_to_user, _gather_raw_data,
            )
            # "Every day" schedule: Sunday always, other days only when the user's
            # decisions / pending approvals changed (checked before any LLM call).
            ur_fp = None
            if sched.ur_dow is None:
                ur_fp = rg.data_fingerprint(await _gather_raw_data(user, session))
                last = await rg.last_fingerprint(session, user.id, rg.KIND_USER_REPORT)
                if not rg.should_send(ur_fp, last, current_dow_sun == rg.WEEKLY_DOW_SUN):
                    continue
            logger.info(f"project_report_cron: sending user report for user {user.id} ({user.username})")
            try:
                sections = await generate_report_for_user(user, session, sent_via="cron")
                if bot:
                    await send_report_to_user(bot, user.telegram_id, sections)
                sched.ur_last_sent_at = datetime.utcnow()
                await session.commit()
                if ur_fp is not None:
                    await rg.record_sent(session, user.id, rg.KIND_USER_REPORT, ur_fp)
            except Exception as exc:
                logger.error(f"user_report_cron failed for user {user.id}: {exc}")


async def _weekly_eval_summary() -> None:
    """Sunday 07:00 IL: judge-only eval over the gold set + admin Telegram summary."""
    from sqlalchemy import select
    from app.database import async_session_maker
    from app.models import EvalRun, User, RoleEnum
    from app.services.per_question_loop_service import run_cycle
    from app.services.telegram_polling import telegram_bot

    async with async_session_maker() as s:
        try:
            cycle_res = await run_cycle(s, user_id=None, repair=False)
        except Exception as e:
            logger.exception(f"weekly_eval_summary run failed: {e}")
            return

        # Extract newly-failing questions from cycle results
        newly_failing = []
        try:
            if cycle_res and isinstance(cycle_res, dict) and "results" in cycle_res:
                newly_failing = [
                    r.get("question", "")
                    for r in cycle_res["results"]
                    if r.get("status") in ("unfixable", "error") and r.get("question")
                ]
        except Exception as extract_err:
            logger.warning(f"Failed to extract newly_failing from cycle_res: {extract_err}")
            newly_failing = []

        runs = (await s.execute(
            select(EvalRun)
            .where(EvalRun.status == "completed")
            .order_by(EvalRun.id.desc())
            .limit(2)
        )).scalars().all()
        if not runs:
            return

        cur = {
            "n_probes": runs[0].n_probes,
            "n_pass": runs[0].n_pass,
            "started_at": runs[0].started_at.strftime("%d/%m"),
        }
        prev = (
            {"n_probes": runs[1].n_probes, "n_pass": runs[1].n_pass}
            if len(runs) > 1 else None
        )

        msg = format_eval_summary(cur, prev, newly_failing=newly_failing)

        admins = (await s.execute(
            select(User).where(
                User.role == RoleEnum.DIVISION_MANAGER,
                User.telegram_id.isnot(None),
            )
        )).scalars().all()

        bot = (
            telegram_bot.application.bot
            if telegram_bot.application and telegram_bot.application.bot
            else None
        )
        if bot:
            for a in admins:
                try:
                    await bot.send_message(chat_id=a.telegram_id, text=msg)
                except Exception as e:
                    logger.warning(f"weekly_eval_summary: send to {a.id} failed: {e}")
