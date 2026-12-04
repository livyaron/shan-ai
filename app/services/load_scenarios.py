"""תרחישים אוטומטיים — what-ifs built from what the system already measured.

No new guess. Every scenario is a rule over numbers another module computed:

    realistic   each target moves by its current stage's historical slip rate
                (forecast_reliability: net slip months per project-year) times
                the years left to the target; a stage with a small sample
                uses the overall rate
    risk        projects at the 🔴 / 🟠 handling levels (insight_triage) move
                once more by the typical size of a move in their stage
                (forecast_reliability median_move_months)
    frozen      projects the weekly report calls frozen / under cancellation
                review (pattern engine FROZEN) leave the load
    stuck       a project stuck 24+ weeks (insight_triage.LONG_STUCK_WEEKS)
                stays stuck as long again: its target moves by the weeks it
                already spent
    combined    realistic + frozen + stuck (risk is left out: it overlaps realistic)

The scenarios are changes for load_engine.run — the live data is never touched.
`build` and `summary` are pure; `compute` reads through the existing loaders.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import date
from typing import Any

from app.services import forecast_reliability as fr
from app.services import insight_triage as it
from app.services import load_engine as le
from app.services import pattern_service as ps

YEAR_DAYS = 365.25
WEEK_MONTHS = 7 / 30.44
META = {
    "realistic": {"icon": "📉", "name": "קצב ההחלקה ההיסטורי",
                  "rule": "כל יעד זז לפי קצב ההחלקה שנמדד בשלב שבו הפרויקט נמצא, כפול השנים שנשארו עד היעד."},
    "risk": {"icon": "🔴", "name": "פרויקטים בסיכון זזים שוב",
             "rule": "פרויקטים ברמת טיפול 🔴/🟠 נדחים פעם נוספת, בגודל הדחייה הטיפוסי בשלב שלהם."},
    "frozen": {"icon": "🧊", "name": "המוקפאים יוצאים",
               "rule": "פרויקטים שהדיווח מתאר כמוקפאים או בבחינת ביטול — יוצאים מהעומס."},
    "stuck": {"icon": "⏳", "name": "התקיעה נמשכת",
              "rule": f"פרויקט שתקוע {it.LONG_STUCK_WEEKS}+ שבועות בשלב נשאר תקוע עוד אותו זמן — היעד זז בהתאם."},
    "combined": {"icon": "🧭", "name": "התמונה המשולבת",
                 "rule": "קצב ההחלקה ההיסטורי + המוקפאים יוצאים + התקיעה נמשכת."},
}


def _rate(rel: dict[str, Any], stage: str) -> dict[str, Any]:
    r = (rel.get("by_stage") or {}).get(stage)
    if not r or r.get("small_sample") or r.get("slip_months_per_year") is None:
        return rel.get("all") or {}
    return r


def build(base: dict[str, Any], rel: dict[str, Any], engine_rows: list[dict[str, Any]],
          tri: dict[str, dict]) -> list[dict[str, Any]]:
    """[{key, icon, name, rule, changes, why: {identifier: text}}]. Pure."""
    as_of: date = base["as_of"]
    live = {p["identifier"]: p for p in base["projects"]}
    rows = {r["identifier"]: r for r in engine_rows if r["identifier"] in live}
    out: dict[str, dict[str, Any]] = {k: {"changes": [], "why": {}} for k in META}

    for ident, p in live.items():
        stage = p.get("stage") or ""
        r = _rate(rel, stage)
        per_year = r.get("slip_months_per_year")
        target = p.get("fc") or (p.get("dev") if "T5" in le.P0_FIXES else None)   # T5: DEV slips like any target
        if target and per_year and per_year > 0 and target > as_of:
            months = round(per_year * (target - as_of).days / YEAR_DAYS)
            if months > 0:
                out["realistic"]["changes"].append({"identifier": ident, "kind": "delay", "months": months})
                out["realistic"]["why"][ident] = f"{per_year} ח׳ לשנה בשלב · +{months} ח׳"
        level = (tri.get(ident) or {}).get("level")
        move = r.get("median_move_months")
        if level in (it.ESCALATE, it.WEEK) and move:
            m = max(1, round(move))
            out["risk"]["changes"].append({"identifier": ident, "kind": "delay", "months": m})
            reasons = (tri.get(ident) or {}).get("reasons") or []
            out["risk"]["why"][ident] = (reasons[0]["text"] if reasons else it.LEVELS[level]["label"]) + f" · +{m} ח׳"
        row = rows.get(ident) or {}
        if row.get("frozen"):
            out["frozen"]["changes"].append({"identifier": ident, "kind": "cancel", "months": 0})
            out["frozen"]["why"][ident] = "מוקפא / בבחינת ביטול לפי הדיווח"
        weeks = row.get("weeks_in_stage")
        if weeks is not None and weeks >= it.LONG_STUCK_WEEKS:
            m = max(1, round(weeks * WEEK_MONTHS))
            out["stuck"]["changes"].append({"identifier": ident, "kind": "delay", "months": m})
            out["stuck"]["why"][ident] = f"{'לפחות ' if row.get('weeks_lower_bound') else ''}{weeks} שבועות ב{stage} · +{m} ח׳"

    combined: dict[str, dict[str, Any]] = {}
    for key in ("realistic", "stuck"):
        for c in out[key]["changes"]:
            prev = combined.get(c["identifier"])
            combined[c["identifier"]] = {**c, "months": (prev["months"] if prev else 0) + c["months"]}
    for c in out["frozen"]["changes"]:
        combined[c["identifier"]] = c
    out["combined"]["changes"] = list(combined.values())
    out["combined"]["why"] = {i: " · ".join(x for x in (out[k]["why"].get(i) for k in ("realistic", "stuck", "frozen")) if x)
                              for i in combined}
    return [{"key": k, **META[k], **out[k]} for k in META]


def _year_sums(series: dict[str, list[float]], months: list[date]) -> dict[str, dict[int, float]]:
    out: dict[str, dict[int, float]] = defaultdict(lambda: defaultdict(float))
    for key, vals in series.items():
        for m, v in zip(months, vals):
            out[key][m.year] = round(out[key][m.year] + (v or 0), 1)
    return {k: dict(v) for k, v in out.items()}


def summary(baseline: dict[str, Any], scen: dict[str, Any], months: list[date], as_of: date) -> dict[str, Any]:
    """Per sector: project-months per year (base vs scenario) and the peak month. Pure."""
    first = next((i for i, m in enumerate(months) if m >= date(as_of.year, as_of.month, 1)), 0)
    base_s, sc_s = baseline["series"]["sector"], scen["series"]["sector"]
    sectors = sorted(set(base_s) | set(sc_s))
    years = sorted({m.year for m in months[first:]})
    by = {}
    for k in sectors:
        a = base_s.get(k, [0] * len(months))[first:]
        b = sc_s.get(k, [0] * len(months))[first:]
        ya = _year_sums({k: a}, months[first:]).get(k, {})
        yb = _year_sums({k: b}, months[first:]).get(k, {})
        a = [v or 0 for v in a]
        b = [v or 0 for v in b]
        ia = max(range(len(a)), key=a.__getitem__) if a else 0
        ib = max(range(len(b)), key=b.__getitem__) if b else 0
        by[k] = {"years": {y: [ya.get(y, 0), yb.get(y, 0)] for y in years},
                 "peak": [[months[first + ia].isoformat(), a[ia] if a else 0], [months[first + ib].isoformat(), b[ib] if b else 0]]}
    return {"sectors": by, "years": years}


async def compute(session) -> dict[str, Any]:
    base = await le.snapshot(session)
    if base["as_of"] is None:
        return {"as_of": None}
    frames, p = await ps.frames_and_patterns(session)
    rel = fr.analyse(frames)
    tri = it.triage_all(p)
    scenarios = build(base, rel, p.get("projects", []), tri)
    baseline = le.run(base)
    names = {x["identifier"]: x["name"] for x in base["projects"]}
    for s in scenarios:
        run = le.run(base, s["changes"])
        s["series"] = run["series"]
        s["placed"] = run["placed"]
        s["summary"] = summary(baseline, run, base["months"], base["as_of"])
        s["projects"] = sorted(({"identifier": i, "name": names.get(i, i), "why": w} for i, w in s.pop("why").items()),
                               key=lambda x: x["name"])
        s["affected"] = len(s["changes"])
    return {"as_of": base["as_of"], "months": base["months"], "baseline": baseline, "scenarios": scenarios,
            "rates": {"all": rel.get("all"), "by_stage": rel.get("by_stage")}}
