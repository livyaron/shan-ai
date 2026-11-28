from datetime import date

from app.services import fc_feasibility as ff
from app.services import load_engine as le

AS_OF = date(2026, 11, 25)
DUR = {"לקראת ביצוע": 60, "עבודה אזרחית": 120, "הרכבה חשמלית": 90, "בדיקות": 30, "טופס 4": 30}


def _p(ident, stage="עבודה אזרחית", fc=date(2027, 12, 31), ptype="expansion"):
    return {"pid": ident, "identifier": ident, "name": ident, "manager": None, "ptype": ptype, "station": "",
            "stage": stage, "fc": fc, "dev": None, "elapsed": 0}


def test_chance_is_half_at_ratio_one_and_monotone():
    assert ff.chance(1.0) == 0.5
    assert ff.chance(0.5) < 0.1 < ff.chance(0.8) < 0.5 < ff.chance(1.5)
    assert ff.chance(0) == 0.0


def test_assess_one_ratio_level_and_past():
    dur = lambda t, s, st: DUR.get(st)  # noqa: E731
    r = ff.assess_one(_p("A", fc=date(2027, 2, 1)), AS_OF, dur)         # needs 240 d, has 68
    assert r["ratio"] < 0.5 and r["level"] == "red" and r["p"] < 0.05
    ok = ff.assess_one(_p("B", fc=date(2028, 6, 30)), AS_OF, dur)
    assert ok["level"] == "green" and ok["p"] > 0.9
    past = ff.assess_one(_p("C", fc=date(2026, 10, 1)), AS_OF, dur)
    assert past["level"] == "past" and past["p"] == 0.0
    assert ff.assess_one(_p("D", fc=None), AS_OF, dur) is None
    assert ff.assess_one(_p("E", stage="טופס 4"), AS_OF, dur) is None   # already past energization


def test_portfolio_expected_and_range():
    rows = [{"p": 1.0, "level": "green"}, {"p": 0.0, "level": "past"}, {"p": 0.5, "level": "green"}]
    pf = ff.portfolio(rows)
    assert pf["expected"] == 1.5 and pf["n"] == 3 and pf["p10"] == 1 and pf["p90"] == 2
    assert pf["by_level"]["past"] == 1


def test_assess_respects_the_viewers_scope(monkeypatch):
    monkeypatch.setattr(le.la, "effective", lambda p, s, st, m, c: {"days": DUR.get(st), "source": "x", "n": None})
    base = {"as_of": AS_OF, "projects": [_p("A"), _p("B")], "manual": {}, "computed": {}}
    assert [r["identifier"] for r in ff.assess(base, allowed={"B"})["rows"]] == ["B"]
    assert ff.assess(base)["portfolio"]["n"] == 2


def test_future_delay_and_past_future_quadrants():
    dur = lambda t, s, st: DUR.get(st)  # noqa: E731
    tight = ff.assess_one(_p("A", fc=date(2027, 2, 1)), AS_OF, dur)
    ok = ff.assess_one(_p("B", fc=date(2028, 6, 30)), AS_OF, dur)
    assert tight["future_delay_months"] > 5 and ok["future_delay_months"] == 0
    fut = ff.future_delays([tight, ok])
    assert fut["late"] == 1 and fut["buckets"]["בזמן"] == 1
    h = ff.link_history([tight, ok], [{"id": "A", "net_months": 0, "later": 0}, {"id": "B", "net_months": 6, "later": 2}])
    assert tight["quadrant"] == "hidden" and ok["quadrant"] == "recovering"
    assert h["quadrants"]["hidden"] == 1 and ok["past_postponements"] == 2
