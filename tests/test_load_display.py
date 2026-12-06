"""load_display — the load screens' view helpers: read-only, numbers from the engine. Pure."""
from datetime import date

from app.services import load_display as ld
from app.services import load_display_config as cfg
from app.services import load_engine as le

AS_OF = date(2026, 11, 25)


def _p(ident, stage="עבודה אזרחית", fc=date(2027, 12, 31), ptype="expansion", elapsed=0):
    return {"pid": ident, "identifier": ident, "name": "שם " + ident, "manager": None, "ptype": ptype, "station": "",
            "stage": stage, "fc": fc, "dev": None, "elapsed": elapsed}


def _base(projects):
    # no manual / computed durations → the engine's DEFAULT_MONTHS, no monkeypatch needed
    months = le.months_between(le.FIRST_MONTH, le.add_months(date(2026, 11, 1), le.HORIZON_MONTHS))
    return {"as_of": AS_OF, "projects": projects, "months": months, "manual": {}, "computed": {}, "req": {},
            "actual": {date(2026, 11, 1): [("expansion", "", "עבודה אזרחית")]}}


PROJECTS = [_p("A"), _p("B", stage="תכנון", fc=date(2029, 6, 30)), _p("C", fc=date(2027, 2, 1)),
            _p("D", stage="הרכבה חשמלית", fc=date(2027, 4, 15)), _p("E", fc=None)]


def test_members_equal_the_series_they_explain():
    base = _base(PROJECTS)
    r = le.run(base)
    mem = ld.members(ld.windows(r), base["months"], AS_OF)
    for view in ("sector", "stage"):
        for key, by_month in mem[view].items():
            for i, ids in by_month.items():
                assert len(ids) == r["series"][view][key][i], (view, key, i)
    ri = ld.report_index(base["months"], AS_OF)
    assert min(i for g in mem["sector"].values() for i in g) > ri           # model months only


def test_rows_match_fc_bars_and_energizations():
    base = _base(PROJECTS)
    r = le.run(base)
    rows = ld.project_rows(base, r)
    fcm = le.fc_by_month(base["projects"], AS_OF)
    for i in range(le.FC_MONTHS):
        assert sum(1 for x in rows if x["fc_i"] == i) == sum(v[i] for v in fcm["by_type"].values())
    for i, n in enumerate(r["targets"]["counts"]):
        assert sum(1 for x in rows if x["en_i"] == i) == (n or 0)
    assert [x["name"] for x in rows] == sorted(x["name"] for x in rows)


def test_unrealistic_uses_the_cut_and_kpis_match():
    base = _base(PROJECTS)
    r = le.run(base)
    low = ld.unrealistic(r)
    assert all(c["ratio"] < cfg.UNREALISTIC_RATIO for c in low)
    assert [c["ratio"] for c in low] == sorted(c["ratio"] for c in low)
    k = ld.kpis(base, r)
    assert k["unrealistic"] == len(low) and k["placed"] == r["placed"] and k["compressed"] == len(r["compressed"])


def test_scenario_a_is_the_engine_and_b_moves_only_the_low_ratio_projects():
    base = _base(PROJECTS)
    r = le.run(base)
    two = ld.two_scenarios(base, r)
    assert two["a"] == r["series"]["sector"]                                  # A = today's engine, untouched
    assert two["targets_a"] == r["targets"]["counts"]
    low = {c["identifier"] for c in ld.unrealistic(r)}
    assert {x["id"] for x in two["rows"]} == low and two["low_n"] == len(low)
    for x in two["rows"]:
        assert x["b"] >= x["a"]                                               # by durations = not earlier than the squeezed FC
    if not low:
        assert two["b"] == two["a"]


def test_b_durations_are_the_current_ones_until_calibrated():
    base = _base(PROJECTS)
    c = ld.calibrated("expansion", "", "תכנון", base)
    assert c["pending"] and c["days"] == round(12 * 30.44) and c["source"] == "ברירת מחדל"
    cfg.CALIBRATED_MONTHS["expansion"] = {"תכנון": 9}
    try:
        c = ld.calibrated("expansion", "", "תכנון", base)
        assert not c["pending"] and c["days"] == round(9 * 30.44)
    finally:
        cfg.CALIBRATED_MONTHS.pop("expansion")
    table = ld.duration_table(base)
    assert all(cell["pending"] for row in table for cell in row["cells"].values())


def test_journeys_flag_a_calibrated_date_after_the_file():
    base = _base(PROJECTS)
    r = le.run(base)
    j = {x["id"]: x for x in ld.journeys(base, r)}
    assert set(j) == set(r["windows"])
    c = j["C"]                                     # FC in 2 months, stages need much longer
    assert c["late"] and c["cal"] > c["fc"] and c["stages"][0]["start"] == AS_OF.isoformat()


def test_compare_reports_lists_moves_and_list_changes():
    prev = _base([_p("A"), _p("C", fc=date(2027, 2, 1)), _p("G")])
    prev["as_of"] = date(2026, 11, 18)
    cur = _base([_p("A", fc=date(2028, 3, 31)), _p("C", fc=date(2027, 2, 1), stage="הרכבה חשמלית"), _p("N")])
    out = ld.compare_reports(cur, le.run(cur), prev, le.run(prev))
    moved = {m["id"]: m for m in out["moved"]}
    assert moved["A"]["months"] > 0 and moved["C"]["stage_prev"] == "עבודה אזרחית" and moved["C"]["months"] is None
    assert [x["id"] for x in out["new"]] == ["N"] and [x["id"] for x in out["gone"]] == ["G"]
    assert out["kpis"]["cur"]["live"] == 3 and out["prev_as_of"] == "2026-11-18"


def test_range_for_reads_the_level_the_value_came_from():
    ranges = {("expansion", "", "תכנון"): {"min_days": 61, "max_days": 365, "n": 3},
              ("", "", "תכנון"): {"min_days": 30, "max_days": 400, "n": 9}}
    assert ld.range_for(ranges, "expansion", "", "תכנון", "computed_all")["n"] == 9
    r = ld.range_for(ranges, "expansion", "", "תכנון", "default")
    assert r["n"] == 3 and r["thin"] and r["min"] == 2.0
    assert ld.range_for({}, "expansion", "", "תכנון", "default") is None


def test_resource_coverage_counts_pairs():
    base = _base(PROJECTS)
    cov = ld.resource_coverage(base)
    assert cov["defined"] == 0 and cov["total"] > 0
    base["req"] = {("expansion", "", "תכנון"): {1: 1.0}}
    cov = ld.resource_coverage(base)
    assert cov["defined"] == 1 and cov["by_sector"]["מגזר תכנון"][0] == 1


def _render(name, **ctx):
    from types import SimpleNamespace

    from app.services.il_format import template_env
    return template_env().get_template(name).render(
        request=SimpleNamespace(url=SimpleNamespace(path="/dashboard/projects/load")),
        current_user=SimpleNamespace(is_admin=True, username="u", role=None, id=1), **ctx)


def test_the_new_screens_render_and_label_the_placeholders():
    from app.services import load_assumptions as la
    base = _base(PROJECTS)
    r = le.run(base)
    tl = {**la.TYPES, "none": "ללא סוג"}
    html = _render("load_compare.html", as_of=AS_OF, payload=ld.two_scenarios(base, r), durations=ld.duration_table(base),
                   types=la.TYPES, type_labels=tl, cfg=cfg)
    assert cfg.PENDING in html and "innerHTML" not in html
    html = _render("load_journey.html", as_of=AS_OF, rows=ld.journeys(base, r), type_labels=tl, stations=la.STATIONS, cfg=cfg)
    assert "מסע הפרויקט" in html and "innerHTML" not in html
    prev = _base(PROJECTS[:3])
    prev["as_of"] = date(2026, 11, 18)
    data = ld.compare_reports(base, r, prev, le.run(prev))
    assert "מה השתנה" in _render("load_changes.html", data=data, cfg=cfg, as_of=data["as_of"])
    assert "צריך לפחות שני דוחות" in _render("load_changes.html", data=None, cfg=cfg, as_of=None)
    html = _render("load_capacity.html", as_of=AS_OF, sectors=ld.sector_peaks(base, r["series"]["sector"]),
                   coverage=ld.resource_coverage(base), cfg=cfg)
    assert cfg.NO_CAPACITY in html
    low = ld.unrealistic(r)
    deck = {"kpis": ld.kpis(base, r), "sectors": ld.sector_peaks(base, r["series"]["sector"]), "low": low[:10],
            "low_n": len(low), "coverage": ld.resource_coverage(base), "pending": ld.pending_durations(base),
            "unplaced": len(r["unplaced"])}
    html = _render("load_present.html", as_of=AS_OF, deck=deck, cfg=cfg)
    assert "החלטות נדרשות" in html and cfg.PENDING in html
    for name in ("load_compare.html", "load_journey.html", "load_capacity.html", "load_present.html"):
        assert "אין עדיין דוח" in _render(name, as_of=None, payload=None, durations=[], types=la.TYPES, type_labels=tl,
                                          rows=None, stations=la.STATIONS, sectors=None, coverage=None, deck=None, cfg=cfg)


def test_assumptions_page_shows_source_range_and_the_resources_empty_state():
    from app.services import load_assumptions as la
    rows = la.table("expansion", la.ALL, {}, {}, [])
    for x in rows:
        x["range"] = {"min": 1.0, "max": 4.0, "n": 2, "thin": True}
    html = _render("load_assumptions.html", engine_params=[], ptype="expansion", station=la.ALL, types=la.TYPES,
                   stations=la.STATIONS, kinds=la.KINDS, sources=la.SOURCES, rows=rows, resources=[], min_n=la.MIN_N,
                   coverage={t: {"have": 0, "total": 1} for t in la.TYPES}, percent_unit=la.PERCENT_UNIT,
                   default_percent=la.DEFAULT_PERCENT)
    assert "k-default" in html and "bar thin" in html and "אין עדיין משאבים" in html and "שלבים מוגדרים" in html
