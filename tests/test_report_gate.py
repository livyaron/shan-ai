"""report_gate: weekly always, otherwise only on news (user decision 05/12/2026)."""
from datetime import date
from types import SimpleNamespace

from app.services import report_gate as rg


def _m(mid, title="t", status="open", urg=False, imp=False, due=None):
    return SimpleNamespace(id=mid, title=title, status=status,
                           is_urgent=urg, is_important=imp, due_date=due)


def test_mission_fingerprint_ignores_order():
    a = [_m(1), _m(2, due=date(2026, 12, 10))]
    assert rg.mission_fingerprint(a) == rg.mission_fingerprint(list(reversed(a)))


def test_mission_fingerprint_changes_on_each_visible_field():
    base = rg.mission_fingerprint([_m(1)])
    for changed in (_m(1, title="x"), _m(1, status="done"), _m(1, urg=True),
                    _m(1, imp=True), _m(1, due=date(2026, 12, 9))):
        assert rg.mission_fingerprint([changed]) != base
    assert rg.mission_fingerprint([_m(1), _m(2)]) != base   # new mission


def test_has_due_tomorrow():
    today = date(2026, 12, 6)
    assert rg.has_due_tomorrow([_m(1, due=date(2026, 12, 7))], today)
    assert not rg.has_due_tomorrow([_m(1, due=date(2026, 12, 8)), _m(2)], today)


def test_should_send_rules():
    assert rg.should_send("a", None, is_weekly_day=False)           # first time
    assert not rg.should_send("a", "a", is_weekly_day=False)        # nothing new
    assert rg.should_send("a", "a", is_weekly_day=True)             # Sunday
    assert rg.should_send("a", "a", False, extra_trigger=True)      # due tomorrow
    assert rg.should_send("b", "a", is_weekly_day=False)            # changed


def test_project_fingerprint_only_tracked_fields():
    rows = [(1, "ביצוע", date(2027, 1, 1), "דנה", "גבוה"), (2, "תכנון", None, "רון", None)]
    fp = rg.project_fingerprint(rows)
    assert rg.project_fingerprint(list(reversed(rows))) == fp
    assert rg.project_fingerprint([(1, "סיום", date(2027, 1, 1), "דנה", "גבוה"), rows[1]]) != fp
    assert rg.PROJECT_CHANGE_FIELDS == ("stage", "estimated_finish_date", "manager", "risks")


def test_dow_sun():
    assert rg.dow_sun(date(2026, 12, 6)) == rg.WEEKLY_DOW_SUN   # Sunday
    assert rg.dow_sun(date(2026, 12, 5)) == 6                    # Saturday


def test_xlsx_is_sunday_only():
    import inspect
    from app.services import eval_cron
    src = inspect.getsource(eval_cron.start_scheduler) if hasattr(eval_cron, "start_scheduler") \
        else inspect.getsource(eval_cron)
    block = src[src.index("_missions_daily_xlsx,"):][:200]
    assert 'day_of_week="sun"' in block


import pytest  # noqa: E402


@pytest.mark.asyncio
async def test_record_sent_upserts_last_fingerprint(db_session, seed_users):
    await seed_users(990001)
    assert await rg.last_fingerprint(db_session, 990001, rg.KIND_MISSIONS_DIGEST) is None
    await rg.record_sent(db_session, 990001, rg.KIND_MISSIONS_DIGEST, "a" * 64)
    await rg.record_sent(db_session, 990001, rg.KIND_MISSIONS_DIGEST, "b" * 64)
    assert await rg.last_fingerprint(db_session, 990001, rg.KIND_MISSIONS_DIGEST) == "b" * 64
    assert await rg.last_fingerprint(db_session, 990001, rg.KIND_PROJECT_REPORT) is None
