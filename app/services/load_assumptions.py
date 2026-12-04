"""הנחות יסוד לניתוח עומסים — stage durations and the resources each stage needs.

One row per (project type × station type × stage); station "" = every station
of that project type. A duration is shown three ways: COMPUTED from the weekly
history (stage runs seen from entry to exit — `load_baseline._segments` over
the engine's `canonical_snaps`), MANUAL (a person's value, with who and why),
and EFFECTIVE (the one the load engine will use, with where it came from).

Effective, first that exists (user decision 2026-11-28: computed + manual):
    manual for type×station → manual for type → computed type×station (n ≥ MIN_N)
    → computed type (n ≥ MIN_N) → computed for the stage over all types (n ≥ MIN_N),
    each only when `trusted` (not biased short by still-open runs)
    → DEFAULT_MONTHS → missing.

Computed durations are a LOWER bound in spirit: ~8 months of history see the
short stages end far more often than the long ones (planning). Open runs are
reported as "לפחות N ימים" next to the median.

Codes come from their owners — project type: lessons_project_link.TYPE_LABELS,
station: project_visual.STATION_LABELS, stage: stage_sectors. `load` is the only
DB read; `computed` / `effective` / `table` are pure; the writers log every
change in load_assumption_changes.
"""
from __future__ import annotations

from collections import defaultdict
from statistics import median
from typing import Any

import pandas as pd
from sqlalchemy import delete, select, text

from app.models import LoadAssumptionChange, LoadDuration, LoadRequirement, LoadResource
from app.services import lessons_project_link as lpl
from app.services import load_baseline as lb
from app.services import pattern_service as ps
from app.services import project_visual as pv
from app.services import stage_sectors as ss

MIN_N = 5
MONTH_DAYS = 30.44
ALL = ""                                   # station "" = every station of the type
TYPES = lpl.TYPE_LABELS
STATIONS = pv.STATION_LABELS
KINDS = {"internal": "עובד פנימי", "contractor": "קבלן", "equipment": "ציוד"}
# T1 (user-approved 2026-12-04): a current stage that already ran past its
# assumed length keeps this many days in the load — one report month. An
# assumption, not a measurement: `overrun_evidence` shows what the history
# says, and the assumptions page recommends a value once there is enough.
OVERRUN_FLOOR_DAYS = 30                 # a stage in no known sector
OVERRUN_APPROVED = "04/12/2026"
# Per sector (user-approved 04/12/2026, stage 3 of the floor analysis): the
# Kaplan–Meier median of the time an overrun stage stayed in it — planning,
# execution; supervision measured 28 → kept 30; project management: median
# not reached, "at least 60". A stage in two sectors takes the longer.
OVERRUN_FLOOR_BY_SECTOR: dict[str, int] = {ss.PLANNING: 100, ss.EXECUTION: 145, ss.SUPERVISION: 30, ss.PM_DEPT: 60}


def overrun_floor(stage: str) -> int:
    """Days an overrun stage keeps in the load, by its sector. Pure."""
    return max((OVERRUN_FLOOR_BY_SECTOR.get(sec, OVERRUN_FLOOR_DAYS) for sec in ss.sectors_for(stage)),
               default=OVERRUN_FLOOR_DAYS)

# A role is entered as a percent of one full-time position (user 2026-11-28):
# 100 = one person for the whole stage, 50 = half their time. The load engine
# turns it into people (÷100). Other units are summed as entered.
PERCENT_UNIT = "אחוז משרה"
DEFAULT_PERCENT = 100


def people(quantity: float, unit: str | None) -> float:
    """A requirement in the load's unit: percent of a position → people. Pure."""
    return quantity / 100 if unit == PERCENT_UNIT else quantity
SOURCES = {"manual": "ידני", "manual_type": "ידני — לכל התחנות", "computed": "מחושב",
           "computed_type": "מחושב — לכל התחנות", "computed_all": "מחושב — כל סוגי הפרויקט",
           "default": "ברירת מחדל", "missing": "חסר"}
# The last link of the chain (user 2026-11-28: "make assumptions for missing
# stage lengths so the graph will not be empty"). Months, per stage, for every
# type — a starting point to overwrite on this page, shown as "ברירת מחדל".
DEFAULT_MONTHS: dict[str, float] = {
    "הקפאת תכולה": 3, "הקפאת תצורה": 3, "תכנון": 12, "קבלת היתר": 12, "בחירת קבלן": 6,
    "לקראת ביצוע": 3, "עבודה אזרחית": 12, "עבודה אזרחית והרכבות": 15, "הרכבה חשמלית": 6,
    "הרכבה חשמלית ובדיקות": 6, "בדיקות": 3, "טופס 4": 3, ss.ENERGY_STORAGE: 18,
}


def stages_for(project_type: str) -> tuple[str, ...]:
    """The stages a project of this type passes through (the storage agreement first for storage)."""
    if project_type == lpl.ENERGY_STORAGE_TYPE:
        return (ss.ENERGY_STORAGE, *ss.STAGE_ORDER)
    return ss.STAGE_ORDER


# ---------------------------------------------------------------- loading

_LINKS_SQL = text("""
    SELECT shan_project_identifier AS identifier, project_type AS l_type, station_type,
           COALESCE(station_type_set, true) AS station_set
    FROM lessons.projects WHERE shan_project_identifier IS NOT NULL AND shan_project_identifier <> ''
""")


async def load(session) -> dict[str, Any]:
    frames = await ps.load_frames(session)
    links = {r["identifier"]: dict(r) for r in (await session.execute(_LINKS_SQL)).mappings().all()}
    manual = {(d.project_type, d.station_type or ALL, d.stage): d
              for d in (await session.execute(select(LoadDuration))).scalars().all()}
    resources = (await session.execute(select(LoadResource).order_by(LoadResource.name))).scalars().all()
    reqs = (await session.execute(select(LoadRequirement))).scalars().all()
    return {"frames": frames, "links": links, "manual": manual, "resources": resources, "requirements": reqs}


def project_class(frames: ps.Frames, links: dict[str, dict[str, Any]]) -> dict[Any, tuple[str | None, str]]:
    """project_id → (project type, station type or ALL). Type: the lessons
    module's when linked, else the file's reading (`master_type`). Station: the
    one a person chose; a mobility project is a mobile substation. Pure."""
    snaps = frames.snaps
    last_stage: dict[Any, Any] = {}
    if not snaps.empty:
        for pid, stage in snaps.sort_values("snapshot_date").groupby("project_id")["stage"].last().items():
            last_stage[pid] = stage
    out: dict[Any, tuple[str | None, str]] = {}
    for r in frames.projects.to_dict("records"):
        link = links.get(r["identifier"])
        ptype = (link or {}).get("l_type") or lpl.master_type(
            {"stage": last_stage.get(r["project_id"]), "project_type": r.get("project_type")})
        station = ALL
        if link and link.get("station_set") and link.get("station_type"):
            station = link["station_type"]
        elif ptype == "mobility":
            station = "mobile_substation"
        out[r["project_id"]] = (ptype, station)
    return out


def computed(frames: ps.Frames, classes: dict[Any, tuple[str | None, str]]) -> dict[tuple[str, str, str], dict[str, Any]]:
    """(type, station, stage) → {n, median_days, open, open_max_days} at three
    levels: type×station, (type, ALL) and (ALL, ALL). Pure."""
    snaps = ps.canonical_snaps(frames.snaps) if not frames.snaps.empty else pd.DataFrame()
    done: dict[tuple[str, str, str], list[int]] = defaultdict(list)
    open_: dict[tuple[str, str, str], list[int]] = defaultdict(list)
    for run in (lb._segments(snaps) if len(snaps) else []):
        ptype, station = classes.get(run["project_id"], (None, ALL))
        stage = run["stage"]
        keys = [(ALL, ALL, stage)]
        if ptype:
            keys.append((ptype, ALL, stage))
            if station != ALL:
                keys.append((ptype, station, stage))
        for k in keys:
            (done if run["complete"] else open_)[k].append(int(run["days"]))
    out = {}
    for k in set(done) | set(open_):
        d, o = done.get(k, []), open_.get(k, [])
        out[k] = {"n": len(d), "median_days": round(median(d)) if d else None,
                  "open": len(o), "open_max_days": max(o) if o else None}
    return out


def trusted(c: dict[str, Any] | None) -> bool:
    """A computed median is used only when it is not biased short: enough
    completed runs, no more runs still open than completed, and no open run
    already longer than the median. The history starts 03/2026, so long stages
    are mostly still open — their few completed runs are the short ones. Pure."""
    if not c or c["n"] < MIN_N or c["median_days"] is None:
        return False
    if c.get("open", 0) > c["n"]:
        return False
    return not (c.get("open_max_days") or 0) > c["median_days"]


def effective(ptype: str, station: str, stage: str, manual: dict, comp: dict) -> dict[str, Any]:
    """The duration the load engine uses, and where it came from. Pure."""
    own = station != ALL
    for source, key in ((("manual", (ptype, station, stage)),) if own else ()) + (
            ("manual_type" if own else "manual", (ptype, ALL, stage)),):
        m = manual.get(key)
        if m is not None and getattr(m, "manual_days", None) is not None:
            return {"days": m.manual_days, "source": source, "n": None}
    for source, key in ((("computed", (ptype, station, stage)),) if own else ()) + (
            ("computed_type" if own else "computed", (ptype, ALL, stage)), ("computed_all", (ALL, ALL, stage))):
        c = comp.get(key)
        if trusted(c):
            return {"days": c["median_days"], "source": source, "n": c["n"]}
    if stage in DEFAULT_MONTHS:
        return {"days": round(DEFAULT_MONTHS[stage] * MONTH_DAYS), "source": "default", "n": None}
    return {"days": None, "source": "missing", "n": None}


KM_MIN_EVENTS = 10      # stages that ended after an overrun — fewer = the CI is wider than the value
KM_MIN_AT_RISK = 5      # stages still at risk where the median is read
RECOMMEND_DIFF = 0.25   # warn when the recommendation is ≥ 25% away from the value in use


def kaplan_meier(data: list[tuple[int, bool]]) -> list[tuple[int, float, int]]:
    """[(t, S(t), at_risk)] at each event time; data = [(time, ended)]. Pure."""
    data = sorted(data)
    n, s, out, i = len(data), 1.0, [], 0
    while i < n:
        t = data[i][0]
        same = [x for x in data[i:] if x[0] == t]
        d = sum(1 for x in same if x[1])
        if d:
            s *= 1 - d / (n - i)
            out.append((t, s, n - i))
        i += len(same)
    return out


def _km_summary(data: list[tuple[int, bool]], lower_bound: bool) -> dict[str, Any]:
    curve = kaplan_meier(data)
    events = sum(1 for _, e in data if e)
    med = next(((t, r) for t, sv, r in curve if sv <= 0.5), None)

    def still(t: int) -> float | None:
        if not data:
            return None
        return round(next((sv for tt, sv, _ in reversed(curve) if tt <= t), 1.0), 2)
    ok = med is not None and events >= KM_MIN_EVENTS and med[1] >= KM_MIN_AT_RISK
    return {"n": len(data), "events": events, "median": med[0] if med else None,
            "at_risk_median": med[1] if med else None, "still_30": still(30), "still_60": still(60),
            "longest_open": max((t for t, e in data if not e), default=None),
            "recommend": med[0] if ok else None, "lower_bound": lower_bound,
            "why_not": None if ok else ("median not reached" if med is None else
                                        "events" if events < KM_MIN_EVENTS else "at_risk")}


def overrun_evidence(frames: ps.Frames, classes: dict[Any, tuple[str | None, str]], manual: dict,
                     comp: dict) -> dict[str, Any]:
    """How long a stage that ran past its effective length stays in it after
    the crossing — Kaplan–Meier per sector (audit 2026-12-04): a stage that
    ended is an event, one still running is right-censored. A stage first seen
    already in progress (before the history starts) is measured from its first
    report, so its result is a LOWER bound and is marked so. A recommendation
    needs KM_MIN_EVENTS ended stages and KM_MIN_AT_RISK at the median. Pure."""
    snaps = ps.canonical_snaps(frames.snaps) if not frames.snaps.empty else pd.DataFrame()
    by: dict[str, list[tuple[int, bool]]] = defaultdict(list)
    alls: list[tuple[int, bool]] = []
    truncated = 0
    for run in (lb._segments(snaps) if len(snaps) else []):
        ptype, station = classes.get(run["project_id"], (None, ALL))
        if not ptype or run["stage"] not in stages_for(ptype):
            continue
        d = effective(ptype, station, run["stage"], manual, comp)["days"]
        if d is None or run["days"] <= d:
            continue
        x = (int(run["days"] - d), bool(run.get("exited", run["complete"])))
        truncated += not run.get("entered", True)
        alls.append(x)
        for sec in ss.sectors_for(run["stage"]):
            if sec in ss.ASSIGNABLE_SECTORS:
                by[ss.SECTORS[sec]].append(x)
    lb_flag = truncated > 0
    sectors = {k: _km_summary(v, lb_flag) for k, v in sorted(by.items(), key=lambda kv: -len(kv[1]))}
    in_use = {ss.SECTORS[k]: v for k, v in OVERRUN_FLOOR_BY_SECTOR.items()}
    for name, v in sectors.items():
        v["in_use"] = in_use.get(name, OVERRUN_FLOOR_DAYS)
        v["differs"] = v["recommend"] is not None and abs(v["recommend"] - v["in_use"]) >= RECOMMEND_DIFF * v["in_use"]
    return {"value": OVERRUN_FLOOR_DAYS, "approved": OVERRUN_APPROVED, "all": _km_summary(alls, lb_flag),
            "sectors": sectors, "truncated": truncated, "min_events": KM_MIN_EVENTS, "min_at_risk": KM_MIN_AT_RISK}


def months(days: int | float | None) -> float | None:
    return None if days is None else round(days / MONTH_DAYS, 1)


def table(ptype: str, station: str, manual: dict, comp: dict, reqs: list[Any]) -> list[dict[str, Any]]:
    """The rows the page draws for one project type × station. Pure."""
    by_stage: dict[str, dict[int, float]] = defaultdict(dict)
    for q in reqs:
        if q.project_type == ptype and (q.station_type or ALL) == station:
            by_stage[q.stage][q.resource_id] = q.quantity
    rows = []
    for stage in stages_for(ptype):
        own = comp.get((ptype, station, stage)) or {}
        m = manual.get((ptype, station, stage))
        eff = effective(ptype, station, stage, manual, comp)
        rows.append({
            "stage": stage, "sectors": [ss.SECTORS[s] for s in ss.STAGE_SECTORS.get(stage, ())],
            "computed_months": months(own.get("median_days")), "n": own.get("n", 0),
            "open": own.get("open", 0), "open_max_months": months(own.get("open_max_days")),
            "manual_months": months(m.manual_days) if m and m.manual_days is not None else None,
            "note": m.note if m else None, "updated_by": m.updated_by if m else None,
            "effective_months": months(eff["days"]), "source": eff["source"], "source_n": eff["n"],
            "requirements": by_stage.get(stage, {}),
        })
    return rows


def coverage(manual: dict, comp: dict) -> dict[str, dict[str, int]]:
    """Per project type: how many stages have an effective duration (station ALL). Pure."""
    out = {}
    for ptype in TYPES:
        st = stages_for(ptype)
        # "have" = a duration someone or the history gave — a default does not count
        have = sum(1 for s in st if effective(ptype, ALL, s, manual, comp)["source"] not in ("default", "missing"))
        out[ptype] = {"have": have, "total": len(st)}
    return out


# ---------------------------------------------------------------- writers (admin)

def _valid_key(ptype: str, station: str, stage: str) -> str | None:
    if ptype not in TYPES:
        return "סוג פרויקט לא מוכר"
    if station != ALL and station not in STATIONS:
        return "סוג תחנה לא מוכר"
    if stage not in stages_for(ptype):
        return "שלב לא מוכר"
    return None


def _log(session, entity: str, key: dict, old: Any, new: Any, by: str) -> None:
    session.add(LoadAssumptionChange(entity=entity, key=key, old_value=old, new_value=new, changed_by=by))


async def set_duration(session, by: str, ptype: str, station: str, stage: str,
                       months_value: float | None, note: str | None) -> str | None:
    if (err := _valid_key(ptype, station, stage)) is not None:
        return err
    if months_value is not None and not (0 < months_value <= 120):
        return "משך בחודשים: בין 0 ל-120"
    days = None if months_value is None else round(months_value * MONTH_DAYS)
    row = (await session.execute(select(LoadDuration).where(
        LoadDuration.project_type == ptype, LoadDuration.station_type == station,
        LoadDuration.stage == stage))).scalar_one_or_none()
    old = row.manual_days if row else None
    if row is None:
        if days is None:
            return None
        session.add(LoadDuration(project_type=ptype, station_type=station, stage=stage,
                                 manual_days=days, note=note or None, updated_by=by))
    else:
        row.manual_days, row.note, row.updated_by = days, (note or None), by
    _log(session, "duration", {"type": ptype, "station": station, "stage": stage}, old, days, by)
    return None


async def add_resource(session, by: str, name: str, kind: str, unit: str) -> str | None:
    name = " ".join((name or "").split())
    if not name:
        return "שם משאב ריק"
    if kind not in KINDS:
        return "סוג משאב לא מוכר"
    if (await session.execute(select(LoadResource).where(LoadResource.name == name))).scalar_one_or_none():
        return "משאב בשם הזה כבר קיים"
    session.add(LoadResource(name=name, kind=kind, unit=" ".join((unit or PERCENT_UNIT).split()) or PERCENT_UNIT))
    _log(session, "resource", {"name": name}, None, {"kind": kind, "unit": unit}, by)
    return None


async def set_requirement(session, by: str, ptype: str, station: str, stage: str,
                          resource_id: int, quantity: float | None) -> str | None:
    if (err := _valid_key(ptype, station, stage)) is not None:
        return err
    if (await session.get(LoadResource, resource_id)) is None:
        return "המשאב לא קיים"
    if quantity is not None and not (0 <= quantity <= 1000):
        return "כמות: בין 0 ל-1000"
    where = (LoadRequirement.project_type == ptype, LoadRequirement.station_type == station,
             LoadRequirement.stage == stage, LoadRequirement.resource_id == resource_id)
    row = (await session.execute(select(LoadRequirement).where(*where))).scalar_one_or_none()
    old = row.quantity if row else None
    if quantity is None:
        if row is not None:
            await session.execute(delete(LoadRequirement).where(*where))
    elif row is None:
        session.add(LoadRequirement(project_type=ptype, station_type=station, stage=stage,
                                    resource_id=resource_id, quantity=quantity, updated_by=by))
    else:
        row.quantity, row.updated_by = quantity, by
    _log(session, "requirement", {"type": ptype, "station": station, "stage": stage, "resource": resource_id},
         old, quantity, by)
    return None


def _num(v: Any) -> float | None:
    if v is None or (isinstance(v, str) and not v.strip()):
        return None
    return float(v)


async def apply(session, user, body: dict[str, Any]) -> dict[str, Any]:
    """One change from the page. {ok, error?}. Commits on success."""
    by = (getattr(user, "username", None) or "").strip()
    action = body.get("action")
    station = str(body.get("station") or ALL)
    if action == "duration":
        err = await set_duration(session, by, str(body.get("type")), station, str(body.get("stage")),
                                 _num(body.get("months")), body.get("note"))
    elif action == "resource":
        err = await add_resource(session, by, str(body.get("name") or ""), str(body.get("kind") or "internal"),
                                 str(body.get("unit") or PERCENT_UNIT))
    elif action == "requirement":
        err = await set_requirement(session, by, str(body.get("type")), station, str(body.get("stage")),
                                    int(body["resource_id"]), _num(body.get("quantity")))
    else:
        return {"ok": False, "error": "פעולה לא מוכרת"}
    if err:
        await session.rollback()
        return {"ok": False, "error": err}
    await session.commit()
    return {"ok": True}
