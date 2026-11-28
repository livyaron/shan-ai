from datetime import date

from app.services import load_alternatives as lalt
from app.services import load_engine as le

AS_OF = date(2026, 11, 25)
DUR = {"תכנון": 365, "קבלת היתר": 365, "בחירת קבלן": 180, "לקראת ביצוע": 90, "עבודה אזרחית": 365,
       "הרכבה חשמלית": 180, "בדיקות": 90, "טופס 4": 90}


def _p(ident="P", stage="תכנון", fc=date(2026, 12, 31), dev=date(2026, 6, 30)):
    return {"pid": 1, "identifier": ident, "name": ident, "manager": None, "ptype": "expansion", "station": "",
            "stage": stage, "fc": fc, "dev": dev, "elapsed": 0}


def _dur(t, s, st):
    return DUR.get(st)


def test_scaled_keeps_the_current_stage_today_and_hits_the_target():
    pl = le.place(_p(), AS_OF, _dur, "scaled")
    assert pl["windows"][0][0] == "תכנון" and pl["windows"][0][1] == AS_OF
    end = next(b for s, a, b in pl["windows"] if s == "בדיקות")
    assert abs((end - date(2026, 12, 31)).days) <= 7 and pl["ratio"] < 0.05


def test_standard_drops_the_current_stage_and_forward_ignores_the_target():
    std = le.place(_p(), AS_OF, _dur, "standard")
    assert std["windows"][0][0] != "תכנון" or std["windows"][0][2] <= AS_OF + le.timedelta(days=1)
    fwd = le.place(_p(), AS_OF, _dur, "forward")
    assert fwd["windows"][0] == ("תכנון", AS_OF, AS_OF + le.timedelta(days=365))


def test_anchor_dev_and_ratio_buckets():
    projs = lalt.anchored([_p()], "dev", {}, AS_OF)
    assert projs[0]["fc"] == date(2026, 6, 30)
    assert lalt._bucket(0.3) == "lt_0.5" and lalt._bucket(1.0) == "0.8-1.2" and lalt._bucket(2) == "gt_1.2"


def test_measure_runs_every_alternative(monkeypatch):
    monkeypatch.setattr(le.la, "effective", lambda p, s, st, m, c: {"days": DUR.get(st), "source": "x", "n": None})
    base = {"as_of": AS_OF, "projects": [_p(), _p("Q", "עבודה אזרחית", date(2027, 6, 30), None)],
            "months": le.months_between(date(2026, 10, 1), date(2029, 12, 1)), "manual": {}, "computed": {},
            "req": {}, "actual": {date(2026, 11, 1): [("expansion", "", "תכנון")]}}
    m = lalt.measure(base, {})
    assert set(m["alts"]) == {f"{a}|{k}" for a in lalt.ANCHORS for k in ("standard", "scaled")} | {"assumptions|forward"}
    assert m["dates"]["both"] == 1 and m["alts"]["dev|standard"]["no_anchor"] == 1
    assert m["alts"]["fc|scaled"]["ratio"]["buckets"]
