"""load_assumptions — pure: classes, computed durations, the effective chain, the page rows."""
import asyncio
from datetime import date, timedelta
from types import SimpleNamespace

import pandas as pd

from app.services import load_assumptions as la
from app.services import pattern_service as ps

D0 = date(2026, 3, 25)
DATES = [D0 + timedelta(days=28 * i) for i in range(6)]


def _snap(pid, d, stage):
    return {"project_id": pid, "snapshot_date": d, "stage": stage, "fc": None, "dev": None,
            "risks": None, "to_handle": None, "finish_date_text": None}


def _frames():
    snaps = []
    # five expansion projects pass through בחירת קבלן in 56 days (seen in and out)
    for pid in range(1, 6):
        stages = ["תכנון", "בחירת קבלן", "בחירת קבלן", "לקראת ביצוע", "לקראת ביצוע", "לקראת ביצוע"]
        snaps += [_snap(pid, d, s) for d, s in zip(DATES, stages)]
    snaps += [_snap(9, d, "הסכם- אגירת אנרגיה") for d in DATES]           # storage, still in the stage
    projects = [{"project_id": i, "identifier": f"P-{i}", "name": "x", "manager": "m",
                 "project_type": "הרחבה", "is_active": True} for i in range(1, 6)]
    projects.append({"project_id": 9, "identifier": "P-9", "name": "x", "manager": "m",
                     "project_type": "הקמה", "is_active": True})
    return ps.Frames(pd.DataFrame(snaps), pd.DataFrame(projects),
                     pd.DataFrame(columns=["project_id", "week_date", "text", "text_hash"]))


LINKS = {"P-1": {"l_type": "expansion", "station_type": "open", "station_set": True},
         "P-2": {"l_type": "expansion", "station_type": "closed", "station_set": False}}
F = _frames()
CLS = la.project_class(F, LINKS)
COMP = la.computed(F, CLS)


def test_classes():
    assert CLS[1] == ("expansion", "open") and CLS[2] == ("expansion", la.ALL)   # an unchosen station is not used
    assert CLS[9] == ("energy_storage", la.ALL)                                  # the storage stage decides


def test_computed_levels():
    assert COMP[("expansion", la.ALL, "בחירת קבלן")] == {"n": 5, "median_days": 56, "open": 0, "open_max_days": None}
    assert COMP[("expansion", "open", "בחירת קבלן")]["n"] == 1
    assert COMP[(la.ALL, la.ALL, "בחירת קבלן")]["n"] == 5
    assert COMP[("energy_storage", la.ALL, "הסכם- אגירת אנרגיה")]["open"] == 1


def test_effective_chain():
    e = la.effective("expansion", "open", "בחירת קבלן", {}, COMP)
    assert e == {"days": 56, "source": "computed_type", "n": 5}                  # own n=1 < MIN_N → the type's
    assert la.effective("expansion", la.ALL, "בחירת קבלן", {}, COMP)["source"] == "computed"
    man = {("expansion", la.ALL, "בחירת קבלן"): SimpleNamespace(manual_days=120)}
    assert la.effective("expansion", "open", "בחירת קבלן", man, COMP) == {"days": 120, "source": "manual_type", "n": None}
    own = {**man, ("expansion", "open", "בחירת קבלן"): SimpleNamespace(manual_days=90)}
    assert la.effective("expansion", "open", "בחירת קבלן", own, COMP)["days"] == 90
    d = la.effective("new_build", la.ALL, "תכנון", {}, COMP)                          # last link: the default
    assert d["source"] == "default" and d["days"] == round(12 * la.MONTH_DAYS)
    assert la.effective("new_build", la.ALL, "שלב בלי ברירת מחדל", {}, COMP)["source"] == "missing"


def test_table_rows_and_coverage():
    rows = la.table("energy_storage", la.ALL, {}, COMP, [])
    assert rows[0]["stage"] == "הסכם- אגירת אנרגיה" and rows[0]["source"] == "default"
    req = [SimpleNamespace(project_type="expansion", station_type="", stage="תכנון", resource_id=3, quantity=0.5)]
    r = next(x for x in la.table("expansion", la.ALL, {}, COMP, req) if x["stage"] == "תכנון")
    assert r["requirements"] == {3: 0.5}
    assert la.coverage({}, COMP)["expansion"]["have"] >= 1


def test_writers_refuse_unknown_keys_before_touching_the_db():
    assert asyncio.run(la.set_duration(None, "a", "x", "", "תכנון", 3, None)) == "סוג פרויקט לא מוכר"
    assert asyncio.run(la.set_duration(None, "a", "expansion", "zz", "תכנון", 3, None)) == "סוג תחנה לא מוכר"
    assert asyncio.run(la.set_duration(None, "a", "expansion", "", "לא שלב", 3, None)) == "שלב לא מוכר"
    assert asyncio.run(la.set_duration(None, "a", "expansion", "", "תכנון", 500, None)).startswith("משך")


def test_computed_median_biased_short_is_not_used():
    # 7 short completed runs, but 8 projects still in the stage and longer than the median → biased short
    comp = {(la.ALL, la.ALL, "עבודה אזרחית"): {"n": 7, "median_days": 75, "open": 8, "open_max_days": 240}}
    assert not la.trusted(comp[(la.ALL, la.ALL, "עבודה אזרחית")])
    assert la.effective("new_build", la.ALL, "עבודה אזרחית", {}, comp)["source"] == "default"
    longer = {"n": 7, "median_days": 75, "open": 2, "open_max_days": 120}       # an open run already past it
    assert not la.trusted(longer)
    assert la.trusted({"n": 7, "median_days": 75, "open": 2, "open_max_days": 60})
