"""load_engine — placement (backward from target + forward check), what-if, monthly series. Pure."""
from datetime import date, timedelta
from types import SimpleNamespace

from app.services import load_engine as le

AS_OF = date(2026, 11, 25)
DUR = {"לקראת ביצוע": 60, "עבודה אזרחית": 120, "הרכבה חשמלית": 90, "בדיקות": 30, "טופס 4": 30}


def dur(ptype, station, stage):
    return DUR.get(stage)


def _p(ident="P-1", stage="עבודה אזרחית", fc=date(2027, 12, 31), elapsed=0, ptype="expansion"):
    return {"pid": 1, "identifier": ident, "name": ident, "manager": None, "ptype": ptype, "station": "",
            "stage": stage, "fc": fc, "elapsed": elapsed}


def test_backward_from_target_and_after_energization_forward():
    pl = le.place(_p(), AS_OF, dur)
    assert pl["reason"] is None and pl["flags"] == []
    stages = [w[0] for w in pl["windows"]]
    assert stages[:3] == ["עבודה אזרחית", "הרכבה חשמלית", "בדיקות"] and stages[-1] == "טופס 4"
    bd = next(w for w in pl["windows"] if w[0] == "בדיקות")
    assert bd[2] == date(2027, 12, 31) and bd[1] == date(2027, 12, 1)
    t4 = pl["windows"][-1]
    assert t4[1] == date(2027, 12, 31) and t4[2] == date(2028, 1, 30)


def test_forward_check_flags_an_unreachable_target():
    pl = le.place(_p(fc=date(2027, 1, 31)), AS_OF, dur)           # needs 120+90+30 days from today
    assert "late_vs_target" in pl["flags"] and pl["late_days"] == (AS_OF + timedelta(days=240) - date(2027, 1, 31)).days
    assert all(w[1] >= AS_OF for w in pl["windows"])                # nothing placed in the past
    assert "squeezed" in pl["flags"]


def test_time_already_spent_in_the_stage_counts():
    a = le.place(_p(fc=date(2027, 4, 1), elapsed=0), AS_OF, dur)
    b = le.place(_p(fc=date(2027, 4, 1), elapsed=100), AS_OF, dur)
    assert a["forward"] - b["forward"] == timedelta(days=100)


def test_past_target_is_placed_forward():
    pl = le.place(_p(fc=date(2026, 6, 1)), AS_OF, dur)
    assert "past_due" in pl["flags"] and next(w for w in pl["windows"] if w[0] == "בדיקות")[2] == pl["forward"]


def test_reasons_never_guess():
    assert le.place(_p(fc=None), AS_OF, dur)["reason"] == "no_target"
    assert le.place(_p(stage=""), AS_OF, dur)["reason"] == "stage_unknown"
    assert le.place(_p(ptype=None), AS_OF, dur)["reason"] == "no_type"
    miss = le.place(_p(stage="תכנון"), AS_OF, dur)
    assert miss["reason"] == "missing_duration" and "תכנון" in miss["missing"]


def test_changes_work_on_a_copy():
    base = [_p("A"), _p("B"), _p("C")]
    out, freezes = le.apply_changes(base, [{"identifier": "A", "kind": "delay", "months": 6},
                                           {"identifier": "B", "kind": "cancel"},
                                           {"identifier": "C", "kind": "freeze", "months": 3, "from": "2027-03-01"},
                                           {"identifier": "Z", "kind": "delay", "months": 1}], AS_OF)
    assert [p["identifier"] for p in out] == ["A", "C"]
    assert out[0]["fc"] == date(2027, 12, 31) + timedelta(days=183) and base[0]["fc"] == date(2027, 12, 31)
    assert freezes["C"] == {"from": date(2027, 3, 1), "days": 91}


def test_freeze_cuts_and_shifts():
    w = [("x", date(2027, 1, 1), date(2027, 5, 1)), ("y", date(2027, 5, 1), date(2027, 6, 1))]
    out = le.freeze_windows(w, date(2027, 3, 1), 30)
    assert out == [("x", date(2027, 1, 1), date(2027, 3, 1)), ("x", date(2027, 3, 31), date(2027, 5, 31)),
                   ("y", date(2027, 5, 31), date(2027, 7, 1))]


def _base(projects):
    months = le.months_between(date(2026, 10, 1), date(2028, 3, 1))
    req = le._req_lookup([SimpleNamespace(project_type="expansion", station_type="", stage="עבודה אזרחית",
                                          resource_id=7, quantity=0.5)])
    return {"as_of": AS_OF, "projects": projects, "months": months, "manual": {}, "computed": {}, "req": req,
            "actual": {date(2026, 10, 1): [("expansion", "", "עבודה אזרחית"), ("expansion", "", "עבודה אזרחית והרכבות")]}}


def test_series_actual_then_model_and_sectors(monkeypatch):
    monkeypatch.setattr(le.la, "effective", lambda p, s, st, m, c: {"days": DUR.get(st), "source": "x", "n": None})
    base = _base([_p()])
    r = le.run(base)
    sec = r["series"]["sector"]
    assert sec["מגזר פיקוח"][0] == 2 and sec["מגזר ביצוע"][0] == 1   # actual, the joint stage counts in both
    i = base["months"].index(date(2027, 12, 1))
    assert r["series"]["stage"]["בדיקות"][i] == 1                    # model: testing in Dec 2027
    assert r["series"]["resource"]["7"][0] == 0.5


def test_scenario_diff_moves_load(monkeypatch):
    monkeypatch.setattr(le.la, "effective", lambda p, s, st, m, c: {"days": DUR.get(st), "source": "x", "n": None})
    base = _base([_p()])
    a, b = le.run(base), le.run(base, [{"identifier": "P-1", "kind": "delay", "months": 3}])
    d = le.diff(a, b)["stage"]["בדיקות"]
    months = base["months"]
    assert d[months.index(date(2027, 12, 1))] == -1 and d[months.index(date(2028, 3, 1))] == 1
    assert le.run(base, [{"identifier": "P-1", "kind": "cancel"}])["placed"] == 0


def test_combined_and_storage_stages_resume_the_road():
    assert le.remaining("עבודה אזרחית והרכבות") == ["עבודה אזרחית והרכבות", "בדיקות", "טופס 4"]
    assert le.remaining("הסכם- אגירת אנרגיה") == ["הסכם- אגירת אנרגיה", "טופס 4"]
    assert le.remaining("ללא") is None
    d = {**DUR, "הסכם- אגירת אנרגיה": 365}
    pl = le.place(_p(stage="הסכם- אגירת אנרגיה", ptype="energy_storage"), AS_OF, lambda a, b, s: d.get(s))
    assert pl["windows"][0][0] == "הסכם- אגירת אנרגיה" and pl["windows"][0][2] == date(2027, 12, 31)


def test_pre_mobility_is_out_of_the_load():
    import pandas as pd
    from app.services import pattern_service as ps
    snap = lambda pid: {"project_id": pid, "snapshot_date": AS_OF, "stage": "תכנון", "fc": None, "dev": None,
                        "risks": None, "to_handle": None, "finish_date_text": None}
    projects = [{"project_id": 1, "identifier": "A", "name": "a", "manager": None, "project_type": "הרחבה", "is_active": True},
                {"project_id": 2, "identifier": "B", "name": "b", "manager": None, "project_type": "קדם ניידות", "is_active": True}]
    frames = ps.Frames(pd.DataFrame([snap(1), snap(2)]), pd.DataFrame(projects),
                       pd.DataFrame(columns=["project_id", "week_date", "text", "text_hash"]))
    live, as_of, snaps = le.current_projects(frames, {})
    assert [p["identifier"] for p in live] == ["A"] and set(snaps["project_id"]) == {1}


def test_percent_of_a_position_becomes_people():
    req = le._req_lookup([SimpleNamespace(project_type="expansion", station_type="", stage="תכנון", resource_id=1, quantity=250),
                          SimpleNamespace(project_type="expansion", station_type="", stage="תכנון", resource_id=2, quantity=3)],
                         {1: "אחוז משרה", 2: "מנוף"})
    assert req[("expansion", "", "תכנון")] == {1: 2.5, 2: 3}


def test_actual_months_carry_the_last_report_and_never_invent_zero(monkeypatch):
    import pandas as pd
    snaps = pd.DataFrame([{"project_id": 1, "report_date": date(2026, 3, 25), "stage": "תכנון"},
                          {"project_id": 1, "report_date": date(2026, 6, 10), "stage": "בדיקות"}])
    months = le.months_between(date(2026, 1, 1), date(2026, 8, 1))
    act = le.actual_by_month(snaps, {1: ("expansion", "")}, months, date(2026, 6, 10))
    assert date(2026, 2, 1) not in act                                     # before the first report
    assert act[date(2026, 4, 1)] == [("expansion", "", "תכנון")]          # no report in April → March's
    assert act[date(2026, 6, 1)] == [("expansion", "", "בדיקות")] and date(2026, 7, 1) not in act
    monkeypatch.setattr(le.la, "effective", lambda p, s, st, m, c: {"days": None, "source": "x", "n": None})
    r = le.run({"as_of": date(2026, 6, 10), "projects": [], "months": months, "manual": {}, "computed": {},
                "req": {}, "actual": act})
    stage = r["series"]["stage"]
    assert stage["תכנון"][:3] == [None, None, 1] and stage["בדיקות"][5] == 1 and stage["בדיקות"][6] == 0


def test_energization_dates_per_month(monkeypatch):
    monkeypatch.setattr(le.la, "effective", lambda p, s, st, m, c: {"days": DUR.get(st), "source": "x", "n": None})
    base = _base([_p("A"), _p("B", fc=date(2027, 12, 15)), _p("C", stage="טופס 4")])
    t = le.run(base)["targets"]
    i = base["months"].index(date(2027, 12, 1))
    assert t["counts"][i] == 2 and t["names"][str(i)] == ["A", "B"]
    assert t["counts"][0] is None                                     # before the report month: no model
    d = le.run(le.run.__globals__["copy"].deepcopy(base), [{"identifier": "A", "kind": "delay", "months": 2}])["targets"]
    assert d["counts"][i] == 1 and d["counts"][base["months"].index(date(2028, 3, 1))] == 1


def test_far_target_keeps_the_project_in_its_current_stage_from_today():
    pl = le.place(_p(fc=date(2030, 12, 31)), AS_OF, dur)
    assert pl["windows"][0][0] == "עבודה אזרחית" and pl["windows"][0][1] == AS_OF
    assert pl["windows"][0][2] == date(2030, 12, 31) - timedelta(days=30 + 90)   # then the chain as before


def test_unstaged_projects_are_counted_apart_not_as_a_sector(monkeypatch):
    monkeypatch.setattr(le.la, "effective", lambda p, s, st, m, c: {"days": DUR.get(st), "source": "x", "n": None})
    base = _base([_p()])
    base["actual"][date(2026, 10, 1)].append(("expansion", "", ""))
    r = le.run(base)
    assert r["series"]["unstaged"][le.UNSTAGED][0] == 1
    assert "ללא סטטוס" not in r["series"]["sector"] and "" not in r["series"]["stage"]


def test_default_is_scaled_current_stage_from_today_to_fc(monkeypatch):
    monkeypatch.setattr(le.la, "effective", lambda p, s, st, m, c: {"days": DUR.get(st), "source": "x", "n": None})
    assert le.DEFAULT_METHOD == "scaled"
    base = _base([_p(stage="עבודה אזרחית", fc=date(2027, 3, 31))])
    w = le.run(base)["windows"]["P-1"]
    assert w[0][0] == "עבודה אזרחית" and w[0][1] == AS_OF.isoformat()      # every stage walked, from today
    assert next(b for s, a, b in w if s == "בדיקות") in ("2027-03-30", "2027-03-31", "2027-04-01")


def test_fc_by_month_counts_the_files_dates():
    ps = [_p("A", fc=date(2027, 1, 15)), _p("B", fc=date(2027, 1, 20), ptype="new_build"),
          _p("C", fc=date(2026, 1, 1)), _p("D", fc=None), _p("E", fc=date(2031, 1, 1))]
    for p, n in zip(ps, "ABCDE"):
        p["name"] = n
    r = le.fc_by_month(ps, AS_OF)
    i = r["months"].index("2027-01-01")
    assert r["by_type"]["expansion"][i] == 1 and r["by_type"]["new_build"][i] == 1
    assert r["names"][str(i)] == ["A", "B"] and (r["past"], r["none"], r["beyond"]) == (1, 1, 1)


def test_fc_constrained_only_when_it_does_not_fit_and_keeps_stage_details(monkeypatch):
    monkeypatch.setattr(le.la, "effective", lambda p, s, st, m, c: {"days": DUR.get(st), "source": "x", "n": None})
    tight = _p("T", stage="עבודה אזרחית", fc=date(2027, 1, 31))             # needs 240 d, has 67
    roomy = _p("R", stage="עבודה אזרחית", fc=date(2028, 12, 31))
    r = le.run(_base([tight, roomy]))
    assert [c["identifier"] for c in r["compressed"]] == ["T"]
    c = r["compressed"][0]
    assert c["ratio"] < 0.3 and c["target"] == "2027-01-31"
    assert c["stages"][0]["start"] == AS_OF.isoformat() and c["stages"][-1]["end"] == "2027-01-31"
    assert all(x["days"] >= 1 and x["start"] < x["end"] for x in c["stages"])
    assert [x["orig_days"] for x in c["stages"]] == [120, 90, 30]
    w = dict((s, (a, b)) for s, a, b in r["windows"]["R"])                 # roomy: standard, untouched
    assert "fc_constrained" not in le.place(roomy, AS_OF, lambda t, s, st: DUR.get(st), "scaled")["flags"]
    assert w["בדיקות"][1] == "2028-12-31"


def test_no_fc_uses_the_development_plan_and_past_fc_is_not_compressed(monkeypatch):
    monkeypatch.setattr(le.la, "effective", lambda p, s, st, m, c: {"days": DUR.get(st), "source": "x", "n": None})
    p = {**_p("D", fc=None), "dev": date(2028, 6, 30)}
    pl = le.place(p, AS_OF, lambda t, s, st: DUR.get(st), "scaled")
    assert pl["anchor"] == "dev" and "dev_anchor" in pl["flags"] and pl["reason"] is None
    past = le.place(_p("P", fc=date(2026, 6, 1)), AS_OF, lambda t, s, st: DUR.get(st), "scaled")
    assert "past_due" in past["flags"] and not past.get("compressed")
    assert all(a <= b for _, a, b in past["windows"])


def test_resource_fc_view_multiplies_by_compression(monkeypatch):
    monkeypatch.setattr(le.la, "effective", lambda p, s, st, m, c: {"days": DUR.get(st), "source": "x", "n": None})
    base = _base([_p("T", stage="עבודה אזרחית", fc=date(2027, 1, 31))])
    r = le.run(base)
    i = base["months"].index(date(2026, 12, 1))
    plain, fc = r["series"]["resource"]["7"][i], r["series"]["resource_fc"]["7"][i]
    assert plain == 0.5 and fc == 0.5 * le.MAX_INTENSITY                   # civil works at ~0.25 → capped at ×2
