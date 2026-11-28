"""data_check — pure issue classification, the fix dispatcher on a fake session, and the page."""
import asyncio
from pathlib import Path

from app.services import data_check as dc


def _row(ident, **kw):
    base = {"identifier": ident, "name": f"תחנה {ident}", "manager": "m", "stage": "תכנון", "file_type": "הרחבה",
            "lp_id": None, "l_type": None, "station_type": None, "station_set": True}
    return {**base, **kw}


ACTIVE = [
    _row("A", lp_id=1, l_type="expansion", station_type="closed", station_set=False, name="תחנה סגורה A"),
    _row("B", lp_id=2, l_type="expansion", station_set=True),
    _row("C", lp_id=3, l_type="expansion", file_type="ניידת", station_set=False),      # mobile → no station row
    _row("D", file_type="קדם ניידות"),                                                    # not in the module, by design
    _row("E", file_type=None),                                                            # missing type
    _row("F", file_type="הקמה"),                                                          # to create
    _row("G", lp_id=7, l_type="new_build", stage=None),                                   # no stage + mismatch
    _row("H", lp_id=8, l_type="expansion", stage="הסתיים"),
    _row("I", lp_id=9, l_type="expansion", file_type="משהו אחר"),                          # unknown file type
]
BAD = [{"lp_id": 99, "name": "ישן", "identifier": "X-1"}]
F = dc.issues(ACTIVE, BAD)


def ids(kind):
    return [r.get("identifier") for r in F[kind]]


def test_classification():
    assert ids("station") == ["A", "C"] and [r["hint"] for r in F["station"]] == ["closed", "mobile_substation"]
    assert ids("out_of_scope") == ["D"]
    assert ids("missing_type") == ["E"] and ids("to_create") == ["F"]
    assert ids("no_stage") == ["G"] and ids("closed_active") == ["H"]
    assert ids("type_unknown") == ["I"]
    assert [(r["identifier"], r["expected"]) for r in F["type_mismatch"]] == [("C", "mobility"), ("G", "expansion")]
    assert ids("bad_link") == ["X-1"]
    assert set(dc.summary(F)) == set(dc.KINDS)


def test_dismissed_project_is_out_of_scope():
    assert [r["identifier"] for r in dc.issues([_row("F", file_type="הקמה")], [], {"F"})["out_of_scope"]] == ["F"]


class _Res:
    def __init__(self, row):
        self.row = row

    def first(self):
        return self.row


class _Session:
    def __init__(self, exists=True):
        self.exists, self.sql, self.committed, self.rolled = exists, [], False, False

    async def execute(self, stmt, params=None):
        self.sql.append((str(stmt), params))
        return _Res(("שם",) if self.exists else None)

    async def commit(self):
        self.committed = True

    async def rollback(self):
        self.rolled = True


class _Admin:
    id, username, email = 1, "admin", ""


def test_station_fix_writes_set_flag_and_logs():
    s = _Session()
    res = asyncio.run(dc.apply(s, _Admin(), {"action": "station", "items": [{"lp_id": 5, "station": "open"}]}))
    assert res == {"ok": True, "done": 1} and s.committed
    assert "station_type_set = true" in s.sql[0][0] and s.sql[0][1] == {"s": "open", "p": 5}
    assert "activity_logs" in s.sql[1][0]


def test_unknown_station_or_action_is_refused_without_writing():
    s = _Session()
    assert not asyncio.run(dc.apply(s, _Admin(), {"action": "station", "items": [{"lp_id": 5, "station": "x"}]}))["ok"]
    assert s.rolled and not s.committed and not s.sql
    assert asyncio.run(dc.apply(_Session(), _Admin(), {"action": "drop"}))["ok"] is False


def test_missing_lessons_project_rolls_back():
    s = _Session(exists=False)
    res = asyncio.run(dc.apply(s, _Admin(), {"action": "lessons_type", "lp_id": 3, "project_type": "mobility"}))
    assert res["ok"] is False and s.rolled and not s.committed


def test_page_builds_no_markup_from_strings():
    html = (Path(__file__).parent.parent / "app/templates/project_data_check.html").read_text(encoding="utf-8")
    assert "innerHTML" not in html and "/dashboard/projects/data-check/action" in html
