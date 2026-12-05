"""Send a scheduled report only when it carries news (user decision 05/12/2026).

Rule for every gated report: always on the weekly day, otherwise only when the
content fingerprint differs from the last one sent to that user (or an extra
trigger fires, e.g. a mission due tomorrow). Fingerprints are pure functions;
the only DB access is the last-sent loader/saver below.
"""

import hashlib
import json
import logging
from datetime import date, datetime, timedelta
from typing import Any, Iterable

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Mission, Project, ReportFingerprint

logger = logging.getLogger(__name__)

# Report kinds — the only spelling of these keys.
KIND_MISSIONS_DIGEST = "missions_digest"
KIND_PROJECT_REPORT = "project_report"
KIND_USER_REPORT = "user_report"

# 0=Sun … 6=Sat (the schedule tables' convention). Sunday = start of the work week.
WEEKLY_DOW_SUN = 0

# Project fields whose change counts as news. The weekly-update text and
# "לטיפול" change on nearly every master upload, so they are left out.
PROJECT_CHANGE_FIELDS = ("stage", "estimated_finish_date", "manager", "risks")


def _hash(obj: Any) -> str:
    raw = json.dumps(obj, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def mission_fingerprint(missions: Iterable[Mission]) -> str:
    """What the owner sees changing: added/removed, title, status, quadrant, due date."""
    rows = sorted(
        (m.id, m.title or "", m.status or "", bool(m.is_urgent), bool(m.is_important),
         m.due_date.isoformat() if m.due_date else "")
        for m in missions
    )
    return _hash(rows)


def has_due_tomorrow(missions: Iterable[Mission], today: date) -> bool:
    tomorrow = today + timedelta(days=1)
    return any(m.due_date == tomorrow for m in missions)


def project_fingerprint(rows: Iterable[tuple]) -> str:
    """rows: (id, *PROJECT_CHANGE_FIELDS) per active project."""
    return _hash(sorted(tuple("" if v is None else str(v) for v in r) for r in rows))


def data_fingerprint(data: Any) -> str:
    return _hash(data)


def should_send(fingerprint: str, last_fingerprint: str | None,
                is_weekly_day: bool, extra_trigger: bool = False) -> bool:
    """Weekly day → always. Otherwise only on news."""
    return is_weekly_day or extra_trigger or fingerprint != last_fingerprint


def dow_sun(d: date) -> int:
    """Python weekday (0=Mon) → 0=Sun … 6=Sat."""
    return (d.weekday() + 1) % 7


# ── DB access (loader / saver) ─────────────────────────────────────────────

async def load_active_project_rows(session: AsyncSession) -> list[tuple]:
    cols = [Project.id] + [getattr(Project, f) for f in PROJECT_CHANGE_FIELDS]
    return [tuple(r) for r in (await session.execute(
        select(*cols).where(Project.is_active.is_(True))
    )).all()]


async def last_fingerprint(session: AsyncSession, user_id: int, kind: str) -> str | None:
    try:
        return await session.scalar(
            select(ReportFingerprint.fingerprint).where(
                ReportFingerprint.user_id == user_id,
                ReportFingerprint.report_kind == kind,
            )
        )
    except Exception as e:
        # Fail-open: a duplicate report beats a silently missing one.
        logger.warning(f"report_gate: load failed for {user_id}/{kind}: {e}")
        await session.rollback()
        return None


async def record_sent(session: AsyncSession, user_id: int, kind: str, fingerprint: str) -> None:
    try:
        stmt = pg_insert(ReportFingerprint).values(
            user_id=user_id, report_kind=kind, fingerprint=fingerprint, sent_at=datetime.utcnow(),
        )
        await session.execute(stmt.on_conflict_do_update(
            index_elements=["user_id", "report_kind"],
            set_={"fingerprint": stmt.excluded.fingerprint, "sent_at": stmt.excluded.sent_at},
        ))
        await session.commit()
    except Exception as e:
        logger.warning(f"report_gate: save failed for {user_id}/{kind}: {e}")
        await session.rollback()
