"""Admin password tools (14/12/2026: "why can't I reset passwords?").

A shared referent account has no Telegram, so the initial password — which only sends a
Telegram code — can never let it in. The edit form refuses it; a reset is the way."""
import asyncio
from pathlib import Path
from types import SimpleNamespace

from app.models import RoleEnum
from app.routers import dashboard
from app.utils.auth import DEFAULT_PASSWORD


class _Session:
    def __init__(self, user):
        self.user, self.commits = user, 0

    async def get(self, _model, _id):
        return self.user

    async def commit(self):
        self.commits += 1


def _edit(user, password):
    admin = SimpleNamespace(id=1, is_admin=True)
    session = _Session(user)
    r = asyncio.run(dashboard.edit_user(user_id=34, username=user.username, role="", job_title="",
                                        responsibilities="", manager_id="", password=password,
                                        session=session, current_user=admin))
    return r, session


def test_initial_password_refused_for_a_user_without_telegram():
    user = SimpleNamespace(id=34, username="רפרנט", telegram_id=None, password_hash="kept", role=RoleEnum.VIEWER,
                           job_title="", responsibilities=None, manager_id=None, password_is_default=False)
    r, session = _edit(user, DEFAULT_PASSWORD)
    assert "error=" in r.headers["location"] and session.commits == 0 and user.password_hash == "kept"


def test_edit_form_never_autofills_and_a_reset_is_not_overwritten_by_save():
    html = (Path(__file__).resolve().parents[1] / "app/templates/users.html").read_text(encoding="utf-8")
    field = html[html.index('id="edit_password"'):]
    assert 'autocomplete="new-password"' in field[:200]
    reset = html[html.index("async function resetPassword"):]
    assert "getElementById('edit_password').value = ''" in reset[:1200]
