"""Dashboard router - HTML metrics and analytics for Shan-AI."""

import json
import random
import string
import secrets
import logging
import os
import uuid
from datetime import datetime, timedelta
from fastapi import APIRouter, Depends, HTTPException, Request, Form, UploadFile, File
from fastapi.responses import HTMLResponse, RedirectResponse, JSONResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, func, or_, exists, update, delete, desc, true

from app.services.job_titles import neutral_title
from app.database import get_db_session
from app.models import Decision, User, DecisionTypeEnum, DecisionStatusEnum, RoleEnum, DecisionDistribution, DistributionTypeEnum, DistributionStatusEnum, DecisionFeedback, DecisionRaciRole, RaciRoleEnum, LessonLearned, Message, KnowledgeFile, QueryLog, RACISuggestion, RACISuggestionStatusEnum, RACIRule, ReportHistory, Mission, MissionUpdate, MissionDueChange
from app.routers.login import get_current_user
from app.services import dashboard_domains
from app.services import user_access
from app.config import settings as _cfg

logger = logging.getLogger(__name__)


def _generate_code(length: int = 6) -> str:
    return "".join(random.choices(string.ascii_uppercase + string.digits, k=length))

def _generate_token() -> str:
    return secrets.token_hex(16)

_ROLE_HIERARCHY = {
    "division_manager": 1,
    "deputy_division_manager": 2,
    "department_manager": 3,
    "project_manager": 4,
}

router = APIRouter(prefix="/dashboard", tags=["dashboard"])
templates = Jinja2Templates(directory="app/templates")
# ?v=<commit> on the page's own scripts: a deploy must reach the browser, not a
# cached copy of last week's file (2026-10-16: new scenes rendered nothing until
# the old station_scenes.js fell out of the cache).
templates.env.globals["asset_v"] = (_cfg.RAILWAY_GIT_COMMIT_SHA or _cfg.BUILD_COMMIT_SHA or "dev")[:12]


def _can_edit(decision: Decision, user: User) -> bool:
    """Check if user can edit decision's content (summary, action, type)."""
    return user.is_admin or decision.submitter_id == user.id


def _can_change_status(decision: Decision, user: User, my_raci_roles: dict = None) -> bool:
    """Check if user can change decision's status."""
    if user.is_admin:
        return True
    # User is RACI A (Accountable) for this decision
    if my_raci_roles and my_raci_roles.get(decision.id) == "A":
        return True
    return False


def _can_delete(decision: Decision, user: User) -> bool:
    """Check if user can delete decision."""
    return user.is_admin or decision.submitter_id == user.id


def _can_toggle_relevance(decision: Decision, user: User, my_raci_roles: dict | None = None) -> bool:
    """Check if user can toggle is_relevant (submitter, RACI A, or admin)."""
    if user.is_admin:
        return True
    if decision.submitter_id == user.id:
        return True
    if my_raci_roles and my_raci_roles.get(decision.id) == "A":
        return True
    return False


async def _pending_approvals_count(user_id: int, session: AsyncSession) -> int:
    """Count decisions awaiting approval by this user (where user is RACI A)."""
    from app.models import DecisionRaciRole, RaciRoleEnum

    # Subquery: decisions where user is RACI A
    subq = select(DecisionRaciRole.decision_id).where(
        DecisionRaciRole.user_id == user_id,
        DecisionRaciRole.role == RaciRoleEnum.ACCOUNTABLE,
    )

    result = await session.execute(
        select(func.count()).select_from(Decision)
        .where(Decision.id.in_(subq))
        .where(Decision.status == DecisionStatusEnum.PENDING)
    )
    return result.scalar() or 0


DASHBOARD_SCOPE_COOKIE = "dash_scope"   # שלי / כל האגף, remembered per browser
DASHBOARD_DAYS = 7          # the daily sparkline window, zero-filled so every day shows


async def _dashboard_stats(current_user: User, session: AsyncSession,
                           scope: str = dashboard_domains.MINE) -> dict:
    """Everything the main dashboard shows. The page renders it once and
    `/dashboard/live` re-serves it as JSON, so the two can never disagree.

    scope "all" widens decisions for an admin only — the decisions page shows
    everyone else just the decisions they are involved in, and this page must
    not become a way around that. The personal rows (pending approvals, RACI,
    written) stay personal in both scopes."""
    uid = current_user.id
    decisions_all = scope == dashboard_domains.ALL and bool(current_user.is_admin)

    # Subquery: decisions distributed to this user
    _dist_sent = exists(
        select(DecisionDistribution.id).where(
            DecisionDistribution.decision_id == Decision.id,
            DecisionDistribution.user_id == uid,
        )
    )
    # Subquery: decisions where user has RACI role
    _raci_assigned = exists(
        select(DecisionRaciRole.id).where(
            DecisionRaciRole.decision_id == Decision.id,
            DecisionRaciRole.user_id == uid,
        )
    )
    _involved = true() if decisions_all else or_(Decision.submitter_id == uid, _dist_sent, _raci_assigned)

    # --- Counts by type ---
    type_counts_q = await session.execute(
        select(Decision.type, func.count().label("cnt"))
        .where(_involved)
        .group_by(Decision.type)
    )
    type_counts = {row.type.value: row.cnt for row in type_counts_q}

    # --- Counts by status ---
    status_counts_q = await session.execute(
        select(Decision.status, func.count().label("cnt"))
        .where(_involved)
        .group_by(Decision.status)
    )
    status_counts = {row.status.value: row.cnt for row in status_counts_q}

    # --- Average feedback score ---
    avg_feedback_q = await session.execute(
        select(func.avg(Decision.feedback_score))
        .where(_involved)
        .where(Decision.feedback_score.isnot(None))
    )
    avg_feedback = avg_feedback_q.scalar()
    avg_feedback = round(float(avg_feedback), 2) if avg_feedback else None

    # --- Total decisions & all users ---
    total_decisions = sum(type_counts.values())
    total_users_q = await session.execute(select(func.count()).select_from(User))
    total_users = total_users_q.scalar()

    # --- Last 7 days (zero-filled: a quiet day is a point on the line, not a gap) ---
    today = datetime.utcnow().date()
    first_day = today - timedelta(days=DASHBOARD_DAYS - 1)
    week_ago = datetime.combine(first_day, datetime.min.time())
    daily_q = await session.execute(
        select(
            func.date_trunc("day", Decision.created_at).label("day"),
            func.count().label("cnt")
        )
        .where(_involved)
        .where(Decision.created_at >= week_ago)
        .group_by("day")
        .order_by("day")
    )
    by_day = {row.day.date(): row.cnt for row in daily_q.all()}
    days = [first_day + timedelta(days=i) for i in range(DASHBOARD_DAYS)]
    daily_labels = [d.strftime("%d/%m") for d in days]
    daily_data = [by_day.get(d, 0) for d in days]

    # --- Recent decisions (last 10) ---
    recent_q = await session.execute(
        select(Decision, User.username)
        .join(User, Decision.submitter_id == User.id)
        .where(_involved)
        .order_by(Decision.created_at.desc())
        .limit(10)
    )
    recent_rows = recent_q.all()
    recent_decisions = [
        {
            "id": d.id,
            "type": d.type.value,
            "status": d.status.value,
            "summary": d.summary,
            "username": username,
            "created_at": d.created_at.strftime("%d/%m/%Y %H:%M") if d.created_at else "—",
            "feedback_score": d.feedback_score,
        }
        for d, username in recent_rows
    ]

    # --- Decisions per role ---
    role_q = await session.execute(
        select(User.role, func.count(Decision.id).label("cnt"))
        .join(Decision, Decision.submitter_id == User.id)
        .where(User.role.isnot(None))
        .where(_involved)
        .group_by(User.role)
    )
    role_counts = {row.role.value: row.cnt for row in role_q}

    # --- Pending approvals (decisions waiting for this user's approval) ---
    pending_approvals = await _pending_approvals_count(uid, session)

    # --- Decisions by RACI role (for current user) ---
    raci_counts_q = await session.execute(
        select(DecisionRaciRole.role, func.count().label("cnt"))
        .where(DecisionRaciRole.user_id == uid)
        .group_by(DecisionRaciRole.role)
    )
    raci_counts = {row.role.value: row.cnt for row in raci_counts_q}

    # --- Decisions written by current user ---
    written_count_q = await session.execute(
        select(func.count()).select_from(Decision)
        .where(Decision.submitter_id == uid)
    )
    written_count = written_count_q.scalar() or 0

    type_labels_he = {
        "info": "מידע",
        "normal": "רגיל",
        "critical": "קריטי",
        "uncertain": "לא ודאי",
    }
    status_labels_he = {
        "pending": "ממתין",
        "approved": "מאושר",
        "rejected": "נדחה",
        "executed": "בוצע",
    }

    return {
        "total_decisions": total_decisions,
        "total_users": total_users,
        "avg_feedback": avg_feedback,
        "type_counts": type_counts,
        "status_counts": status_counts,
        "daily_labels": daily_labels,
        "daily_data": daily_data,
        "week_total": sum(daily_data),
        "recent_decisions": recent_decisions,
        "role_counts": role_counts,
        "type_labels_he": type_labels_he,
        "status_labels_he": status_labels_he,
        "pending_approvals": pending_approvals,
        "raci_counts": raci_counts,
        "written_count": written_count,
        # the other three stations on the page (missions / projects / lessons)
        "scope": scope,
        "decisions_all": decisions_all,
        "stations": await dashboard_domains.all_domains(session, DASHBOARD_DAYS, current_user, scope),
    }


@router.get("/", response_class=HTMLResponse)
async def dashboard(
    request: Request,
    session: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
    scope: str | None = None,
):
    scope = dashboard_domains.resolve_scope(scope, request.cookies.get(DASHBOARD_SCOPE_COOKIE),
                                            bool(current_user.is_admin))
    stats = await _dashboard_stats(current_user, session, scope)
    response = templates.TemplateResponse("dashboard.html", {
        "request": request,
        "current_user": current_user,
        "scope_labels": dashboard_domains.SCOPES,
        "can_create": await dashboard_domains.create_rights(session, current_user),
        **stats,
    })
    # remembered per browser: the next visit opens on the same switch position
    response.set_cookie(DASHBOARD_SCOPE_COOKIE, scope, max_age=365 * 86400, samesite="lax", httponly=True)
    return response


@router.get("/live")
async def dashboard_live(
    request: Request,
    session: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
    scope: str | None = None,
):
    """The same numbers as the page, polled by it so the counters move without a reload."""
    scope = dashboard_domains.resolve_scope(scope, request.cookies.get(DASHBOARD_SCOPE_COOKIE),
                                            bool(current_user.is_admin))
    stats = await _dashboard_stats(current_user, session, scope)
    stats.pop("type_labels_he")
    stats.pop("status_labels_he")
    stats["server_time"] = datetime.utcnow().isoformat(timespec="seconds")
    return JSONResponse(stats)


# -----------------------------------------------------------------------
# User Management
# -----------------------------------------------------------------------

ROLE_LABELS = {
    "project_manager": "מנהל פרויקט",
    "department_manager": "מנהל מחלקה",
    "deputy_division_manager": "סגן מנהל אגף",
    "division_manager": "מנהל אגף",
    "viewer": "צופה",
}


@router.get("/users", response_class=HTMLResponse)
async def users_page(
    request: Request,
    session: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
    msg: str = None,
    error: str = None,
):
    result = await session.execute(select(User).order_by(User.created_at.desc()))
    users = result.scalars().all()
    pending_approvals = await _pending_approvals_count(current_user.id, session)

    import json as _json
    users_json = _json.dumps([
        {
            "id": u.id,
            "username": u.username,
            "telegram_id": u.telegram_id or "",
            "role": u.role.value if u.role else "",
            "job_title": u.job_title or "",
            "manager_id": u.manager_id or "",
            "responsibilities": u.responsibilities or "",
            "photo_path": u.photo_path or "",
            "avatar_path": u.avatar_path or "",
        }
        for u in users
    ], ensure_ascii=False)

    return templates.TemplateResponse("users.html", {
        "request": request,
        "current_user": current_user,
        "users": users,
        "users_json": users_json,
        "roles": [r.value for r in RoleEnum],
        "role_labels": ROLE_LABELS,
        "msg": msg,
        "error": error,
        "pending_approvals": pending_approvals,
    })


@router.post("/users/create")
async def create_user(
    request: Request,
    username: str = Form(...),
    job_title: str = Form(""),
    role: str = Form(...),
    manager_id: str = Form(""),
    session: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
):
    from app.utils.auth import get_default_password_hash

    if not current_user.is_admin:
        return RedirectResponse("/dashboard/users?error=רק+מנהל+מערכת+רשאי+לבצע+פעולה+זו", status_code=303)

    # Check duplicate username
    existing = await session.scalar(select(User).where(User.username == username))
    if existing:
        return RedirectResponse("/dashboard/users?error=שם+משתמש+כבר+קיים", status_code=303)

    # Generate unique registration code
    for _ in range(10):
        code = _generate_code()
        clash = await session.scalar(select(User).where(User.registration_code == code))
        if not clash:
            break

    user = User(
        username=username,
        password_hash=get_default_password_hash(),
        password_is_default=True,
        job_title=neutral_title(job_title),
        role=RoleEnum(role),
        hierarchy_level=_ROLE_HIERARCHY.get(role),
        manager_id=int(manager_id) if manager_id.strip() else None,
        registration_code=code,
        profile_token=_generate_token(),
    )
    session.add(user)
    await session.commit()
    return RedirectResponse(f"/dashboard/users?msg=משתמש+נוצר+בהצלחה.+קוד+הרשמה:+{code}", status_code=303)


@router.post("/users/{user_id}/toggle-admin")
async def toggle_admin(
    user_id: int,
    session: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
):
    # Viewing who is an admin is open to everyone; CHANGING the flag is
    # admin-only. The template hides the button, this is the real gate.
    if not current_user.is_admin:
        return RedirectResponse(
            "/dashboard/users?error=רק+מנהל+מערכת+יכול+לשנות+הרשאת+מנהל",
            status_code=303,
        )

    user = await session.get(User, user_id)
    if not user:
        return RedirectResponse("/dashboard/users?error=משתמש+לא+נמצא", status_code=303)

    # If removing admin, ensure at least one other admin remains
    if user.is_admin:
        admin_count_q = await session.execute(
            select(func.count()).select_from(User).where(User.is_admin)
        )
        admin_count = admin_count_q.scalar() or 0
        if admin_count <= 1:
            return RedirectResponse(
                "/dashboard/users?error=לא+ניתן+להסיר+את+המנהל+האחרון.+הוסף+מנהל+אחר+תחילה.",
                status_code=303,
            )

    user.is_admin = not user.is_admin
    await session.commit()
    status = "הוגדר כמנהל" if user.is_admin else "הוסר מניהול"
    return RedirectResponse(f"/dashboard/users?msg={user.username}+{status}", status_code=303)


async def _push_keyboard_to_user(user) -> None:
    if not user.telegram_id:
        return
    try:
        from app.services.telegram_polling import telegram_bot, _keyboard_for_user
        bot = telegram_bot.application.bot if telegram_bot and telegram_bot.application else None
        if not bot:
            return
        await bot.send_message(
            chat_id=user.telegram_id,
            text="‏✅ תפקידך עודכן במערכת. התפריט מוצג למטה.",
            reply_markup=_keyboard_for_user(user),
        )
    except Exception:
        logger.warning(f"Could not push keyboard to user {user.id}", exc_info=True)


@router.post("/users/{user_id}/set-role")
async def set_role(
    user_id: int,
    role: str = Form(...),
    session: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
):
    if not current_user.is_admin:
        return RedirectResponse("/dashboard/users?error=רק+מנהל+מערכת+רשאי+לבצע+פעולה+זו", status_code=303)
    user = await session.get(User, user_id)
    if user:
        user.role = RoleEnum(role)
        await session.commit()
        await session.refresh(user)
        await _push_keyboard_to_user(user)
    return RedirectResponse("/dashboard/users?msg=תפקיד+עודכן", status_code=303)


@router.post("/users/{user_id}/delete")
async def delete_user(
    user_id: int,
    session: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
):
    if not current_user.is_admin:
        return RedirectResponse("/dashboard/users?error=רק+מנהל+מערכת+רשאי+לבצע+פעולה+זו", status_code=303)
    user = await session.get(User, user_id)
    if user:
        # Nullify nullable FKs pointing to this user
        await session.execute(update(User).where(User.manager_id == user_id).values(manager_id=None))
        await session.execute(update(KnowledgeFile).where(KnowledgeFile.uploader_id == user_id).values(uploader_id=None))
        await session.execute(update(QueryLog).where(QueryLog.user_id == user_id).values(user_id=None))
        await session.execute(update(Mission).where(Mission.created_by_id == user_id).values(created_by_id=None))
        # owner_id is NOT NULL — reassign the deleted user's missions to the deleting admin
        await session.execute(update(Mission).where(Mission.owner_id == user_id).values(owner_id=current_user.id))
        # Status updates keep their author_name snapshot, so the log survives the deletion
        await session.execute(update(MissionUpdate).where(MissionUpdate.author_id == user_id).values(author_id=None))
        # Same for the target-date history: requested_by / changed_by_name are
        # snapshots, so who asked for a delay outlives the account that asked.
        await session.execute(update(MissionDueChange).where(MissionDueChange.requested_by_id == user_id).values(requested_by_id=None))
        await session.execute(update(MissionDueChange).where(MissionDueChange.changed_by_id == user_id).values(changed_by_id=None))

        # Delete non-nullable FK records referencing this user
        await session.execute(delete(DecisionFeedback).where(DecisionFeedback.user_id == user_id))
        await session.execute(delete(DecisionDistribution).where(DecisionDistribution.user_id == user_id))
        await session.execute(delete(DecisionRaciRole).where(DecisionRaciRole.user_id == user_id))
        await session.execute(delete(Message).where(Message.user_id == user_id))

        # Delete decisions submitted by this user (cascades distributions/raci_roles on those decisions)
        decision_ids_result = await session.execute(select(Decision.id).where(Decision.submitter_id == user_id))
        decision_ids = [row[0] for row in decision_ids_result.fetchall()]
        if decision_ids:
            await session.execute(delete(LessonLearned).where(LessonLearned.decision_id.in_(decision_ids)))
            await session.execute(delete(DecisionFeedback).where(DecisionFeedback.decision_id.in_(decision_ids)))
            await session.execute(delete(DecisionDistribution).where(DecisionDistribution.decision_id.in_(decision_ids)))
            await session.execute(delete(DecisionRaciRole).where(DecisionRaciRole.decision_id.in_(decision_ids)))
            await session.execute(delete(Decision).where(Decision.submitter_id == user_id))

        await session.delete(user)
        await session.commit()
    return RedirectResponse("/dashboard/users?msg=משתמש+נמחק", status_code=303)


@router.post("/users/{user_id}/regen-code")
async def regen_code(
    user_id: int,
    session: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
):
    if not current_user.is_admin:
        return RedirectResponse("/dashboard/users?error=רק+מנהל+מערכת+רשאי+לבצע+פעולה+זו", status_code=303)
    user = await session.get(User, user_id)
    if user:
        for _ in range(10):
            code = _generate_code()
            clash = await session.scalar(select(User).where(User.registration_code == code))
            if not clash:
                break
        user.registration_code = code
        await session.commit()
        return RedirectResponse(f"/dashboard/users?msg=קוד+חדש:+{code}", status_code=303)
    return RedirectResponse("/dashboard/users", status_code=303)


@router.get("/users/{user_id}/qr")
async def user_registration_qr(
    user_id: int,
    session: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
):
    """Return a QR code PNG for the user's Telegram deep-link registration URL."""
    import io
    import qrcode
    from fastapi.responses import StreamingResponse
    from app.config import settings as _settings

    # The code binds a Telegram account to this user — whoever holds it becomes them in the bot.
    if not current_user.is_admin and current_user.id != user_id:
        return JSONResponse({"error": "אין הרשאה"}, status_code=403)
    user = await session.get(User, user_id)
    if not user or not user.registration_code:
        return JSONResponse({"error": "no registration code"}, status_code=404)

    bot_username = _settings.TELEGRAM_BOT_USERNAME.lstrip("@")
    deep_link = f"https://t.me/{bot_username}?start={user.registration_code}"

    qr = qrcode.QRCode(version=1, error_correction=qrcode.constants.ERROR_CORRECT_M, box_size=10, border=4)
    qr.add_data(deep_link)
    qr.make(fit=True)
    img = qr.make_image(fill_color="#0d1117", back_color="white")

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    buf.seek(0)
    return StreamingResponse(buf, media_type="image/png")


NO_TELEGRAM_DEFAULT = ("לא נשמר: למשתמש הזה אין טלגרם, ולכן הסיסמה הראשונית לא תכניס אותו לעולם. "
                       "לחץ \"איפוס סיסמה\" ומסור לו את הסיסמה שתוצג")


@router.post("/users/{user_id}/edit")
async def edit_user(
    user_id: int,
    username: str = Form(...),
    role: str = Form(""),
    job_title: str = Form(""),
    responsibilities: str = Form(""),
    manager_id: str = Form(""),
    password: str = Form(""),
    session: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
):
    from app.utils.auth import DEFAULT_PASSWORD, hash_password, is_default_password

    if not current_user.is_admin and current_user.id != user_id:
        return RedirectResponse("/dashboard/users?error=אין+הרשאה+לערוך+משתמש+זה", status_code=303)

    user = await session.get(User, user_id)
    if not user:
        return RedirectResponse("/dashboard/users?error=משתמש+לא+נמצא", status_code=303)

    # The initial password never opens a session by itself — it sends a Telegram code. A user
    # without Telegram (a shared referent account) given it can never log in (14/12/2026).
    if password.strip() == DEFAULT_PASSWORD and not getattr(user, "telegram_id", None):
        return RedirectResponse("/dashboard/users?error=" + NO_TELEGRAM_DEFAULT.replace(" ", "+"), status_code=303)

    user.username = username
    # A user may edit their own details, never their own role (the form posts it either way).
    if not current_user.is_admin:
        role = ""
    role_changed = bool(role) and (user.role is None or user.role.value != role)
    if role:
        user.role = RoleEnum(role)
        user.hierarchy_level = _ROLE_HIERARCHY.get(role)
    user.job_title = neutral_title(job_title)
    user.responsibilities = responsibilities.strip() or None
    user.manager_id = int(manager_id) if manager_id.strip() else None
    if password.strip():
        user.password_hash = hash_password(password)
        # Keep the 🔓 badge honest: whatever was typed here, it is not 1234
        # unless it literally is.
        user.password_is_default = is_default_password(user.password_hash)
    await session.commit()
    if role_changed:
        await session.refresh(user)
        await _push_keyboard_to_user(user)
    return RedirectResponse("/dashboard/users?msg=פרטי+משתמש+עודכנו", status_code=303)


@router.post("/users/{user_id}/reset-password")
async def reset_password(
    user_id: int,
    session: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
):
    """Generate a new password, store its hash, and return it ONCE.

    This is what "הצג סיסמה קיימת" turns into when passwords are hashed:
    bcrypt cannot hand back the old password, so the admin gets a new one
    instead. The clear text exists only in this response body — never in the
    DB, never in a redirect URL, never in a log line.
    """
    from app.utils.auth import generate_password, hash_password

    if not current_user.is_admin:
        return JSONResponse(
            {"ok": False, "error": "רק מנהל מערכת יכול לאפס סיסמה"}, status_code=403
        )

    user = await session.get(User, user_id)
    if not user:
        return JSONResponse({"ok": False, "error": "משתמש לא נמצא"}, status_code=404)

    new_password = generate_password()
    user.password_hash = hash_password(new_password)
    user.password_is_default = False
    await session.commit()

    # The username, never the password.
    logger.info(f"Password reset for user {user.username} by admin {current_user.username}")
    return JSONResponse({"ok": True, "username": user.username, "password": new_password})


# -----------------------------------------------------------------------
# Photo / Avatar endpoints
# -----------------------------------------------------------------------

PHOTOS_DIR = "static/photos"

@router.post("/users/{user_id}/upload-photo")
async def upload_photo(
    user_id: int,
    file: UploadFile = File(...),
    session: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
):
    if not current_user.is_admin and current_user.id != user_id:
        return JSONResponse({"error": "אין הרשאה"}, status_code=403)

    user = await session.get(User, user_id)
    if not user:
        return JSONResponse({"error": "משתמש לא נמצא"}, status_code=404)

    os.makedirs(PHOTOS_DIR, exist_ok=True)

    ext = os.path.splitext(file.filename or "photo.jpg")[1].lower() or ".jpg"
    filename = f"user_{user_id}_{uuid.uuid4().hex[:8]}{ext}"
    filepath = os.path.join(PHOTOS_DIR, filename)

    content = await file.read()
    with open(filepath, "wb") as f:
        f.write(content)

    # Remove old photo file if exists
    if user.photo_path:
        old = user.photo_path.lstrip("/")
        if os.path.exists(old):
            os.remove(old)

    user.photo_path = f"/static/photos/{filename}"
    user.avatar_path = None  # reset avatar when photo changes
    await session.commit()
    return JSONResponse({"ok": True, "photo_url": user.photo_path})


@router.get("/users/{user_id}/avatar-prompt")
async def get_avatar_prompt(
    user_id: int,
    session: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
):
    """Generate a personalized caricature style prompt for the user via Groq."""
    user = await session.get(User, user_id)
    if not user:
        return JSONResponse({"error": "משתמש לא נמצא"}, status_code=404)

    role_labels = {
        "project_manager": "מנהל פרויקט",
        "department_manager": "מנהל מחלקה",
        "deputy_division_manager": "סגן מנהל אגף",
        "division_manager": "מנהל אגף",
        "viewer": "צופה",
    }
    role_he = role_labels.get(user.role.value, user.role.value) if user.role else "לא מוגדר"

    user_block = f"""שם: {user.username}
תפקיד: {role_he}
תואר: {user.job_title or '—'}
תחומי אחריות: {user.responsibilities or '—'}"""

    system = """אתה יוצר קריקטורות ואווטארים מצחיקים לאנשי ארגון.
כתוב פרומפט קצר ומצחיק באנגלית (3-5 משפטים) לאווטאר קריקטורי של האדם,
בהתאם לתפקידו ואחריותיו. כלול: סגנון ויזואלי (cartoon/manga/comic),
תכונות מוגזמות שמתאימות לתפקיד, ואקססוריז מצחיקים שמייצגים את תחומי העבודה.
השב רק בפרומפט עצמו, ללא הסברים."""

    try:
        from app.services.llm_router import llm_chat
        prompt = await llm_chat(
            "dashboard_analysis",
            messages=[
                {"role": "system", "content": system},
                {"role": "user", "content": user_block},
            ],
            max_tokens=200,
            temperature=0.8,
        )
        return JSONResponse({"prompt": prompt.strip()})
    except Exception as e:
        fallback = f"Cartoon caricature of {user.username}, a {user.job_title or role_he}, exaggerated friendly features, comic book style, colorful, fun and professional"
        return JSONResponse({"prompt": fallback})


def _apply_avatar_style(img, style: str):
    """Apply OpenCV visual style. style: cartoon|sketch|manga|watercolor|neon|vintage"""
    import cv2
    import numpy as np

    if style == "sketch":
        gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
        inv = 255 - gray
        blur = cv2.GaussianBlur(inv, (21, 21), 0)
        sketch = cv2.divide(gray, 255 - blur, scale=256.0)
        return cv2.cvtColor(sketch, cv2.COLOR_GRAY2BGR)

    if style == "manga":
        gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
        gray = cv2.equalizeHist(gray)
        edges = cv2.adaptiveThreshold(gray, 255, cv2.ADAPTIVE_THRESH_MEAN_C, cv2.THRESH_BINARY, 7, 2)
        bilateral = cv2.bilateralFilter(img, 9, 150, 150)
        return cv2.bitwise_and(bilateral, cv2.cvtColor(edges, cv2.COLOR_GRAY2BGR))

    if style == "watercolor":
        color = img.copy()
        for _ in range(3):
            color = cv2.bilateralFilter(color, d=15, sigmaColor=80, sigmaSpace=80)
        hsv = cv2.cvtColor(color, cv2.COLOR_BGR2HSV).astype(np.float32)
        hsv[:, :, 1] = np.clip(hsv[:, :, 1] * 1.4, 0, 255)
        return cv2.cvtColor(hsv.astype(np.uint8), cv2.COLOR_HSV2BGR)

    if style == "neon":
        color = cv2.bilateralFilter(img, 9, 200, 200)
        hsv = cv2.cvtColor(color, cv2.COLOR_BGR2HSV).astype(np.float32)
        hsv[:, :, 1] = np.clip(hsv[:, :, 1] * 2.0, 0, 255)
        hsv[:, :, 2] = np.clip(hsv[:, :, 2] * 1.2, 0, 255)
        return cv2.cvtColor(hsv.astype(np.uint8), cv2.COLOR_HSV2BGR)

    if style == "vintage":
        gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
        sepia = np.zeros_like(img)
        sepia[:, :, 0] = np.clip(gray * 0.74, 0, 255)
        sepia[:, :, 1] = np.clip(gray * 0.93, 0, 255)
        sepia[:, :, 2] = np.clip(gray * 1.01, 0, 255)
        return sepia.astype(np.uint8)

    # Default: cartoon
    color = img.copy()
    for _ in range(4):
        color = cv2.bilateralFilter(color, d=9, sigmaColor=250, sigmaSpace=250)
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    gray = cv2.medianBlur(gray, 7)
    edges = cv2.adaptiveThreshold(gray, 255, cv2.ADAPTIVE_THRESH_MEAN_C, cv2.THRESH_BINARY, 9, 2)
    return cv2.bitwise_and(color, cv2.cvtColor(edges, cv2.COLOR_GRAY2BGR))


@router.post("/users/{user_id}/generate-avatar")
async def generate_avatar(
    user_id: int,
    prompt: str = Form(""),
    session: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
):
    if not current_user.is_admin and current_user.id != user_id:
        return JSONResponse({"error": "אין הרשאה"}, status_code=403)

    user = await session.get(User, user_id)
    if not user or not user.photo_path:
        return JSONResponse({"error": "יש להעלות תמונה תחילה"}, status_code=400)

    try:
        import cv2

        photo_path = user.photo_path.lstrip("/")
        img = cv2.imread(photo_path)
        if img is None:
            return JSONResponse({"error": "לא ניתן לקרוא את התמונה"}, status_code=400)

        cartoon = _apply_avatar_style(img, prompt.lower())

        os.makedirs(PHOTOS_DIR, exist_ok=True)
        avatar_filename = f"avatar_{user_id}_{uuid.uuid4().hex[:8]}.jpg"
        avatar_path_full = os.path.join(PHOTOS_DIR, avatar_filename)
        cv2.imwrite(avatar_path_full, cartoon, [cv2.IMWRITE_JPEG_QUALITY, 90])

        # Don't save to DB yet — return preview URL, frontend will call save-avatar
        return JSONResponse({"ok": True, "avatar_url": f"/static/photos/{avatar_filename}", "filename": avatar_filename})

    except ImportError:
        return JSONResponse({"error": "opencv לא מותקן — הפעל מחדש את הקונטיינר"}, status_code=500)
    except Exception as e:
        logger.exception("generate_avatar failed")
        return JSONResponse({"error": f"שגיאה: {str(e)[:80]}"}, status_code=500)


@router.post("/users/{user_id}/save-avatar")
async def save_avatar(
    user_id: int,
    filename: str = Form(...),
    session: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
):
    """Commit a generated avatar (by filename) as the user's saved avatar."""
    if not current_user.is_admin and current_user.id != user_id:
        return JSONResponse({"error": "אין הרשאה"}, status_code=403)

    # Security: only allow filenames in photos dir, no path traversal
    if "/" in filename or "\\" in filename or ".." in filename:
        return JSONResponse({"error": "שם קובץ לא חוקי"}, status_code=400)
    if not filename.startswith(f"avatar_{user_id}_"):
        return JSONResponse({"error": "קובץ לא שייך למשתמש זה"}, status_code=403)

    user = await session.get(User, user_id)
    if not user:
        return JSONResponse({"error": "משתמש לא נמצא"}, status_code=404)

    # Remove old avatar file
    if user.avatar_path:
        old = user.avatar_path.lstrip("/")
        new_path = f"static/photos/{filename}"
        if os.path.exists(old) and old != new_path:
            try:
                os.remove(old)
            except OSError:
                pass

    user.avatar_path = f"/static/photos/{filename}"
    await session.commit()
    return JSONResponse({"ok": True})


# -----------------------------------------------------------------------
# AI Analysis endpoints
# -----------------------------------------------------------------------
#
# Two things used to make every ◈ ניתוח AI press slow:
#   1. the panels loaded EVERY matching Decision row into Python just to count
#      them, so the cost grew linearly with the table on each click;
#   2. nothing was cached, so opening the same panel twice cost two Groq calls.
# The helpers below do the counting in SQL and serve repeats from a short-TTL
# cache, with an explicit refresh for when the data has moved.


async def _decision_rollup(session: AsyncSession, where) -> dict:
    """Type/status distributions + feedback average for a decision set, in SQL.

    Replaces hydrating the whole result set just to tally it in a Python loop.
    """
    type_rows = (await session.execute(
        select(Decision.type, func.count()).where(where).group_by(Decision.type)
    )).all()
    status_rows = (await session.execute(
        select(Decision.status, func.count()).where(where).group_by(Decision.status)
    )).all()
    avg_fb, n_fb = (await session.execute(
        select(func.avg(Decision.feedback_score), func.count(Decision.feedback_score))
        .where(where, Decision.feedback_score > 0)
    )).one()

    type_counts = {(t.value if t else "unknown"): n for t, n in type_rows}
    status_counts = {(st.value if st else "unknown"): n for st, n in status_rows}
    return {
        "total": sum(type_counts.values()),
        "type_counts": type_counts,
        "status_counts": status_counts,
        # avg() comes back as Decimal on Postgres.
        "avg_feedback": round(float(avg_fb), 1) if avg_fb is not None else None,
        "n_feedback": n_fb or 0,
    }


async def _recent_decision_lines(session: AsyncSession, where, limit: int, with_status: bool) -> list[str]:
    """The newest N decision summaries, fetched with a LIMIT instead of sorted in Python."""
    rows = (await session.execute(
        select(Decision.type, Decision.status, Decision.summary)
        .where(where, Decision.summary.isnot(None), Decision.summary != "")
        .order_by(Decision.created_at.desc())
        .limit(limit)
    )).all()
    out = []
    for t, st, summary in rows:
        tag = (t.value if t else "unknown").upper()
        prefix = f"[{tag}][{st.value if st else 'unknown'}]" if with_status else f"[{tag}]"
        out.append(f"{prefix} {summary}")
    return out


async def _recent_feedback_notes(session: AsyncSession, where, limit: int) -> list[str]:
    """The newest N feedback notes. Newest-first: stale notes are the least useful."""
    rows = (await session.execute(
        select(Decision.feedback_notes)
        .where(where, Decision.feedback_notes.isnot(None), Decision.feedback_notes != "")
        .order_by(Decision.created_at.desc())
        .limit(limit)
    )).scalars().all()
    return list(rows)


def _parse_ai_json(raw: str) -> dict:
    """Parse the model's JSON, tolerating a ```json fence it sometimes adds anyway."""
    text = (raw or "").strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[-1]
        if text.rstrip().endswith("```"):
            text = text.rstrip()[:-3]
    return json.loads(text)


async def _cached_ai_panel(cache_key: str, refresh: bool, build):
    """Serve an AI panel from the short-TTL cache, or build it once and store it.

    `build` is an async callable returning the payload dict. Errors are never
    cached — a transient Groq outage must not pin a failure for 15 minutes.
    """
    from time import perf_counter
    from app.services import analysis_cache

    if not refresh:
        hit = analysis_cache.get(cache_key)
        if hit is not None:
            logger.info(f"⏱ ai panel [{cache_key}]: hit")
            return JSONResponse({**hit, "cached": True})

    t0 = perf_counter()
    payload = await build()
    logger.info(
        f"⏱ ai panel [{cache_key}]: {'refresh' if refresh else 'miss'}, "
        f"built in {int((perf_counter() - t0) * 1000)}ms"
    )
    payload["generated_at"] = datetime.utcnow().isoformat()
    analysis_cache.put(cache_key, payload)
    return JSONResponse({**payload, "cached": False})


@router.get("/ai-analysis")
async def dashboard_ai_analysis(
    session: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
    refresh: int = 0,
):
    """Analyze the current user's full dashboard — decisions, trends, patterns, recommendations.

    Served from the short-TTL panel cache; `?refresh=1` rebuilds it.
    """
    from fastapi.responses import JSONResponse
    import json as _json
    from datetime import datetime as _dt

    uid = current_user.id

    _dist_sent = exists(
        select(DecisionDistribution.id).where(
            DecisionDistribution.decision_id == Decision.id,
            DecisionDistribution.user_id == uid,
        )
    )
    _involved = or_(Decision.submitter_id == uid, _dist_sent)

    # Everything below is counted in SQL. This used to select every decision the
    # user has ever touched and tally it in Python on each button press.
    rollup = await _decision_rollup(session, _involved)
    total = rollup["total"]
    type_counts = rollup["type_counts"]
    status_counts = rollup["status_counts"]
    avg_fb = rollup["avg_feedback"]
    n_feedback = rollup["n_feedback"]

    submitted = await session.scalar(
        select(func.count()).select_from(Decision)
        .where(_involved, Decision.submitter_id == uid)
    ) or 0
    received_dist = total - submitted
    pending_count = status_counts.get(DecisionStatusEnum.PENDING.value, 0)
    critical_count = type_counts.get(DecisionTypeEnum.CRITICAL.value, 0)

    # 7-day trend
    week_ago = _dt.utcnow() - timedelta(days=7)
    recent_7_count = await session.scalar(
        select(func.count()).select_from(Decision)
        .where(_involved, Decision.created_at >= week_ago)
    ) or 0

    # Pending approvals
    pending_approvals = await _pending_approvals_count(uid, session)

    recent_summaries = await _recent_decision_lines(session, _involved, 6, with_status=True)
    feedback_notes = await _recent_feedback_notes(session, _involved, 4)

    role_labels = {
        "project_manager": "מנהל פרויקט",
        "department_manager": "מנהל מחלקה",
        "deputy_division_manager": "סגן מנהל אגף",
        "division_manager": "מנהל אגף",
        "viewer": "צופה",
    }
    role_he = role_labels.get(current_user.role.value, current_user.role.value) if current_user.role else "לא מוגדר"

    data_block = f"""
משתמש: {current_user.username}
תפקיד: {role_he}
תואר: {current_user.job_title or '—'}

סטטיסטיקות כלליות:
- סה"כ החלטות (כולל שנשלחו אליו): {total}
- הגיש בעצמו: {submitted} | קיבל מאחרים: {received_dist}
- ממתינות לטיפול: {pending_count} | דורשות אישורו: {pending_approvals}
- קריטיות: {critical_count}
- ציון פידבק ממוצע: {avg_fb}/5 מתוך {n_feedback} ציונים

התפלגות לפי סוג: {_json.dumps(type_counts, ensure_ascii=False)}
התפלגות לפי סטטוס: {_json.dumps(status_counts, ensure_ascii=False)}

פעילות 7 ימים אחרונים: {recent_7_count} החלטות

החלטות אחרונות:
{chr(10).join(recent_summaries) if recent_summaries else 'אין'}

משובים שהתקבלו:
{chr(10).join(f'• {n}' for n in feedback_notes[:4]) if feedback_notes else 'אין'}
"""

    system_prompt = """אתה יועץ ניהולי בכיר המנתח את ביצועי קבלת ההחלטות של מנהל בארגון תשתיות חשמל.
נתח את הדשבורד האישי שלו ותן ניתוח עמוק, ישיר ופרקטי.
השב בדיוק כ-JSON תקין עם המבנה:
{
  "sections": [
    {"icon": "📊", "title": "תמונת מצב כוללת", "content": "...", "color": "blue"},
    {"icon": "💪", "title": "מה עובד טוב", "content": "...", "color": "green"},
    {"icon": "⚠️", "title": "נקודות תשומת לב", "content": "...", "color": "yellow"},
    {"icon": "🎯", "title": "המלצות לשיפור מיידי", "content": "...", "color": "purple"}
  ]
}
כל content חייב להיות ספציפי לנתונים — עם מספרים, דפוסים ותובנות אמיתיות. אל תהיה גנרי."""

    async def _build():
        from app.services.llm_router import llm_chat
        raw = await llm_chat(
            "dashboard_analysis",
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": data_block},
            ],
            max_tokens=1500,
            temperature=0.3,
            json_mode=True,
        )
        return _parse_ai_json(raw)

    try:
        return await _cached_ai_panel(f"dashboard:{uid}", bool(refresh), _build)
    except Exception as e:
        logger.warning(f"dashboard ai-analysis failed for user {uid}: {e}")
        return JSONResponse({"error": f"שגיאה בניתוח AI: {str(e)[:100]}"}, status_code=500)


@router.get("/users/{user_id}/ai-analysis")
async def user_ai_analysis(
    user_id: int,
    session: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
    refresh: int = 0,
):
    """Performance analysis for one user. Cached with a short TTL; `?refresh=1` rebuilds."""
    from fastapi.responses import JSONResponse
    import json as _json

    user = await session.get(User, user_id)
    if not user:
        return JSONResponse({"error": "משתמש לא נמצא"}, status_code=404)

    # Counted in SQL — this used to load every decision the user ever submitted,
    # plus every distribution row addressed to them, on each button press.
    _submitted_by = Decision.submitter_id == user_id
    rollup = await _decision_rollup(session, _submitted_by)
    total = rollup["total"]
    type_counts = rollup["type_counts"]
    status_counts = rollup["status_counts"]
    avg_feedback = rollup["avg_feedback"]
    n_feedback = rollup["n_feedback"]

    recent_summaries = await _recent_decision_lines(session, _submitted_by, 5, with_status=False)
    feedback_notes = await _recent_feedback_notes(session, _submitted_by, 5)

    # Distribution participation (decisions sent to this user)
    dist_received = await session.scalar(
        select(func.count()).select_from(DecisionDistribution)
        .where(DecisionDistribution.user_id == user_id)
    ) or 0
    dist_responded = await session.scalar(
        select(func.count()).select_from(DecisionDistribution)
        .where(
            DecisionDistribution.user_id == user_id,
            DecisionDistribution.status != DistributionStatusEnum.PENDING,
        )
    ) or 0

    role_labels = {
        "project_manager": "מנהל פרויקט",
        "department_manager": "מנהל מחלקה",
        "deputy_division_manager": "סגן מנהל אגף",
        "division_manager": "מנהל אגף",
        "viewer": "צופה",
    }
    role_he = role_labels.get(user.role.value, user.role.value) if user.role else "לא מוגדר"

    data_block = f"""
שם: {user.username}
תפקיד: {role_he}
תואר תפקיד: {user.job_title or '—'}

סטטיסטיקות החלטות:
- סה"כ החלטות שהוגשו: {total}
- לפי סוג: {_json.dumps(type_counts, ensure_ascii=False)}
- לפי סטטוס: {_json.dumps(status_counts, ensure_ascii=False)}
- ציון פידבק ממוצע: {avg_feedback}/5 (מתוך {n_feedback} ציונים)

השתתפות בהחלטות שנשלחו אליו: {dist_received} (מגיב ל-{dist_responded})

החלטות אחרונות:
{chr(10).join(recent_summaries) if recent_summaries else 'אין'}

משובים שהתקבלו:
{chr(10).join(f'• {n}' for n in feedback_notes[:5]) if feedback_notes else 'אין'}
"""

    system_prompt = """אתה מנתח ביצועים ארגוני בכיר. נתח את נתוני המשתמש ותן ניתוח מקיף, ישיר ופרקטי.
השב בדיוק כ-JSON תקין עם המבנה הבא (ללא markdown, ללא טקסט מחוץ ל-JSON):
{
  "sections": [
    {"icon": "📊", "title": "פרופיל קבלת החלטות", "content": "...", "color": "blue"},
    {"icon": "💪", "title": "נקודות חוזק", "content": "...", "color": "green"},
    {"icon": "⚠️", "title": "תחומים לשיפור", "content": "...", "color": "yellow"},
    {"icon": "🎯", "title": "המלצות פרקטיות", "content": "...", "color": "purple"}
  ]
}
כל section.content צריך להיות פסקה מלאה בעברית, עם תובנות ספציפיות לנתונים — לא גנריות. אם אין מספיק נתונים, ציין זאת בכנות."""

    async def _build():
        from app.services.llm_router import llm_chat
        raw = await llm_chat(
            "dashboard_analysis",
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": data_block},
            ],
            max_tokens=1500,
            temperature=0.3,
            json_mode=True,
        )
        return {"name": user.username, **_parse_ai_json(raw)}

    try:
        return await _cached_ai_panel(f"user:{user_id}", bool(refresh), _build)
    except Exception as e:
        logger.warning(f"user ai-analysis failed for user {user_id}: {e}")
        return JSONResponse({"error": f"שגיאה בניתוח AI: {str(e)[:100]}"}, status_code=500)


@router.get("/decisions/{decision_id}/ai-analysis")
async def decision_ai_analysis(
    decision_id: int,
    session: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
    refresh: int = 0,
):
    """Deep analysis of one decision. Cached with a short TTL; `?refresh=1` rebuilds.

    The queries here are already bounded to a single decision — the win is not
    re-paying the Groq call every time the panel is reopened.
    """
    from fastapi.responses import JSONResponse

    d = await session.get(Decision, decision_id)
    if not d:
        return JSONResponse({"error": "החלטה לא נמצאה"}, status_code=404)

    submitter = await session.get(User, d.submitter_id)

    # Distribution records
    dist_q = await session.execute(
        select(DecisionDistribution, User.username, User.job_title)
        .join(User, DecisionDistribution.user_id == User.id)
        .where(DecisionDistribution.decision_id == decision_id)
    )
    dist_rows = dist_q.all()
    dist_lines = [
        f"  • {uname} ({jtitle or '—'}) — {dist.distribution_type.value} → {dist.status.value}"
        for dist, uname, jtitle in dist_rows
    ]

    # Feedbacks
    feedbacks_q = await session.execute(
        select(DecisionFeedback, User.username)
        .join(User, DecisionFeedback.user_id == User.id)
        .where(DecisionFeedback.decision_id == decision_id)
        .order_by(DecisionFeedback.created_at.desc())
    )
    feedbacks_rows = feedbacks_q.all()
    feedbacks_lines = [
        f"  • {uname}: ⭐ {fb.score}/5 — {fb.notes or 'ללא הערות'}"
        for fb, uname in feedbacks_rows
    ]

    type_labels = {"info": "מידע", "normal": "רגיל", "critical": "קריטי", "uncertain": "לא ודאי"}
    status_labels = {"pending": "ממתין", "approved": "מאושר", "rejected": "נדחה", "executed": "בוצע"}
    meas_labels = {"MEASURABLE": "מדיד", "PARTIAL": "חלקי", "NOT_MEASURABLE": "לא מדיד"}

    elapsed_days = (
        (d.completed_at - d.created_at).days if d.completed_at else
        (__import__("datetime").datetime.utcnow() - d.created_at).days
    )

    data_block = f"""
מזהה החלטה: #{d.id}
סוג: {type_labels.get(d.type.value, d.type.value)}
סטטוס: {status_labels.get(d.status.value, d.status.value)}
דורש אישור: {'כן' if d.requires_approval else 'לא'}
מדידות: {meas_labels.get(d.measurability or '', d.measurability or '—')}
ימים מאז יצירה: {elapsed_days}

מגיש: {submitter.username if submitter else '—'} ({submitter.role.value if submitter and submitter.role else '—'})

תיאור הבעיה:
{d.problem_description or '—'}

סיכום AI:
{d.summary or '—'}

פעולה מומלצת:
{d.recommended_action or '—'}

הנחות בסיס: {d.assumptions or '[]'}
סיכונים שזוהו: {d.risks or '[]'}

הפצה ({len(dist_rows)} נמענים):
{chr(10).join(dist_lines) if dist_lines else 'לא הופצה'}

משובים מהמשתמשים ({len(feedbacks_rows)} משובים):
{chr(10).join(feedbacks_lines) if feedbacks_lines else 'אין משובים עדיין'}

סיכום פידבק AI: {d.feedback_score}/5 — {d.feedback_notes or 'אין הערות'}
"""

    system_prompt = """אתה מומחה לניהול החלטות ארגוניות. נתח את ההחלטה לעומק ותן הערכה מקצועית ישירה.
שים לב במיוחד למשובים שהתקבלו מהמשתמשים - הם מציינים כיצד ההחלטה עבדה בפועל בשטח.
השב בדיוק כ-JSON תקין עם המבנה הבא (ללא markdown, ללא טקסט מחוץ ל-JSON):
{
  "sections": [
    {"icon": "🔍", "title": "הערכת הסיווג", "content": "...", "color": "blue"},
    {"icon": "✅", "title": "מה בוצע טוב", "content": "...", "color": "green"},
    {"icon": "⚠️", "title": "חולשות וסיכונים שהוחמצו", "content": "...", "color": "yellow"},
    {"icon": "📚", "title": "לקחים והמלצות", "content": "...", "color": "purple"}
  ]
}
כל section.content צריך להיות ניתוח ספציפי לנתונים — לא גנרי. התחשב במשובים שניתנו מהמשתמשים בניתוחך. היה כן גם אם הניתוח שלילי."""

    async def _build():
        from app.services.llm_router import llm_chat
        raw = await llm_chat(
            "dashboard_analysis",
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": data_block},
            ],
            max_tokens=1500,
            temperature=0.3,
            json_mode=True,
        )
        return {"title": f"החלטה #{d.id}", **_parse_ai_json(raw)}

    try:
        return await _cached_ai_panel(f"decision:{decision_id}", bool(refresh), _build)
    except Exception as e:
        logger.warning(f"decision ai-analysis failed for #{decision_id}: {e}")
        return JSONResponse({"error": f"שגיאה בניתוח AI: {str(e)[:100]}"}, status_code=500)


# -----------------------------------------------------------------------
# Decisions Management
# -----------------------------------------------------------------------

TYPE_LABELS_HE = {
    "info": "מידע",
    "normal": "רגיל",
    "critical": "קריטי",
    "uncertain": "לא ודאי",
}
STATUS_LABELS_HE = {
    "pending": "ממתין",
    "approved": "מאושר",
    "rejected": "נדחה",
    "executed": "בוצע",
}
MEASURABILITY_LABELS = {
    "MEASURABLE": "מדיד",
    "PARTIAL": "חלקי",
    "NOT_MEASURABLE": "לא מדיד",
}


def _require_decision_writer(user: User) -> None:
    """Creating a decision is blocked for viewer-role users (mirrors the Telegram rule)."""
    if not user_access.can_write(user):
        raise HTTPException(status_code=403, detail="יצירת החלטות אינה זמינה למשתמשי צפייה")


@router.get("/decisions", response_class=HTMLResponse)
async def decisions_page(
    request: Request,
    session: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
    msg: str = None,
    error: str = None,
    filter_status: str = None,
    filter_type: str = None,
    filter_relevant: str = "yes",
):
    import json as _json

    uid = current_user.id
    _dist_sent = exists(
        select(DecisionDistribution.id).where(
            DecisionDistribution.decision_id == Decision.id,
            DecisionDistribution.user_id == uid,
        )
    )
    _raci_assigned = exists(
        select(DecisionRaciRole.id).where(
            DecisionRaciRole.decision_id == Decision.id,
            DecisionRaciRole.user_id == uid,
        )
    )
    q = (
        select(Decision, User.username.label("submitter_name"))
        .join(User, Decision.submitter_id == User.id)
        .where(or_(Decision.submitter_id == uid, _dist_sent, _raci_assigned))
        .order_by(Decision.created_at.desc())
    )
    if filter_status:
        q = q.where(Decision.status == DecisionStatusEnum(filter_status))
    if filter_type:
        q = q.where(Decision.type == DecisionTypeEnum(filter_type))
    if filter_relevant == "yes":
        q = q.where(Decision.is_relevant == True)
    elif filter_relevant == "no":
        q = q.where(Decision.is_relevant == False)
    # else: show all

    rows = (await session.execute(q)).all()

    # Load RACI counts for all fetched decisions (bulk, single query)
    decision_ids = [d.id for d, _ in rows]
    from app.services.raci_service import get_raci_counts_for_decisions
    raci_counts = await get_raci_counts_for_decisions(decision_ids, session)

    # Load current user's own RACI role per decision (bulk)
    my_raci_q = await session.execute(
        select(DecisionRaciRole.decision_id, DecisionRaciRole.role)
        .where(DecisionRaciRole.decision_id.in_(decision_ids))
        .where(DecisionRaciRole.user_id == uid)
    )
    my_raci_roles = {row.decision_id: row.role.value for row in my_raci_q}

    # Load current user's own feedbacks for all decisions at once
    my_feedbacks_q = await session.execute(
        select(DecisionFeedback).where(DecisionFeedback.user_id == uid)
    )
    my_feedbacks = {fb.decision_id: fb for fb in my_feedbacks_q.scalars().all()}

    # Load RACI A (Accountable) user for each decision (bulk)
    accountable_q = await session.execute(
        select(DecisionRaciRole.decision_id, User.id.label("user_id"), User.username)
        .join(User, DecisionRaciRole.user_id == User.id)
        .where(DecisionRaciRole.decision_id.in_(decision_ids))
        .where(DecisionRaciRole.role == RaciRoleEnum.ACCOUNTABLE)
    )
    accountable_map = {row.decision_id: {"id": row.user_id, "name": row.username} for row in accountable_q}

    from app.services import project_links
    project_labels = await project_links.labels_for(session, {d.project_id for d, _ in rows})

    decisions = []
    for d, submitter_name in rows:
        my_fb = my_feedbacks.get(d.id)
        can_feedback = d.status.value in ("approved", "executed") and d.submitter_id != uid
        can_edit = _can_edit(d, current_user)
        can_change_status = _can_change_status(d, current_user, my_raci_roles)
        can_delete = _can_delete(d, current_user)
        can_edit_raci = current_user.is_admin or d.submitter_id == current_user.id

        # Safely parse JSON fields
        try:
            assumptions = _json.loads(d.assumptions) if d.assumptions else []
        except (ValueError, TypeError):
            assumptions = []

        try:
            risks = _json.loads(d.risks) if d.risks else []
        except (ValueError, TypeError):
            risks = []

        decisions.append({
            "id": d.id,
            "type": d.type.value,
            "status": d.status.value,
            "summary": d.summary or "—",
            "problem_description": d.problem_description or "",
            "recommended_action": d.recommended_action or "",
            "requires_approval": d.requires_approval,
            "assumptions": assumptions,
            "risks": risks,
            "measurability": d.measurability or "",
            "feedback_score": d.feedback_score,
            "feedback_notes": d.feedback_notes or "",
            "submitter_id": d.submitter_id,
            "submitter_name": submitter_name,
            "created_at": d.created_at.strftime("%d/%m/%Y %H:%M") if d.created_at else "—",
            "completed_at": d.completed_at.strftime("%d/%m/%Y %H:%M") if d.completed_at else None,
            "can_feedback": can_feedback,
            "my_feedback_score": my_fb.score if my_fb else None,
            "my_feedback_notes": my_fb.notes or "" if my_fb else "",
            "raci_summary": (
                f"R:{raci_counts[d.id].get('R',0)} A:{raci_counts[d.id].get('A',0)} "
                f"C:{raci_counts[d.id].get('C',0)} I:{raci_counts[d.id].get('I',0)}"
                if d.id in raci_counts else "—"
            ),
            "raci_detail": raci_counts.get(d.id, {}),
            "my_raci_role": my_raci_roles.get(d.id, None),
            "accountable_name": accountable_map.get(d.id, {}).get("name"),
            "accountable_id": accountable_map.get(d.id, {}).get("id"),
            "can_approve": (
                my_raci_roles.get(d.id) == "A"
                and d.submitter_id != uid
                and d.status.value == "pending"
            ) or (
                current_user.is_admin
                and d.submitter_id != uid
                and d.status.value == "pending"
            ),
            "can_edit": can_edit,
            "can_change_status": can_change_status,
            "can_delete": can_delete,
            "can_edit_raci": can_edit_raci,
            "is_relevant":           d.is_relevant,
            "irrelevant_reason":     d.irrelevant_reason or "",
            "irrelevant_at":         d.irrelevant_at.strftime("%d/%m/%Y") if d.irrelevant_at else "",
            "can_toggle_relevance":  _can_toggle_relevance(d, current_user, my_raci_roles),
            "project_id":            d.project_id,
            "project":               project_labels.get(d.project_id),
            "link_text":             project_links.decision_text(d),
        })

    users_q = (await session.execute(select(User).order_by(User.username))).scalars().all()
    users = users_q
    users_json = [
        {"id": u.id, "username": u.username, "job_title": u.job_title or ""}
        for u in users_q
    ]

    pending_approvals = await _pending_approvals_count(current_user.id, session)
    return templates.TemplateResponse("decisions.html", {
        "request": request,
        "current_user": current_user,
        "decisions": decisions,
        "can_create": user_access.can_write(current_user),
        "users": users,
        "users_json": users_json,
        "type_labels": TYPE_LABELS_HE,
        "status_labels": STATUS_LABELS_HE,
        "measurability_labels": MEASURABILITY_LABELS,
        "statuses": [s.value for s in DecisionStatusEnum],
        "types": [t.value for t in DecisionTypeEnum],
        "filter_status": filter_status or "",
        "filter_type": filter_type or "",
        "filter_relevant": filter_relevant,
        "msg": msg,
        "error": error,
        "pending_approvals": pending_approvals,
    })


@router.post("/decisions/analyze", response_class=HTMLResponse)
async def analyze_decision(
    request: Request,
    problem_description: str = Form(...),
    session: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
):
    """Pre-classify, then run AI analysis on a problem description and show a review page."""
    _require_decision_writer(current_user)
    from app.services.claude_service import ClaudeService
    from app.services import embedding_service

    role_str = current_user.role.value if current_user.role else "unknown"
    claude = ClaudeService()

    # --- Step 1: Pre-classify ---
    try:
        classify_result = await claude.classify(problem_description)
        verdict = classify_result.get("verdict", "DECISION")
    except Exception:
        verdict = "DECISION"
        classify_result = {}

    if verdict == "NOT_DECISION":
        return templates.TemplateResponse("decision_review.html", {
            "request": request,
            "current_user": current_user,
            "problem_description": problem_description,
            "mode": "not_decision",
            "ai_reply": classify_result.get("reply", "הטקסט שהוגש אינו נראה כהחלטה ארגונית."),
            "result": None,
        })

    if verdict == "UNCLEAR":
        return templates.TemplateResponse("decision_review.html", {
            "request": request,
            "current_user": current_user,
            "problem_description": problem_description,
            "mode": "unclear",
            "clarifying_question": classify_result.get("clarifying_question", "אנא פרט את ההחלטה."),
            "result": None,
        })

    # --- Step 2: Full analysis ---
    try:
        similar = await embedding_service.get_similar_decisions(session, problem_description)
        past_context = embedding_service.format_past_context(similar)
        result = await claude.analyze(problem_description, role_str, past_context)
    except Exception as e:
        from groq import RateLimitError
        if isinstance(e, RateLimitError) or "429" in str(e) or "rate limit" in str(e).lower():
            msg = "מגבלת קצב Groq הושגה. נסה שוב בעוד מספר שניות."
        else:
            msg = f"שגיאה בניתוח AI: {str(e)[:60]}"
        return RedirectResponse(f"/dashboard/decisions?error={msg}", status_code=303)

    # Get all users for RACI assignment selector
    all_users = (await session.execute(select(User).order_by(User.username))).scalars().all()

    return templates.TemplateResponse("decision_review.html", {
        "request": request,
        "current_user": current_user,
        "problem_description": problem_description,
        "mode": "decision",
        "result": result,
        "all_users": all_users,
    })


@router.post("/decisions/confirm")
async def confirm_decision(
    problem_description: str = Form(...),
    type: str = Form(...),
    summary: str = Form(...),
    recommended_action: str = Form(...),
    requires_approval: str = Form(...),
    assumptions: str = Form("[]"),
    risks: str = Form("[]"),
    measurability: str = Form(""),
    raci_r: str = Form(""),  # Responsible user IDs (comma-separated or empty)
    raci_a: str = Form(""),  # Accountable user IDs
    raci_c: str = Form(""),  # Consulted user IDs
    raci_i: str = Form(""),  # Informed user IDs
    session: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
):
    """Save a pre-analyzed decision after the user reviews and confirms it, including RACI assignments."""
    _require_decision_writer(current_user)
    from app.models import DecisionRaciRole, RaciRoleEnum
    from app.services.raci_service import accountable_error, parse_user_ids

    # The browser checks this too, but a direct POST must not create a decision
    # with no A or several (get_accountable_user_id would pick one arbitrarily).
    raci_error = accountable_error(parse_user_ids(raci_a))
    if raci_error:
        raise HTTPException(status_code=400, detail=raci_error)

    decision = Decision(
        submitter_id=current_user.id,
        type=DecisionTypeEnum(type.lower()),
        status=DecisionStatusEnum.PENDING,
        summary=summary,
        problem_description=problem_description,
        recommended_action=recommended_action,
        requires_approval=requires_approval.lower() in ("true", "1", "yes"),
        assumptions=assumptions,
        risks=risks,
        measurability=measurability,
    )
    session.add(decision)
    await session.commit()

    # Parse RACI assignments
    # Each field is a comma-separated list of user IDs (from form or JavaScript)
    import logging
    logger = logging.getLogger(__name__)
    logger.info(f"Decision #{decision.id} RACI data: R={raci_r}, A={raci_a}, C={raci_c}, I={raci_i}")

    raci_mapping = {
        "R": raci_r,
        "A": raci_a,
        "C": raci_c,
        "I": raci_i,
    }

    _raci_to_dist = {"R": "execution", "C": "info", "I": "info"}
    for role_letter, user_ids_str in raci_mapping.items():
        if user_ids_str and user_ids_str.strip():
            # Parse user IDs (could be "123,456,789" or just "123")
            user_ids = [int(uid.strip()) for uid in user_ids_str.split(",") if uid.strip().isdigit()]
            logger.info(f"Adding {len(user_ids)} users to role {role_letter}: {user_ids}")
            for user_id in user_ids:
                session.add(DecisionRaciRole(
                    decision_id=decision.id,
                    user_id=user_id,
                    role=RaciRoleEnum(role_letter),
                    assigned_by_ai=False,
                ))
                # Create distribution record from RACI assignment
                if role_letter == "A":
                    if user_id == current_user.id:
                        # Accountable = submitter → auto-approve
                        decision.status = DecisionStatusEnum.APPROVED
                        decision.completed_at = datetime.utcnow()
                        logger.info(f"confirm_decision: auto-approved decision #{decision.id} (accountable = submitter)")
                        continue
                    dist_type = DistributionTypeEnum.APPROVAL
                elif role_letter in _raci_to_dist:
                    dist_type = DistributionTypeEnum(_raci_to_dist[role_letter])
                else:
                    continue
                session.add(DecisionDistribution(
                    decision_id=decision.id,
                    user_id=user_id,
                    distribution_type=dist_type,
                    status=DistributionStatusEnum.PENDING,
                    sent_at=datetime.utcnow(),
                ))

    await session.commit()

    # Send Telegram notifications to all users assigned RACI roles
    new_assignments = {}
    for role_letter, user_ids_str in raci_mapping.items():
        if user_ids_str and user_ids_str.strip():
            user_ids = [int(uid.strip()) for uid in user_ids_str.split(",") if uid.strip().isdigit()]
            for user_id in user_ids:
                new_assignments[user_id] = role_letter

    if new_assignments:
        try:
            from app.services.raci_service import notify_changed_raci_users
            await notify_changed_raci_users(decision.id, {}, new_assignments, session)
            logger.info(f"confirm_decision: sent RACI notifications for decision #{decision.id}")
        except Exception as e:
            logger.warning(f"confirm_decision: failed to send notifications: {e}", exc_info=True)

    # Redirect to decisions page
    return RedirectResponse(f"/dashboard/decisions?msg=החלטה+#{decision.id}+נוצרה+בהצלחה", status_code=303)


@router.post("/decisions/{decision_id}/feedback")
async def submit_feedback(
    decision_id: int,
    score: int = Form(...),
    notes: str = Form(""),
    session: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
):
    from fastapi.responses import JSONResponse

    d = await session.get(Decision, decision_id)
    if not d:
        return JSONResponse({"error": "החלטה לא נמצאה"}, status_code=404)
    if d.submitter_id == current_user.id:
        return JSONResponse({"error": "לא ניתן לתת משוב על החלטה שלך"}, status_code=403)
    if score < 1 or score > 5:
        return JSONResponse({"error": "ציון חייב להיות בין 1 ל-5"}, status_code=400)

    # Upsert: one feedback per user per decision
    existing = await session.scalar(
        select(DecisionFeedback)
        .where(DecisionFeedback.decision_id == decision_id)
        .where(DecisionFeedback.user_id == current_user.id)
    )
    if existing:
        existing.score = score
        existing.notes = notes.strip() or None
        existing.created_at = datetime.utcnow()
    else:
        session.add(DecisionFeedback(
            decision_id=decision_id,
            user_id=current_user.id,
            score=score,
            notes=notes.strip() or None,
        ))

    # Update Decision.feedback_score as average of all feedbacks
    await session.flush()
    avg_q = await session.execute(
        select(func.avg(DecisionFeedback.score))
        .where(DecisionFeedback.decision_id == decision_id)
    )
    avg = avg_q.scalar()
    if avg:
        avg_float = float(avg)
        d.feedback_score = round(avg_float)
        if notes.strip() and d.submitter_id == current_user.id:
            d.feedback_notes = notes.strip()
            # Re-embed with feedback context
            try:
                from app.services.embedding_service import embed
                combined = f"{d.problem_description or ''} {d.summary or ''} {d.recommended_action or ''} פידבק: {notes}"
                d.embedding = await embed(combined)
            except Exception:
                pass

    await session.commit()
    avg_float = float(avg) if avg else None
    return JSONResponse({"ok": True, "avg_score": round(avg_float, 1) if avg_float else score})


@router.post("/decisions/{decision_id}/update")
async def update_decision(
    decision_id: int,
    status: str = Form(""),
    summary: str = Form(""),
    recommended_action: str = Form(""),
    type: str = Form(""),
    session: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
):
    d = await session.get(Decision, decision_id)
    if not d:
        return RedirectResponse("/dashboard/decisions?error=החלטה+לא+נמצאה", status_code=303)

    # Check permissions: content fields vs status change
    has_content_changes = any([summary.strip(), recommended_action.strip(), type.strip()])

    if has_content_changes and not _can_edit(d, current_user):
        return RedirectResponse("/dashboard/decisions?error=אין+הרשאה+לעריכת+החלטה+זו", status_code=303)

    if status and not _can_change_status(d, current_user):
        return RedirectResponse("/dashboard/decisions?error=אין+הרשאה+לשינוי+סטטוס", status_code=303)

    if status:
        d.status = DecisionStatusEnum(status)
        if status in ("approved", "rejected", "executed") and not d.completed_at:
            d.completed_at = datetime.utcnow()
    if summary.strip():
        d.summary = summary
    if recommended_action.strip():
        d.recommended_action = recommended_action
    if type.strip():
        d.type = DecisionTypeEnum(type)

    await session.commit()
    return RedirectResponse("/dashboard/decisions?msg=החלטה+עודכנה", status_code=303)


@router.post("/decisions/{decision_id}/project")
async def set_decision_project(
    decision_id: int,
    project_id: str = Form(""),
    session: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
):
    """Link the decision to a master-file project, or clear it (blank). Same
    right as editing its content (admin or submitter)."""
    from app.services import project_links
    d = await session.get(Decision, decision_id)
    if not d:
        return JSONResponse({"detail": "החלטה לא נמצאה"}, status_code=404)
    if not _can_edit(d, current_user):
        return JSONResponse({"detail": "אין הרשאה לעריכת החלטה זו"}, status_code=403)
    pid = int(project_id) if project_id.strip().isdigit() else None
    project = await project_links.resolve(session, pid)
    if pid and project is None:
        return JSONResponse({"detail": "הפרויקט לא נמצא"}, status_code=404)
    d.project_id = project.id if project else None
    await session.commit()
    return JSONResponse({"status": "ok"})


@router.post("/decisions/{decision_id}/delete")
async def delete_decision(
    decision_id: int,
    session: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
):
    d = await session.get(Decision, decision_id)
    if not d:
        return RedirectResponse("/dashboard/decisions?error=החלטה+לא+נמצאה", status_code=303)

    if not _can_delete(d, current_user):
        return RedirectResponse("/dashboard/decisions?error=אין+הרשאה+למחיקת+החלטה+זו", status_code=303)

    await session.execute(delete(LessonLearned).where(LessonLearned.decision_id == decision_id))
    await session.execute(delete(DecisionFeedback).where(DecisionFeedback.decision_id == decision_id))
    await session.execute(delete(DecisionDistribution).where(DecisionDistribution.decision_id == decision_id))
    await session.execute(delete(DecisionRaciRole).where(DecisionRaciRole.decision_id == decision_id))
    await session.execute(delete(RACISuggestion).where(RACISuggestion.decision_id == decision_id))
    await session.delete(d)
    await session.commit()
    return RedirectResponse("/dashboard/decisions?msg=החלטה+נמחקה", status_code=303)


@router.post("/decisions/{decision_id}/status")
async def quick_status_update(
    decision_id: int,
    new_status: str = Form(...),
    rejection_note: str = Form(""),
    session: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
):
    """Quick approve/reject for RACI A users directly from the decisions table."""
    d = await session.get(Decision, decision_id)
    if not d:
        return RedirectResponse("/dashboard/decisions?error=החלטה+לא+נמצאה", status_code=303)

    # Permission: must be RACI A (and not the submitter) or admin
    is_raci_a = await session.scalar(
        select(DecisionRaciRole.id)
        .where(DecisionRaciRole.decision_id == decision_id)
        .where(DecisionRaciRole.user_id == current_user.id)
        .where(DecisionRaciRole.role == RaciRoleEnum.ACCOUNTABLE)
    )
    can_act = (is_raci_a and d.submitter_id != current_user.id) or current_user.is_admin
    if not can_act:
        return RedirectResponse("/dashboard/decisions?error=אין+הרשאה+לשינוי+סטטוס", status_code=303)

    if new_status not in ("approved", "rejected"):
        return RedirectResponse("/dashboard/decisions?error=סטטוס+לא+חוקי", status_code=303)

    d.status = DecisionStatusEnum(new_status)
    if not d.completed_at:
        d.completed_at = datetime.utcnow()
    if new_status == "rejected" and rejection_note.strip():
        d.feedback_notes = rejection_note.strip()

    await session.commit()
    status_he = "אושרה" if new_status == "approved" else "נדחתה"
    return RedirectResponse(f"/dashboard/decisions?msg=החלטה+%23{decision_id}+{status_he}", status_code=303)


@router.post("/decisions/{decision_id}/relevance")
async def toggle_decision_relevance(
    decision_id: int,
    is_relevant: str = Form(...),  # "true" or "false" from HTML hidden input
    reason: str = Form(default=""),
    session: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
):
    """Toggle is_relevant on a decision from the dashboard."""
    from app.services.decision_service import DecisionService
    relevant_bool = is_relevant.lower() == "true"
    svc = DecisionService(session, None)
    success, msg = await svc.set_decision_relevance(decision_id, current_user, relevant_bool, reason)
    if not success:
        return RedirectResponse(f"/dashboard/decisions?error={msg}", status_code=303)
    label = "סומנה+כלא+רלוונטית" if not relevant_bool else "שוחזרה+כרלוונטית"
    return RedirectResponse(f"/dashboard/decisions?msg=החלטה+%23{decision_id}+{label}", status_code=303)


@router.get("/decisions/{decision_id}/feedbacks")
async def get_feedbacks(
    decision_id: int,
    session: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
):
    """Get all feedbacks for a decision."""
    from fastapi.responses import JSONResponse

    feedbacks_q = await session.execute(
        select(DecisionFeedback, User.username)
        .join(User, DecisionFeedback.user_id == User.id)
        .where(DecisionFeedback.decision_id == decision_id)
        .order_by(DecisionFeedback.created_at.desc())
    )
    feedbacks_rows = feedbacks_q.all()

    feedbacks = [
        {
            "username": username,
            "score": fb.score,
            "notes": fb.notes or "",
        }
        for fb, username in feedbacks_rows
    ]

    return JSONResponse({"feedbacks": feedbacks})


# ---------------------------------------------------------------------------
# RACI — get current + save edited assignments
# ---------------------------------------------------------------------------

@router.get("/decisions/{decision_id}/raci")
async def get_raci(
    decision_id: int,
    session: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
):
    """Return current RACI assignments + full user list for the edit modal."""
    from app.models import DecisionRaciRole
    from fastapi.responses import JSONResponse

    logger.info(f"get_raci: decision_id={decision_id}, user_id={current_user.id}")

    # Check decision exists
    d = await session.get(Decision, decision_id)
    if not d:
        logger.info(f"get_raci: Decision {decision_id} not found")
        return JSONResponse({"error": "החלטה לא נמצאה"}, status_code=404)

    # Permission check: only admin or submitter can view RACI for editing
    if not current_user.is_admin and d.submitter_id != current_user.id:
        logger.warning(f"get_raci: Permission denied for user {current_user.id} on decision {decision_id}")
        return JSONResponse({"error": "אין הרשאה לצפות בהקצאת RACI להחלטה זו"}, status_code=403)

    raci_rows = (await session.execute(
        select(DecisionRaciRole, User)
        .join(User, DecisionRaciRole.user_id == User.id)
        .where(DecisionRaciRole.decision_id == decision_id)
    )).all()

    assignments = {
        row.DecisionRaciRole.user_id: row.DecisionRaciRole.role.value
        for row in raci_rows
    }

    all_users = (await session.execute(
        select(User).where(User.role.isnot(None)).order_by(User.username)
    )).scalars().all()

    return JSONResponse({
        "assignments": assignments,
        "users": [
            {"id": u.id, "username": u.username, "job_title": u.job_title or ""}
            for u in all_users
        ],
    })


@router.get("/get-all-users")
async def get_all_users(
    session: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
):
    """Return all active users for RACI table building."""
    from fastapi.responses import JSONResponse

    users = (await session.execute(
        select(User).where(User.role.isnot(None)).order_by(User.username)
    )).scalars().all()

    return JSONResponse({
        "users": [
            {"id": u.id, "username": u.username, "job_title": u.job_title or "", "role": u.role.value if u.role else ""}
            for u in users
        ]
    })


@router.post("/decisions/analyze/preview")
async def analyze_preview(
    request: Request,
    session: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
):
    """
    Combined endpoint: Analyze decision + get RACI suggestions in one JSON response.
    For use by Dashboard modal — returns analysis results + RACI suggestions + all users.
    """
    _require_decision_writer(current_user)
    from fastapi.responses import JSONResponse
    from app.services.claude_service import ClaudeService
    from app.services import embedding_service
    from app.services.raci_service import get_ai_raci_suggestions_from_text

    body = await request.json()
    problem_text = body.get("problem_description", "").strip()

    if not problem_text:
        return JSONResponse({"error": "תיאור בעיה ריק"}, status_code=400)

    try:
        # 1. Pre-classify
        claude = ClaudeService()
        classify_result = await claude.classify(problem_text)
        verdict = classify_result.get("verdict", "DECISION")

        if verdict != "DECISION":
            return JSONResponse({
                "verdict": verdict,
                "message": classify_result.get("reply", "לא זוהתה החלטה"),
                "analysis": None,
                "raci_suggestions": {},
                "users": [],
            })

        # 2. Full AI analysis
        role_str = current_user.role.value if current_user.role else "unknown"
        similar = await embedding_service.get_similar_decisions(session, problem_text)
        past_context = embedding_service.format_past_context(similar)
        result = await claude.analyze(problem_text, role_str, past_context)

        # 3. Get RACI suggestions
        raci_suggestions = await get_ai_raci_suggestions_from_text(problem_text)
        raci_dict = {str(s["user_id"]): s["role"] for s in raci_suggestions}

        # 4. Get all users for dropdown
        all_users = (await session.execute(select(User).order_by(User.username))).scalars().all()
        users_list = [
            {"id": u.id, "username": u.username, "job_title": u.job_title or "", "role": u.role.value if u.role else ""}
            for u in all_users
        ]

        return JSONResponse({
            "verdict": "DECISION",
            "analysis": result,
            "raci_suggestions": raci_dict,
            "users": users_list,
        })

    except Exception as e:
        from groq import RateLimitError
        if isinstance(e, RateLimitError) or "429" in str(e) or "rate limit" in str(e).lower():
            msg = "מגבלת קצב Groq הושגה. נסה שוב בעוד מספר שניות."
        else:
            msg = f"שגיאה בניתוח AI: {str(e)[:60]}"
        return JSONResponse({"error": msg}, status_code=500)


@router.post("/decisions/analyze/raci-suggest")
async def suggest_raci_from_text(
    request: Request,
    session: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
):
    """Get AI RACI suggestions from free-text problem description (before decision is created)."""
    _require_decision_writer(current_user)
    from fastapi.responses import JSONResponse
    from app.services.raci_service import get_ai_raci_suggestions_from_text

    body = await request.json()
    problem_text = body.get("problem_description", "").strip()

    if not problem_text:
        return JSONResponse({"error": "תיאור בעיה ריק"}, status_code=400)

    logger.info(f"suggest_raci_from_text: generating suggestions for {len(problem_text)} chars")

    suggestions = await get_ai_raci_suggestions_from_text(problem_text)
    logger.info(f"suggest_raci_from_text: got {len(suggestions)} suggestions")

    result = {str(s["user_id"]): s["role"] for s in suggestions}
    logger.info(f"suggest_raci_from_text: returning {result}")
    # Return as {user_id: role} dict for easy frontend use
    return JSONResponse({"suggestions": result})


@router.post("/decisions/{decision_id}/raci")
async def save_raci(
    decision_id: int,
    request: Request,
    session: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
):
    """Replace all RACI assignments for a decision with the submitted ones."""
    from app.models import DecisionRaciRole, RaciRoleEnum
    from fastapi.responses import JSONResponse

    logger.info(f"save_raci: START for decision {decision_id}, user {current_user.id}")

    d = await session.get(Decision, decision_id)
    if not d:
        return JSONResponse({"ok": False, "error": "החלטה לא נמצאה"}, status_code=404)

    # Permission check: only admin or submitter can edit RACI
    if not current_user.is_admin and d.submitter_id != current_user.id:
        return JSONResponse({"ok": False, "error": "אין הרשאה לעדכן RACI להחלטה זו"}, status_code=403)

    body = await request.json()
    assignments = body.get("assignments", {})  # {user_id: "R"|"A"|"C"|"I"|""}
    logger.info(f"save_raci: assignments received: {assignments}")

    # Capture existing assignments BEFORE deleting (for diff-based notification)
    existing = (await session.execute(
        select(DecisionRaciRole).where(DecisionRaciRole.decision_id == decision_id)
    )).scalars().all()
    old_assignments: dict[int, str] = {row.user_id: row.role.value for row in existing}
    logger.info(f"save_raci: old_assignments: {old_assignments}")

    for row in existing:
        await session.delete(row)

    # Validate: only one Accountable allowed
    valid_roles = {e.value for e in RaciRoleEnum}
    accountable_users = [uid for uid, role in assignments.items() if role == "A"]
    if len(accountable_users) > 1:
        return JSONResponse({"ok": False, "error": "ניתן להגדיר רק אחראי סמכות אחד (A) להחלטה"}, status_code=400)

    # Insert new ones (skip empty/null roles)
    new_assignments: dict[int, str] = {}
    for user_id_str, role in assignments.items():
        if role not in valid_roles:
            continue
        uid_int = int(user_id_str)
        new_assignments[uid_int] = role
        session.add(DecisionRaciRole(
            decision_id=decision_id,
            user_id=uid_int,
            role=RaciRoleEnum(role),
            assigned_by_ai=False,
        ))

    await session.commit()
    logger.info(f"save_raci: new_assignments: {new_assignments}")

    # Record this correction for learning (creates/updates RACISuggestion)
    try:
        from app.services.raci_service import record_raci_outcome
        final_items = [{"user_id": uid, "role": role} for uid, role in new_assignments.items()]
        await record_raci_outcome(decision_id, final_items)
    except Exception as e:
        logger.warning(f"save_raci: record_raci_outcome failed for decision {decision_id}: {e}")

    # Auto-approve if accountable is the submitter
    try:
        from app.services.raci_service import check_and_auto_approve
        await check_and_auto_approve(decision_id, session)
    except Exception as e:
        logger.warning(f"save_raci: auto-approve failed: {e}")

    # Notify only users whose role changed (or is new)
    logger.info(f"save_raci: about to notify changed RACI users for decision {decision_id}")
    try:
        from app.services.raci_service import notify_changed_raci_users
        await notify_changed_raci_users(decision_id, old_assignments, new_assignments, session)
        logger.info(f"save_raci: notify_changed_raci_users completed for decision {decision_id}")
    except Exception as e:
        logger.warning(f"save_raci: failed to notify users for decision {decision_id}: {e}", exc_info=True)

    logger.info(f"save_raci: COMPLETE for decision {decision_id}")
    return JSONResponse({"ok": True})


@router.get("/decisions/{decision_id}/suggest-distribution")
async def suggest_distribution_api(
    decision_id: int,
    session: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
):
    from fastapi.responses import JSONResponse
    from app.services.distribution_service import suggest_distribution
    d = await session.get(Decision, decision_id)
    if not d:
        return JSONResponse({"error": "not found"}, status_code=404)
    submitter = await session.get(User, d.submitter_id)
    suggestions = await suggest_distribution(d, submitter, session)
    return JSONResponse({
        "suggestions": suggestions,
        "decision_type": d.type.value,
        "ai_powered": True,
    })


@router.post("/decisions/{decision_id}/distribute")
async def distribute_decision(
    decision_id: int,
    request: Request,
    session: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
):
    from app.services.distribution_service import send_distribution
    from app.services.telegram_polling import telegram_bot

    d = await session.get(Decision, decision_id)
    if not d:
        return RedirectResponse("/dashboard/decisions?error=החלטה+לא+נמצאה", status_code=303)

    form = await request.form()
    override_type = form.get("override_type", "")

    # Collect recipients from form: user_{id}_type = info|execution|approval
    recipients = []
    for key, value in form.items():
        if key.startswith("user_") and key.endswith("_type") and value:
            try:
                uid = int(key.split("_")[1])
                recipients.append({"user_id": uid, "dist_type": value})
            except (ValueError, IndexError):
                pass

    if not recipients:
        return RedirectResponse("/dashboard/decisions?error=לא+נבחרו+נמענים", status_code=303)

    submitter = await session.get(User, d.submitter_id)
    bot = telegram_bot.application.bot if telegram_bot.application else None

    sent = await send_distribution(d, submitter, recipients, session, bot, override_type or None)
    return RedirectResponse(f"/dashboard/decisions?msg=ההפצה+נשלחה+ל-{sent}+משתמשים", status_code=303)


@router.get("/decisions/{decision_id}/distribution-status")
async def distribution_status(
    decision_id: int,
    session: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
):
    from fastapi.responses import JSONResponse
    rows = await session.execute(
        select(DecisionDistribution, User.username, User.job_title)
        .join(User, DecisionDistribution.user_id == User.id)
        .where(DecisionDistribution.decision_id == decision_id)
    )
    result = []
    for dist, username, job_title in rows:
        result.append({
            "id": dist.id,
            "username": username,
            "job_title": job_title or "",
            "dist_type": dist.distribution_type.value,
            "status": dist.status.value,
            "notes": dist.notes or "",
            "sent_at": dist.sent_at.strftime("%d/%m %H:%M") if dist.sent_at else None,
            "responded_at": dist.responded_at.strftime("%d/%m %H:%M") if dist.responded_at else None,
        })
    return JSONResponse({"distributions": result})


# -----------------------------------------------------------------------
# RACI Intelligence page
# -----------------------------------------------------------------------

@router.get("/raci-intelligence", response_class=HTMLResponse)
async def raci_intelligence_page(
    request: Request,
    session: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
):
    # Load all suggestions with decision info
    rows = (await session.execute(
        select(RACISuggestion, Decision)
        .join(Decision, RACISuggestion.decision_id == Decision.id)
        .order_by(RACISuggestion.created_at.desc())
    )).all()

    # Load user name map
    all_users = (await session.execute(select(User))).scalars().all()
    user_map = {u.id: u.username for u in all_users}

    # Load active rules
    rules = (await session.execute(
        select(RACIRule).order_by(RACIRule.created_at.desc())
    )).scalars().all()

    pending_approvals = await _pending_approvals_count(current_user.id, session)

    return templates.TemplateResponse("raci_intelligence.html", {
        "request": request,
        "current_user": current_user,
        "suggestions": [{"s": s, "d": d} for s, d in rows],
        "user_map": user_map,
        "rules": rules,
        "pending_approvals": pending_approvals,
    })


@router.post("/raci-intelligence/{suggestion_id}/edit-reason")
async def save_raci_edit_reason(
    suggestion_id: int,
    reason: str = Form(""),
    session: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
):
    suggestion = await session.get(RACISuggestion, suggestion_id)
    if suggestion:
        new_reason = reason.strip()
        if new_reason != (suggestion.edit_reason or ""):
            suggestion.reason_analyzed = False  # reset — changed reason needs re-analysis
        suggestion.edit_reason = new_reason
        await session.commit()
    return RedirectResponse("/dashboard/raci-intelligence", status_code=303)


@router.post("/raci-intelligence/rules/analyze-reasons")
async def analyze_edit_reasons_into_rules(
    session: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
):
    """Use AI to extract generalizable RACI rules from all saved edit reasons."""
    from app.services.llm_router import llm_chat

    # Fetch edited suggestions that have a reason and haven't been analyzed yet
    edited_rows = (await session.execute(
        select(RACISuggestion, Decision)
        .join(Decision, RACISuggestion.decision_id == Decision.id)
        .where(RACISuggestion.outcome == RACISuggestionStatusEnum.EDITED)
        .where(RACISuggestion.edit_reason.isnot(None))
        .where(RACISuggestion.edit_reason != "")
        .where(RACISuggestion.reason_analyzed == False)
    )).all()

    if not edited_rows:
        return RedirectResponse("/dashboard/raci-intelligence?analyze=no_data", status_code=303)

    # Load existing rule texts to avoid duplicates
    existing_rules = (await session.execute(select(RACIRule))).scalars().all()
    existing_texts = [r.rule_text for r in existing_rules]

    # Build prompt
    cases = []
    all_users = (await session.execute(select(User))).scalars().all()
    user_map = {u.id: u.username for u in all_users}
    for suggestion, decision in edited_rows:
        orig = ", ".join(
            f"{i['role']}:{user_map.get(i['user_id'], str(i['user_id']))}"
            for i in (suggestion.suggested_assignments or [])
        )
        final = ", ".join(
            f"{i['role']}:{user_map.get(i['user_id'], str(i['user_id']))}"
            for i in (suggestion.final_assignments or [])
        )
        cases.append(
            f"- החלטה #{decision.id} ({decision.summary or '—'}[:60])\n"
            f"  הצעת AI: {orig}\n"
            f"  תוצאה סופית: {final}\n"
            f"  סיבת שינוי: {suggestion.edit_reason}"
        )

    existing_str = "\n".join(f"- {t}" for t in existing_texts) if existing_texts else "אין"

    prompt = f"""אתה מומחה RACI בארגונים. ניתחת מקרים בהם המשתמשים תיקנו הצעות RACI של הבינה המלאכותית.

מקרים:
{chr(10).join(cases)}

כללים קיימים (אל תשכפל):
{existing_str}

משימה: זהה דפוסים חוזרים בסיבות העריכה וגזור מהם כללים כלליים ומעשיים לשיפור הצעות RACI עתידיות.
- כל כלל חייב להיות כלל ניתן ליישום (לא תיאור של מה שהיה)
- כתוב בעברית, תמציתי
- אל תוסיף כלל שכבר קיים
- אם אין מה לגזור — החזר רשימה ריקה

החזר JSON בלבד:
{{"rules": [{{"title": "כותרת קצרה", "rule_text": "ניסוח הכלל"}}]}}"""

    try:
        raw = await llm_chat(
            "raci_rule_extraction",
            messages=[{"role": "user", "content": prompt}],
            temperature=0.2,
            json_mode=True,
        )
        parsed = json.loads(raw)
    except Exception:
        try:
            start = raw.find("{"); end = raw.rfind("}") + 1
            parsed = json.loads(raw[start:end])
        except Exception:
            return RedirectResponse("/dashboard/raci-intelligence?analyze=error", status_code=303)

    new_rules = parsed.get("rules", [])
    added = 0
    for r in new_rules:
        title = str(r.get("title", "")).strip()
        text = str(r.get("rule_text", "")).strip()
        if not title or not text:
            continue
        if any(text.lower() == ex.lower() for ex in existing_texts):
            continue
        session.add(RACIRule(
            title=title,
            rule_text=text,
            is_active=True,
            created_by_id=current_user.id,
        ))
        existing_texts.append(text)
        added += 1

    if added:
        await session.commit()

    # Mark all analyzed suggestions so they won't be re-processed unless reason changes
    for suggestion, _ in edited_rows:
        suggestion.reason_analyzed = True
    await session.commit()

    return RedirectResponse(f"/dashboard/raci-intelligence?analyze={added}", status_code=303)


@router.post("/raci-intelligence/{suggestion_id}/delete")
async def delete_raci_suggestion(
    suggestion_id: int,
    session: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
):
    suggestion = await session.get(RACISuggestion, suggestion_id)
    if suggestion:
        await session.delete(suggestion)
        await session.commit()
    return RedirectResponse("/dashboard/raci-intelligence", status_code=303)


@router.post("/raci-intelligence/suggestions/clear-all")
async def clear_all_raci_suggestions(
    session: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
):
    await session.execute(delete(RACISuggestion))
    await session.commit()
    return RedirectResponse("/dashboard/raci-intelligence", status_code=303)


@router.post("/raci-intelligence/rules/deduplicate")
async def deduplicate_raci_rules(
    session: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
):
    from app.services.llm_router import llm_chat

    rules = (await session.execute(select(RACIRule))).scalars().all()
    if len(rules) <= 1:
        return RedirectResponse("/dashboard/raci-intelligence?dedup=no_data", status_code=303)

    rules_str = "\n".join(f"ID={r.id} | {r.title} | {r.rule_text}" for r in rules)
    prompt = f"""להלן כללי RACI של הארגון (ID | כותרת | טקסט):

{rules_str}

משימה: זהה אך ורק כללים שהם **כפולים ממש** — אותו כלל בדיוק, רק בניסוח שונה.
כלל המתייחס לתפקיד שונה, סיטואציה שונה, או רמה ארגונית שונה — אינו כפול, אל תמזג אותו.
ספק בחשד שניסוח שונה = כלל שונה — במקרה ספק, אל תמזג.
לכל זוג/קבוצה של כפולות ממש — צור כלל אחד משופר שמשלב את שניהם.
אם אין כפולות ממש — החזר merges ריק.

החזר JSON בלבד:
{{"merges": [{{"delete_ids": [1, 3], "merged_title": "כותרת משולבת", "merged_rule": "ניסוח משולב ומשופר"}}]}}"""

    try:
        raw = await llm_chat(
            "raci_dedup",
            messages=[{"role": "user", "content": prompt}],
            temperature=0.1,
            json_mode=True,
        )
        parsed = json.loads(raw)
    except Exception:
        try:
            start = raw.find("{"); end = raw.rfind("}") + 1
            parsed = json.loads(raw[start:end])
        except Exception:
            return RedirectResponse("/dashboard/raci-intelligence?dedup=error", status_code=303)

    valid_ids = {r.id for r in rules}
    merges = parsed.get("merges", [])
    merged_count = 0

    for merge in merges:
        delete_ids = [int(i) for i in merge.get("delete_ids", []) if int(i) in valid_ids]
        merged_title = str(merge.get("merged_title", "")).strip()
        merged_rule = str(merge.get("merged_rule", "")).strip()
        if not delete_ids or not merged_title or not merged_rule:
            continue
        # Delete the originals
        for rid in delete_ids:
            rule = await session.get(RACIRule, rid)
            if rule:
                await session.delete(rule)
        # Add the merged replacement
        session.add(RACIRule(
            title=merged_title,
            rule_text=merged_rule,
            is_active=True,
            created_by_id=current_user.id,
        ))
        merged_count += 1

    if merged_count:
        await session.commit()

    return RedirectResponse(f"/dashboard/raci-intelligence?dedup={merged_count}", status_code=303)


@router.post("/raci-intelligence/rules/{rule_id}/update")
async def update_raci_rule(
    rule_id: int,
    title: str = Form(...),
    rule_text: str = Form(...),
    session: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
):
    rule = await session.get(RACIRule, rule_id)
    if rule:
        rule.title = title.strip()
        rule.rule_text = rule_text.strip()
        await session.commit()
    return RedirectResponse("/dashboard/raci-intelligence", status_code=303)


@router.post("/raci-intelligence/rules/create")
async def create_raci_rule(
    title: str = Form(...),
    rule_text: str = Form(...),
    session: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
):
    session.add(RACIRule(
        title=title.strip(),
        rule_text=rule_text.strip(),
        is_active=True,
        created_by_id=current_user.id,
    ))
    await session.commit()
    return RedirectResponse("/dashboard/raci-intelligence", status_code=303)


@router.post("/raci-intelligence/rules/{rule_id}/toggle")
async def toggle_raci_rule(
    rule_id: int,
    session: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
):
    rule = await session.get(RACIRule, rule_id)
    if rule:
        rule.is_active = not rule.is_active
        await session.commit()
    return RedirectResponse("/dashboard/raci-intelligence", status_code=303)


@router.post("/raci-intelligence/rules/{rule_id}/delete")
async def delete_raci_rule(
    rule_id: int,
    session: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
):
    rule = await session.get(RACIRule, rule_id)
    if rule:
        await session.delete(rule)
        await session.commit()
    return RedirectResponse("/dashboard/raci-intelligence", status_code=303)


# -----------------------------------------------------------------------
# User self-edit profile page (accessed via unique token)
# -----------------------------------------------------------------------

profile_router = APIRouter(prefix="/profile", tags=["profile"])
profile_templates = Jinja2Templates(directory="app/templates")


@profile_router.get("/{token}", response_class=HTMLResponse)
async def profile_page(token: str, request: Request, session: AsyncSession = Depends(get_db_session),
                       msg: str = None, error: str = None):
    user = await session.scalar(select(User).where(User.profile_token == token))
    if not user:
        return HTMLResponse("<h3>קישור לא תקין</h3>", status_code=404)

    all_users = (await session.execute(select(User).where(User.id != user.id))).scalars().all()
    return profile_templates.TemplateResponse("profile.html", {
        "request": request,
        "user": user,
        "all_users": all_users,
        "token": token,
        "msg": msg,
        "error": error,
        "role_labels": ROLE_LABELS,
    })


# -----------------------------------------------------------------------
# Learning / Calibration Dashboard
# -----------------------------------------------------------------------

@router.get("/learning/projects/overview")
async def learning_projects_overview(
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    from app.services.project_learning_service import get_overview_stats
    return await get_overview_stats(session)


@router.get("/learning/projects/risk-table")
async def learning_projects_risk_table(
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    from app.services.project_learning_service import get_risk_table
    return await get_risk_table(session)


@router.get("/learning/projects/{project_id}/detail")
async def learning_project_detail(
    project_id: int,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    from app.services.project_learning_service import get_project_detail
    result = await get_project_detail(project_id, session)
    if result is None:
        raise HTTPException(status_code=404, detail="Project not found")
    return result


@router.get("/learning", response_class=HTMLResponse)
async def learning_page(
    request: Request,
    session: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
):
    """Calibration dashboard — how well is the AI performing per decision type?"""
    pending_approvals = await _pending_approvals_count(current_user.id, session)

    TYPE_LABELS = {
        "info": "מידע", "normal": "רגיל",
        "critical": "קריטי", "uncertain": "לא ודאי",
    }

    # Simplified: no calibration without confidence metric
    calibration = []
    worst_decisions = []
    best_decisions = []

    # Recent lessons
    lessons_rows = (await session.execute(
        select(LessonLearned, Decision)
        .join(Decision, LessonLearned.decision_id == Decision.id)
        .order_by(LessonLearned.created_at.desc())
        .limit(10)
    )).all()
    lessons = [
        {
            "id": ll.id,
            "decision_id": ll.decision_id,
            "lesson_text": ll.lesson_text,
            "decision_type": ll.decision_type,
            "type_he": TYPE_LABELS.get(ll.decision_type or "", ll.decision_type or "—"),
            "tags": json.loads(ll.tags or "[]"),
            "created_at": ll.created_at.strftime("%d/%m/%Y") if ll.created_at else "—",
            "feedback_score": d.feedback_score,
        }
        for ll, d in lessons_rows
    ]

    # 5. Monthly decision trend (last 6 months)
    six_months_ago = datetime.utcnow() - timedelta(days=180)
    trend_rows = (await session.execute(
        select(
            func.date_trunc("month", Decision.created_at).label("month"),
            func.count().label("cnt"),
            func.avg(Decision.feedback_score).label("avg_fb"),
        )
        .where(Decision.created_at >= six_months_ago)
        .group_by("month")
        .order_by("month")
    )).all()
    trend_labels = [row.month.strftime("%m/%Y") for row in trend_rows]
    trend_data = [row.cnt for row in trend_rows]
    trend_feedback = [round(float(row.avg_fb), 2) if row.avg_fb else None for row in trend_rows]

    # 6. Total lessons count
    total_lessons = await session.scalar(select(func.count()).select_from(LessonLearned))

    # 7. Overall stats
    overall = (await session.execute(
        select(
            func.count().label("total"),
            func.avg(Decision.feedback_score).label("avg_fb"),
        )
        .where(Decision.feedback_score.isnot(None))
    )).one_or_none()
    overall_stats = {
        "total_with_feedback": overall.total if overall else 0,
        "avg_fb": round(float(overall.avg_fb), 2) if overall and overall.avg_fb else None,
    }

    # 8. Phase 4 — pending extraction count + knowledge summaries
    from app.services.lessons_service import get_pending_extraction_count, get_knowledge_summaries
    pending_extraction = await get_pending_extraction_count(session)
    raw_summaries = await get_knowledge_summaries(session)
    TYPE_LABELS_FULL = {"info": "מידע", "normal": "רגיל", "critical": "קריטי", "uncertain": "לא ודאי"}
    knowledge_summaries = []
    for ks in raw_summaries:
        try:
            parsed = json.loads(ks.summary_text)
        except Exception:
            parsed = {}
        knowledge_summaries.append({
            "decision_type": ks.decision_type,
            "type_he": TYPE_LABELS_FULL.get(ks.decision_type, ks.decision_type),
            "lesson_count": ks.lesson_count,
            "updated_at": ks.updated_at.strftime("%d/%m/%Y %H:%M"),
            "principles": parsed.get("principles", []),
            "risks": parsed.get("risks", []),
            "success_factors": parsed.get("success_factors", []),
            "ai_guidance": parsed.get("ai_guidance", ""),
        })

    return templates.TemplateResponse("learning.html", {
        "request": request,
        "current_user": current_user,
        "pending_approvals": pending_approvals,
        "calibration": calibration,
        "worst_decisions": worst_decisions,
        "best_decisions": best_decisions,
        "lessons": lessons,
        "total_lessons": total_lessons or 0,
        "trend_labels": json.dumps(trend_labels),
        "trend_data": json.dumps(trend_data),
        "trend_feedback": json.dumps(trend_feedback),
        "overall_stats": overall_stats,
        "pending_extraction": pending_extraction,
        "knowledge_summaries": knowledge_summaries,
    })


@router.get("/learning/batch-status")
async def learning_batch_status(
    session: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
):
    """Return how many decisions are pending lesson extraction."""
    from app.services.lessons_service import get_pending_extraction_count
    from app.models import LessonLearned
    pending = await get_pending_extraction_count(session)
    total_lessons = await session.scalar(select(func.count()).select_from(LessonLearned))
    return {"pending": pending, "total_lessons": total_lessons or 0}


@router.post("/learning/batch-extract")
async def learning_batch_extract(
    current_user: User = Depends(get_current_user),
):
    """Trigger batch lesson extraction in the background. Returns immediately."""
    import asyncio
    from app.services.lessons_service import run_batch_extraction
    asyncio.get_event_loop().create_task(run_batch_extraction())
    return {"status": "started"}


@router.post("/learning/summarize/{decision_type}")
async def learning_summarize_type(
    decision_type: str,
    current_user: User = Depends(get_current_user),
):
    """Regenerate knowledge summary for a specific decision type."""
    import asyncio
    from app.services.lessons_service import generate_knowledge_summary
    asyncio.get_event_loop().create_task(generate_knowledge_summary(decision_type))
    return {"status": "started", "type": decision_type}


@profile_router.post("/{token}")
async def profile_save(
    token: str,
    job_title: str = Form(""),
    responsibilities: str = Form(""),
    hierarchy_level: str = Form(""),
    manager_id: str = Form(""),
    session: AsyncSession = Depends(get_db_session),
):
    user = await session.scalar(select(User).where(User.profile_token == token))
    if not user:
        return HTMLResponse("<h3>קישור לא תקין</h3>", status_code=404)

    user.job_title = neutral_title(job_title)
    user.responsibilities = responsibilities.strip() or None
    user.hierarchy_level = int(hierarchy_level) if hierarchy_level.strip() else None
    user.manager_id = int(manager_id) if manager_id.strip() else None
    await session.commit()
    return RedirectResponse(f"/profile/{token}?msg=הפרופיל+עודכן+בהצלחה", status_code=303)


# ── Reports management ────────────────────────────────────────────────────────


@router.get("/reports", response_class=HTMLResponse)
async def reports_index(
    request: Request,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    """Reports management — list users scoped to current_user's visibility."""
    if current_user.is_admin or current_user.role in (
        RoleEnum.DIVISION_MANAGER, RoleEnum.DEPUTY_DIVISION_MANAGER
    ):
        stmt = select(User).where(User.role.isnot(None), User.role != RoleEnum.VIEWER)
    elif current_user.role == RoleEnum.DEPARTMENT_MANAGER:
        stmt = select(User).where(
            User.role.isnot(None),
            User.role != RoleEnum.VIEWER,
            or_(User.manager_id == current_user.id, User.id == current_user.id),
        )
    else:
        return RedirectResponse(f"/dashboard/reports/{current_user.id}", status_code=302)

    users = (await session.execute(stmt.order_by(User.role, User.username))).scalars().all()

    latest_stmt = (
        select(ReportHistory.user_id, func.max(ReportHistory.generated_at).label("last_report"))
        .group_by(ReportHistory.user_id)
        .subquery()
    )
    latest_map_rows = (await session.execute(
        select(latest_stmt.c.user_id, latest_stmt.c.last_report)
    )).all()
    latest_map = {row[0]: row[1] for row in latest_map_rows}

    users_data = [
        {
            "id": u.id,
            "username": u.username,
            "role": u.role.value if u.role else "",
            "last_report": latest_map.get(u.id),
        }
        for u in users
    ]

    return templates.TemplateResponse("reports.html", {
        "request": request,
        "current_user": current_user,
        "users_data": users_data,
    })


@router.get("/reports/{user_id}", response_class=HTMLResponse)
async def report_view(
    request: Request,
    user_id: int,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    """View the latest saved report for a user. Does NOT regenerate."""
    target = await session.scalar(select(User).where(User.id == user_id))
    if not target:
        raise HTTPException(status_code=404, detail="User not found")

    if not (
        current_user.is_admin
        or current_user.id == user_id
        or current_user.role in (RoleEnum.DIVISION_MANAGER, RoleEnum.DEPUTY_DIVISION_MANAGER)
        or (current_user.role == RoleEnum.DEPARTMENT_MANAGER and target.manager_id == current_user.id)
    ):
        raise HTTPException(status_code=403, detail="Access denied")

    latest = await session.scalar(
        select(ReportHistory)
        .where(ReportHistory.user_id == user_id)
        .order_by(desc(ReportHistory.generated_at))
        .limit(1)
    )

    history_rows = (await session.execute(
        select(ReportHistory.id, ReportHistory.generated_at, ReportHistory.sent_via)
        .where(ReportHistory.user_id == user_id)
        .order_by(desc(ReportHistory.generated_at))
        .limit(20)
    )).all()

    history = [{"id": r[0], "date": r[1], "via": r[2]} for r in history_rows]

    return templates.TemplateResponse("report_detail.html", {
        "request": request,
        "current_user": current_user,
        "target_user": target,
        "latest": latest,
        "history": history,
    })


@router.post("/reports/{user_id}/generate", response_class=HTMLResponse)
async def report_generate(
    request: Request,
    user_id: int,
    next: str | None = None,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    """Regenerate report for user and redirect to view page (or ?next= override)."""
    target = await session.scalar(select(User).where(User.id == user_id))
    if not target:
        raise HTTPException(status_code=404, detail="User not found")

    if not (
        current_user.is_admin
        or current_user.id == user_id
        or current_user.role in (RoleEnum.DIVISION_MANAGER, RoleEnum.DEPUTY_DIVISION_MANAGER)
        or (current_user.role == RoleEnum.DEPARTMENT_MANAGER and target.manager_id == current_user.id)
    ):
        raise HTTPException(status_code=403, detail="Access denied")

    from app.services.weekly_report_service import generate_report_for_user
    await generate_report_for_user(
        target, session,
        triggered_by_id=current_user.id,
        sent_via="dashboard",
    )
    redirect_url = next if (next and next.startswith("/dashboard/")) else f"/dashboard/reports/{user_id}"
    return RedirectResponse(redirect_url, status_code=302)


@router.post("/reports/{user_id}/send", response_class=HTMLResponse)
async def report_send(
    request: Request,
    user_id: int,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    """Send the latest report for a user to their Telegram."""
    target = await session.scalar(select(User).where(User.id == user_id))
    if not target:
        raise HTTPException(status_code=404, detail="User not found")

    if not (
        current_user.is_admin
        or current_user.id == user_id
        or current_user.role in (RoleEnum.DIVISION_MANAGER, RoleEnum.DEPUTY_DIVISION_MANAGER)
        or (current_user.role == RoleEnum.DEPARTMENT_MANAGER and target.manager_id == current_user.id)
    ):
        raise HTTPException(status_code=403, detail="Access denied")

    if not target.telegram_id:
        return HTMLResponse('<script>alert("למשתמש זה אין Telegram."); window.history.back();</script>')

    latest = await session.scalar(
        select(ReportHistory)
        .where(ReportHistory.user_id == user_id)
        .order_by(desc(ReportHistory.generated_at))
        .limit(1)
    )
    if not latest:
        return HTMLResponse('<script>alert("אין דוח שמור — יש לייצר תחילה."); window.history.back();</script>')

    from app.services.weekly_report_service import send_report_to_user
    from app.services.telegram_polling import telegram_bot
    if not telegram_bot.application or not telegram_bot.application.bot:
        return HTMLResponse('<script>alert("הבוט אינו פעיל."); window.history.back();</script>')

    import asyncio
    _task = asyncio.create_task(send_report_to_user(
        telegram_bot.application.bot,
        target.telegram_id,
        latest.sections,
    ))
    _task.add_done_callback(
        lambda t: logger.error("report_send background task failed: %s", t.exception())
        if not t.cancelled() and t.exception() else None
    )
    return HTMLResponse(
        f'<script>alert("הדוח נשלח ל-{target.username or user_id}."); '
        f'window.location.href="/dashboard/reports/{user_id}";</script>'
    )


@router.get("/reports/{user_id}/history/{report_id}", response_class=HTMLResponse)
async def report_history_view(
    request: Request,
    user_id: int,
    report_id: int,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    """View a specific historical report."""
    target = await session.scalar(select(User).where(User.id == user_id))
    if not target:
        raise HTTPException(status_code=404, detail="User not found")

    if not (
        current_user.is_admin
        or current_user.id == user_id
        or current_user.role in (RoleEnum.DIVISION_MANAGER, RoleEnum.DEPUTY_DIVISION_MANAGER)
        or (current_user.role == RoleEnum.DEPARTMENT_MANAGER and target.manager_id == current_user.id)
    ):
        raise HTTPException(status_code=403, detail="Access denied")

    row = await session.scalar(
        select(ReportHistory).where(
            ReportHistory.id == report_id,
            ReportHistory.user_id == user_id,
        )
    )
    if not row:
        raise HTTPException(status_code=404, detail="Report not found")

    return templates.TemplateResponse("report_detail.html", {
        "request": request,
        "current_user": current_user,
        "target_user": target,
        "latest": row,
        "history": [],
    })


@router.post("/reports/generate_all", response_class=HTMLResponse)
async def reports_generate_all(
    request: Request,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    """Generate fresh reports for all users visible to current_user."""
    if not (current_user.is_admin or current_user.role in (
        RoleEnum.DIVISION_MANAGER, RoleEnum.DEPUTY_DIVISION_MANAGER, RoleEnum.DEPARTMENT_MANAGER
    )):
        raise HTTPException(status_code=403, detail="Access denied")

    if current_user.role == RoleEnum.DEPARTMENT_MANAGER:
        stmt = select(User).where(
            User.role.isnot(None), User.role != RoleEnum.VIEWER,
            or_(User.manager_id == current_user.id, User.id == current_user.id),
        )
    else:
        stmt = select(User).where(User.role.isnot(None), User.role != RoleEnum.VIEWER)

    users = (await session.execute(stmt)).scalars().all()

    from app.services.weekly_report_service import generate_report_for_user
    errors = 0
    for u in users:
        try:
            await generate_report_for_user(u, session, triggered_by_id=current_user.id, sent_via="dashboard")
        except Exception as e:
            errors += 1
            logger.error(f"generate_all: failed for user {u.id}: {e}", exc_info=True)

    msg = f"נוצרו {len(users) - errors} דוחות."
    if errors:
        msg += f" {errors} נכשלו."
    return HTMLResponse(
        f'<script>alert("{msg}"); window.location.href="/dashboard/reports";</script>'
    )


@router.post("/reports/send_all", response_class=HTMLResponse)
async def reports_send_all(
    request: Request,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    """Send the latest saved report to every eligible user via Telegram."""
    if not (current_user.is_admin or current_user.role in (
        RoleEnum.DIVISION_MANAGER, RoleEnum.DEPUTY_DIVISION_MANAGER, RoleEnum.DEPARTMENT_MANAGER
    )):
        raise HTTPException(status_code=403, detail="Access denied")

    if current_user.role == RoleEnum.DEPARTMENT_MANAGER:
        stmt = select(User).where(
            User.role.isnot(None), User.role != RoleEnum.VIEWER,
            User.manager_id == current_user.id,
            User.id != current_user.id,
            User.telegram_id.isnot(None),
        )
    else:
        stmt = select(User).where(
            User.role.isnot(None), User.role != RoleEnum.VIEWER,
            User.telegram_id.isnot(None),
        )

    users = (await session.execute(stmt)).scalars().all()

    from app.services.weekly_report_service import send_report_to_user
    from app.services.telegram_polling import telegram_bot
    if not telegram_bot.application or not telegram_bot.application.bot:
        return HTMLResponse('<script>alert("הבוט אינו פעיל."); window.history.back();</script>')

    sent = 0
    errors = 0
    for u in users:
        latest = await session.scalar(
            select(ReportHistory)
            .where(ReportHistory.user_id == u.id)
            .order_by(desc(ReportHistory.generated_at))
            .limit(1)
        )
        if not latest:
            continue
        try:
            import asyncio
            asyncio.create_task(send_report_to_user(
                telegram_bot.application.bot, u.telegram_id, latest.sections
            ))
            sent += 1
        except Exception as e:
            errors += 1
            logger.error(f"send_all: failed for user {u.id}: {e}")

    msg = f"נשלחו {sent} דוחות."
    if errors:
        msg += f" {errors} נכשלו."
    return HTMLResponse(
        f'<script>alert("{msg}"); window.location.href="/dashboard/reports";</script>'
    )
