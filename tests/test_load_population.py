"""load_population.compute — every active project lands in exactly one funnel bucket. Synthetic, no DB."""
from datetime import date

import pandas as pd

from app.services import load_engine as le
from app.services import load_population as lp
from app.services import pattern_service as ps

D = [date(2026, 10, 28), date(2026, 11, 25)]


def _snap(pid, d, stage, fc=None):
    return {"project_id": pid, "snapshot_date": d, "stage": stage, "fc": fc, "dev": None,
            "risks": None, "to_handle": None, "finish_date_text": None}


def _frames() -> ps.Frames:
    fc = date(2028, 6, 1)
    snaps = [
        *[_snap(1, d, "תכנון", fc) for d in D],        # live, placed, assessed
        *[_snap(2, d, "טופס 4", fc) for d in D],       # live, placed, no stage before energization
        *[_snap(3, d, "הסתיים", fc) for d in D],       # closed
        _snap(4, D[0], "תכנון", fc),                    # not in the last report
        *[_snap(5, d, "תכנון", fc) for d in D],        # קדם ניידות — out of the load
        *[_snap(6, d, "", None) for d in D],           # live, no type and no stage
    ]
    projects = [{"project_id": i, "identifier": f"P-{i}", "name": "x", "manager": "m",
                 "project_type": t, "is_active": True}
                for i, t in ((1, "הקמה"), (2, "הקמה"), (3, "הקמה"), (4, "הקמה"), (5, "קדם ניידות"), (6, None))]
    return ps.Frames(pd.DataFrame(snaps), pd.DataFrame(projects),
                     pd.DataFrame(columns=["project_id", "week_date", "text", "text_hash"]))


def _base(frames):
    classes = {1: ("new_build", ""), 2: ("new_build", ""), 6: (None, "")}
    projects, as_of, snaps = le.current_projects(frames, classes)
    months = le.months_between(le.FIRST_MONTH, le.add_months(date(as_of.year, as_of.month, 1), 36))
    return {"as_of": as_of, "projects": projects, "months": months, "manual": {}, "computed": {},
            "req": {}, "actual": le.actual_by_month(snaps, classes, months, as_of)}


def test_every_active_project_has_one_reason_and_none_is_unexplained():
    f = _frames()
    r = lp.compute(f, _base(f))
    assert r["active_in_projects_table"] == 6
    assert r["funnel"] == {"live": 3, "closed_stage": 1, "not_in_last_report": 1, "out_of_load": 1}
    assert sum(r["funnel"].values()) == r["active_in_projects_table"]


def test_engine_reasons_list_every_reason_and_post_energization_is_named():
    f = _frames()
    r = lp.compute(f, _base(f))
    assert r["placed"] == 2 and r["unplaced_first_reason"] == {"no_type": 1}
    assert r["unplaced_all_reasons"] == {"no_type": {"no_type+empty_stage+no_target": 1}}
    assert r["placed_not_assessed_by_stage"] == {"טופס 4": 1} and r["assessed"] == 1
    assert r["report_month_rows_not_placed"] == r["report_month_actual_rows"] - 2


def test_counts_only_no_identifiers_in_the_line():
    f = _frames()
    text = str(lp.compute(f, _base(f)))
    assert "P-1" not in text and "P-6" not in text


def test_shadow_compare_restores_the_switch_and_runs_every_fix():
    from app.services import load_engine as le2
    f = _frames()
    base = _base(f)
    before = le2.P0_FIXES
    r = lp.compare(base, {"all": {"slip_months_per_year": 3.7}, "by_stage": {}}, [], {})
    assert le2.P0_FIXES == before
    assert set(r["runs"]) == {"none", "T1", "T2", "T6", "T8", "all"}
    assert r["runs"]["none"]["placed"] == r["runs"]["all"]["placed"]
    assert "unplaced_first_model_month" in r["runs"]["all"]
