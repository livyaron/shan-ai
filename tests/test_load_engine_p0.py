"""P0 fixes of the load-engine audit (2026-12-04): T1, T2/T3, T5, T6, T8.

Each test reproduces the defect seen on master and asserts the fixed
behaviour. Synthetic data only, no DB."""
from datetime import date, timedelta

import pytest

from app.services import load_engine as le
from app.services import load_scenarios as lsc

AS_OF = date(2026, 12, 2)
DUR = {"הקפאת תכולה": 91, "הקפאת תצורה": 91, "תכנון": 365, "קבלת היתר": 365, "בחירת קבלן": 183,
       "לקראת ביצוע": 91, "עבודה אזרחית": 365, "הרכבה חשמלית": 183, "בדיקות": 91, "טופס 4": 91}


def dur(ptype, station, stage):
    return DUR.get(stage)


def _p(stage="תכנון", fc=None, dev=None, elapsed=0, ident="P-1"):
    return {"pid": 1, "identifier": ident, "name": ident, "manager": None, "ptype": "expansion", "station": "",
            "stage": stage, "fc": fc, "dev": dev, "elapsed": elapsed}


def _energize_end(pl):
    return [b for s, _, b in pl["windows"] if s == "בדיקות"][-1]


# ---------------------------------------------------------------- T1

def test_t1_overrun_stage_keeps_its_floor_not_one_day():
    # master: planning 500 days in (assumed 365), FC in 300 days → one day of planning
    pl = le.place(_p(elapsed=500, fc=AS_OF + timedelta(days=300)), AS_OF, dur, "scaled")
    first = pl["compressed"]["stages"][0]
    # planning keeps its sector floor (100); the first model month alone would need 45
    assert first["stage"] == "תכנון" and first["days"] == 100 and le.first_model_mid_days(AS_OF) == 45
    assert "overrun" in pl["flags"] and _energize_end(pl) == AS_OF + timedelta(days=300)


def test_t1_overrun_counts_in_next_month_and_a_normal_stage_is_unchanged():
    pl = le.place(_p(elapsed=500, fc=AS_OF + timedelta(days=300)), AS_OF, dur, "scaled")
    s, a, b = pl["windows"][0]
    assert a <= date(2027, 1, 15) < b                       # counted in January, the first MODEL month
    sup = le.place(_p(stage="לקראת ביצוע", elapsed=200, fc=date(2027, 7, 1)), date(2026, 12, 20), dur, "scaled")
    assert sup["windows"][0][2] == date(2026, 12, 20) + timedelta(days=30)    # supervision 30; a late report already reaches 15/01
    early = le.place(_p(stage="לקראת ביצוע", elapsed=200, fc=date(2027, 7, 1)), AS_OF, dur, "scaled")
    assert early["windows"][0][2] == AS_OF + timedelta(days=45)                 # an early report: reaches past 15/01
    ok = le.place(_p(elapsed=100, fc=AS_OF + timedelta(days=3000)), AS_OF, dur, "scaled")
    assert "overrun" not in ok["flags"] and ok["windows"][0][2] >= AS_OF + timedelta(days=265)


# ---------------------------------------------------------------- T2 / T3

def test_t2_fewer_days_than_stages_is_flagged_with_its_overflow():
    # master: FC in 5 days, 9 stages → energization at +12 days, no flag
    target = AS_OF + timedelta(days=5)
    pl = le.place(_p(stage="הקפאת תכולה", fc=target), AS_OF, dur, "scaled")
    c = pl["compressed"]
    assert "infeasible_schedule" in pl["flags"]
    assert c["available_days"] == 5 and c["overflow_days"] == 9 - 5
    assert (_energize_end(pl) - target).days == c["overflow_days"]


@pytest.mark.parametrize("days", range(9, 400, 7))
def test_t3_feasible_compression_ends_exactly_on_target_and_is_contiguous(days):
    target = AS_OF + timedelta(days=days)
    pl = le.place(_p(stage="הקפאת תכולה", fc=target, elapsed=60), AS_OF, dur, "scaled")
    pre = [w for w in pl["windows"] if w[0] != "טופס 4"]
    assert "infeasible_schedule" not in pl["flags"]
    assert pre[-1][2] == target and pre[0][1] == AS_OF
    assert all(pre[k][2] == pre[k + 1][1] for k in range(len(pre) - 1))
    assert all((b - a).days >= 1 for _, a, b in pre)
    assert sum(x["days"] for x in pl["compressed"]["stages"]) == days


def test_t3_allocate_sums_exactly():
    for total in range(3, 60):
        out = le._allocate([1, 500, 3], total)
        assert sum(out) == total and min(out) >= 1


# ---------------------------------------------------------------- T5

def test_t5_delay_moves_a_dev_anchored_project():
    p = _p(dev=AS_OF + timedelta(days=4000))
    moved, _ = le.apply_changes([p], [{"identifier": "P-1", "kind": "delay", "months": 6}], AS_OF)
    assert moved[0]["dev"] == p["dev"] + timedelta(days=round(6 * 30.44))
    a = le.place(p, AS_OF, dur, "scaled")
    b = le.place(moved[0], AS_OF, dur, "scaled")
    assert _energize_end(b) > _energize_end(a)


def test_t5_realistic_scenario_includes_dev_anchored_projects():
    base = {"as_of": AS_OF, "projects": [_p(dev=AS_OF + timedelta(days=730))]}
    rel = {"all": {"slip_months_per_year": 3.7}, "by_stage": {}}
    sc = {s["key"]: s for s in lsc.build(base, rel, [], {})}
    assert sc["realistic"]["changes"] == [{"identifier": "P-1", "kind": "delay", "months": 7}]


# ---------------------------------------------------------------- T6 / T8

def _series(projects, placed):
    months = le.months_between(date(2026, 12, 1), date(2029, 12, 1))
    return le.series(projects, placed, months, AS_OF, {date(2026, 12, 1): []}, {}), months


def test_t6_unplaced_live_projects_stay_visible_in_model_months():
    known = _p(ident="P-2", stage="תכנון")              # no target → not placed
    empty = _p(ident="P-3", stage="")
    s, months = _series([known, empty], {})
    i = months.index(date(2027, 1, 1))
    assert s["unplaced"]["תכנון"][i] == 1 and s["unstaged"][le.UNSTAGED][i] == 1
    assert all(v == 0 for v in s["sector"].get("מגזר תכנון", [0] * len(months)))   # never drawn as sector load


def test_t8_a_short_stage_is_counted_in_its_month_without_double_sector():
    p = _p(ident="P-4")
    pl = {"windows": [("עבודה אזרחית", date(2027, 1, 1), date(2027, 3, 2)),
                      ("בדיקות", date(2027, 3, 2), date(2027, 3, 12)),          # covers no 15th
                      ("טופס 4", date(2027, 3, 12), date(2027, 6, 12))], "flags": []}
    s, months = _series([p], {"P-4": pl})
    mar = months.index(date(2027, 3, 1))
    assert s["stage"]["בדיקות"][mar] == 1 and s["stage"]["טופס 4"][mar] == 1
    assert s["sector"]["מגזר ביצוע"][mar] == 1                  # master: 0 — the tests were lost
    assert s["sector"]["ניהול פרויקטים"][mar] == 1


def test_t8_same_sector_short_stage_is_not_counted_twice():
    p = _p(ident="P-5")
    pl = {"windows": [("הרכבה חשמלית", date(2027, 3, 1), date(2027, 3, 10)),     # short, covers no 15th
                      ("בדיקות", date(2027, 3, 10), date(2027, 4, 30))], "flags": []}  # covers 15/03
    s, months = _series([p], {"P-5": pl})
    mar = months.index(date(2027, 3, 1))
    assert s["stage"]["הרכבה חשמלית"][mar] == 1 and s["stage"]["בדיקות"][mar] == 1
    assert s["sector"]["מגזר ביצוע"][mar] == 1                  # one project, one execution count


# ---------------------------------------------------------------- the floor on the assumptions page

def test_overrun_floor_has_one_owner_and_the_page_shows_it():
    from app.services import load_assumptions as la
    assert le.OVERRUN_FLOOR_DAYS == la.OVERRUN_FLOOR_DAYS == 30
    assert [la.overrun_floor(s) for s in ("תכנון", "בדיקות", "לקראת ביצוע", "טופס 4", "עבודה אזרחית והרכבות", "")] \
        == [100, 145, 30, 60, 145, 30]                                       # two sectors → the longer; none → 30
    ev = {"value": 30, "approved": "04/12/2026", "done_n": 0, "done_median": None, "open_n": 0,
          "open_max": None, "recommend": None, "differs": False}
    p = _p(elapsed=500)
    rows = le.engine_params(ev, [p, _p(ident="P-2", elapsed=10)], {}, {})
    floor = rows[0]
    assert "100" in floor["value"] and floor["applies"] == 1        # 500 days in planning > the 12-month default


def _evidence_frames(n_projects, weeks_in=14, entered=True):
    from datetime import date as _d

    import pandas as pd

    from app.services import pattern_service as ps
    reports = [_d(2026, 3, 4) + timedelta(days=7 * k) for k in range(30)]
    snaps = []
    for pid in range(1, n_projects + 1):
        for k, d in enumerate(reports):
            if entered:
                st = "הרכבה חשמלית" if k == 0 else ("בדיקות" if k <= weeks_in else "טופס 4")
            else:
                st = "בדיקות" if k < weeks_in else "טופס 4"
            snaps.append({"project_id": pid, "snapshot_date": d, "stage": st, "fc": None, "dev": None,
                          "risks": None, "to_handle": None, "finish_date_text": None})
    projects = [{"project_id": i, "identifier": f"P-{i}", "name": "x", "manager": "m", "project_type": "הרחבה",
                 "is_active": True} for i in range(1, n_projects + 1)]
    return ps.Frames(pd.DataFrame(snaps), pd.DataFrame(projects),
                     pd.DataFrame(columns=["project_id", "week_date", "text", "text_hash"]))


def test_overrun_evidence_km_recommends_per_sector_with_enough_events():
    from app.services import load_assumptions as la
    manual = {("expansion", la.ALL, "בדיקות"): type("M", (), {"manual_days": 60})()}
    f = _evidence_frames(12)
    ev = la.overrun_evidence(f, {i: ("expansion", la.ALL) for i in range(1, 13)}, manual, {})
    k = ev["sectors"]["מגזר ביצוע"]
    assert k["events"] == 12 and k["median"] == 98 - 60 and k["recommend"] == 38
    assert k["in_use"] == 145 and k["differs"] is True                     # compared with execution's own floor
    assert ev["truncated"] == 0 and k["lower_bound"] is False


def test_overrun_evidence_withholds_with_few_events_and_marks_lower_bound():
    from app.services import load_assumptions as la
    manual = {("expansion", la.ALL, "בדיקות"): type("M", (), {"manual_days": 60})()}
    few = la.overrun_evidence(_evidence_frames(6), {i: ("expansion", la.ALL) for i in range(1, 7)}, manual, {})
    assert few["sectors"]["מגזר ביצוע"]["recommend"] is None and few["sectors"]["מגזר ביצוע"]["why_not"] == "events"
    # first seen already in the stage, then left it: an ENDED stage (event), measured as a lower bound —
    # the old rule counted these as "open"
    trunc = la.overrun_evidence(_evidence_frames(12, weeks_in=15, entered=False),
                                {i: ("expansion", la.ALL) for i in range(1, 13)}, manual, {})
    k = trunc["sectors"]["מגזר ביצוע"]
    assert trunc["truncated"] == 12 and k["events"] == 12 and k["lower_bound"] is True


def test_kaplan_meier_uses_the_censored_stages():
    from app.services import load_assumptions as la
    curve = la.kaplan_meier([(10, True), (20, False), (30, True), (40, True)])
    assert [round(s, 3) for _, s, _ in curve] == [0.75, 0.375, 0.0]          # 20 censored: 1 − 1/2 at 30
