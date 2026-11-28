"""load_scenarios.build / summary — rules over measured numbers, pure."""
from datetime import date

from app.services import insight_triage as it
from app.services import load_engine as le
from app.services import load_scenarios as ls

AS_OF = date(2026, 11, 25)


def _p(ident, stage="עבודה אזרחית", fc=date(2028, 11, 25)):
    return {"pid": ident, "identifier": ident, "name": ident, "manager": None, "ptype": "expansion",
            "station": "", "stage": stage, "fc": fc, "elapsed": 0}


BASE = {"as_of": AS_OF, "projects": [_p("A"), _p("B", stage="תכנון"), _p("C"), _p("D", fc=None)]}
REL = {"all": {"slip_months_per_year": 3.0, "median_move_months": 2.0},
       "by_stage": {"עבודה אזרחית": {"slip_months_per_year": 6.0, "median_move_months": 4.4, "small_sample": False},
                    "תכנון": {"slip_months_per_year": 9.0, "small_sample": True}}}
ROWS = [{"identifier": "A", "frozen": True, "weeks_in_stage": 30, "weeks_lower_bound": False},
        {"identifier": "B", "frozen": False, "weeks_in_stage": 5}, {"identifier": "Z", "frozen": True}]
TRI = {"C": {"level": it.WEEK, "reasons": [{"level": it.WEEK, "text": "יעד עבר"}]}, "B": {"level": it.FYI, "reasons": []}}
S = {s["key"]: s for s in ls.build(BASE, REL, ROWS, TRI)}


def ch(key):
    return {c["identifier"]: (c["kind"], c["months"]) for c in S[key]["changes"]}


def test_realistic_uses_the_stage_rate_or_the_overall_one():
    assert ch("realistic") == {"A": ("delay", 12), "B": ("delay", 6), "C": ("delay", 12)}   # 2 years × 6 · small sample → 3
    assert "D" not in ch("realistic")                                                      # no target, no guess


def test_risk_frozen_stuck_and_combined():
    assert ch("risk") == {"C": ("delay", 4)} and "יעד עבר" in S["risk"]["why"]["C"]
    assert ch("frozen") == {"A": ("cancel", 0)}                         # Z is not live — ignored
    assert ch("stuck") == {"A": ("delay", 7)}
    assert ch("combined")["A"] == ("cancel", 0) and ch("combined")["C"] == ("delay", 12)
    assert [s["key"] for s in ls.build(BASE, REL, ROWS, TRI)] == list(ls.META)


def test_summary_years_and_peak():
    months = le.months_between(date(2026, 11, 1), date(2027, 2, 1))
    base = {"series": {"sector": {"מגזר ביצוע": [1, 2, 3, 0]}}}
    scen = {"series": {"sector": {"מגזר ביצוע": [0, 1, 1, 4]}}}
    s = ls.summary(base, scen, months, AS_OF)["sectors"]["מגזר ביצוע"]
    assert s["years"] == {2026: [3, 1], 2027: [3, 5]}
    assert s["peak"] == [["2027-01-01", 3], ["2027-02-01", 4]]
