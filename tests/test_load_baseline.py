"""load_baseline.compute — synthetic frames only, no DB."""
import json
from datetime import date

import pandas as pd

from app.services import load_baseline as lb
from app.services import pattern_service as ps

D = [date(2026, 3, 25), date(2026, 4, 22), date(2026, 5, 20), date(2026, 6, 17)]


def _snap(pid, d, stage):
    return {"project_id": pid, "snapshot_date": d, "stage": stage, "fc": None, "dev": None,
            "risks": None, "to_handle": None, "finish_date_text": None}


def _frames() -> ps.Frames:
    snaps = [
        # P1: planning seen from entry (2nd report) to exit (4th) → one complete run of 56 days.
        _snap(1, D[0], "הקפאת תכולה"), _snap(1, D[1], "תכנון"), _snap(1, D[2], "תכנון"), _snap(1, D[3], "קבלת היתר"),
        # P2: in one stage the whole history → open run only.
        *[_snap(2, d, "בדיקות") for d in D],
        *[_snap(3, d, "תכנון") for d in D],
    ]
    projects = [{"project_id": i, "identifier": f"P-{i}", "name": "x", "manager": "m",
                 "project_type": t, "is_active": a}
                for i, t, a in ((1, "הקמה", True), (2, "הרחבה", True), (3, "הקמה", False))]
    return ps.Frames(pd.DataFrame(snaps), pd.DataFrame(projects),
                     pd.DataFrame(columns=["project_id", "week_date", "text", "text_hash"]))


LINKS = pd.DataFrame([("P-1", "new_build", "closed", False), ("P-9", "expansion", "open", True)],
                     columns=["identifier", "l_type", "station_type", "station_set"])
R = lb.compute(_frames(), LINKS, lessons_total=5)


def test_link_coverage():
    assert R["active"] == 2 and R["active_linked_to_lessons"] == 1
    assert R["active_unlinked_by_file_type"] == {"הרחבה": 1}
    assert R["lessons_links_to_unknown_or_inactive"] == 1
    assert R["active_by_lessons_type_x_station"] == {"new_build": {"closed": 1}}
    assert R["active_station_set_by_lessons_type"] == {"new_build": {"unset": 1}}
    assert R["active_by_lessons_type_x_station_set_only"] == {}


def test_complete_run_needs_entry_and_exit():
    d = R["durations_stage_type_station"]["תכנון | new_build | closed"]
    assert d == {"complete": 1, "open": 0, "median_days": 56, "max_open_days": None}
    assert R["durations_stage_type_station"]["בדיקות | — | —"]["complete"] == 0
    assert R["report_dates"]["n"] == 4 and R["report_dates"]["gap_days"] == {28: 3}


def test_log_line_has_no_names_and_is_json():
    line = json.dumps(ps._plain(R), ensure_ascii=False, default=str)
    assert "P-1" not in line and "m\"" not in line
