"""View helpers for the load screens — read-only, display only.

Nothing here changes how the engine places a project or what it counts: every
number comes from load_engine / load_assumptions as they are, re-shaped for a
screen (who is behind a number, the previous report, scenario B). Scenario B
(Yaron 2026-12-04) re-places only the projects under
load_display_config.UNREALISTIC_RATIO, forward from today, with the durations
in load_display_config.CALIBRATED_MONTHS — empty until the managers calibrate,
so B uses the engine's current durations and is labelled PENDING.

Pure, except the `*_context` loaders (one DB read each, through the engine's
own loaders).
"""
from __future__ import annotations

import dataclasses
from collections import defaultdict
from datetime import date
from typing import Any

import pandas as pd

from app.services import load_assumptions as la
from app.services import load_baseline as lb
from app.services import load_display_config as cfg
from app.services import load_engine as le
from app.services import pattern_service as ps
from app.services import stage_sectors as ss

MEMBER_MONTHS = 24          # who is behind a number: the months the heat map shows
PEAK_MONTHS = 24
EXECUTION = ss.SECTORS[ss.EXECUTION]
SECTOR_ORDER = [ss.SECTORS[k] for k in ss.ASSIGNABLE_SECTORS]


def report_index(months: list[date], as_of: date) -> int:
    """The report month's index in `months` (0 when absent — as the page's JS does). Pure."""
    return next((i for i, m in enumerate(months) if (m.year, m.month) == (as_of.year, as_of.month)), 0)


def unrealistic(result: dict[str, Any]) -> list[dict[str, Any]]:
    """Compressed projects whose urgency ratio is under the cut, lowest first. Pure."""
    return sorted((c for c in result["compressed"] if c["ratio"] < cfg.UNREALISTIC_RATIO), key=lambda c: c["ratio"])


def windows(result: dict[str, Any]) -> dict[str, list[tuple[str, date, date]]]:
    """result["windows"] back to dates. Pure."""
    return {k: [(s, date.fromisoformat(a), date.fromisoformat(b)) for s, a, b in v] for k, v in result["windows"].items()}


def members(placed: dict[str, list[tuple[str, date, date]]], months: list[date], as_of: date,
            n: int = MEMBER_MONTHS) -> dict[str, dict[str, dict[int, list[str]]]]:
    """{"sector"|"stage": {key: {month index: [identifier]}}} for the first `n`
    model months — the same membership rule as load_engine.series (the 15th,
    then T8's midpoint), so each list's length equals the series value. Pure."""
    report_month = date(as_of.year, as_of.month, 1)
    out: dict[str, Any] = {"sector": defaultdict(lambda: defaultdict(list)), "stage": defaultdict(lambda: defaultdict(list))}
    first = next((i for i, m in enumerate(months) if m > report_month), len(months))
    for i in range(first, min(len(months), first + n)):
        m = months[i]
        mid = date(m.year, m.month, le.MID)
        for ident, ws in placed.items():
            hit = next((s for s, a, b in ws if a <= mid < b), None)
            if hit is not None and ss.sectors_for(hit) != (ss.UNKNOWN,):
                out["stage"][hit][i].append(ident)
                for sec in ss.sectors_for(hit):
                    out["sector"][ss.SECTORS[sec]][i].append(ident)
            counted = {s for s, a, b in ws if a <= mid < b}
            secs = {sec for s in counted for sec in ss.sectors_for(s)}
            for s, a, b in ws:
                if s in counted or le._covers_a_mid(a, b) or le._month_start(a + (b - a) / 2) != m:
                    continue
                out["stage"][s][i].append(ident)
                counted.add(s)
                for sec in ss.sectors_for(s):
                    if sec not in secs:
                        out["sector"][ss.SECTORS[sec]][i].append(ident)
                        secs.add(sec)
    return {v: {k: dict(d) for k, d in g.items()} for v, g in out.items()}


def _energize_end(ws: list[tuple[str, date, date]]) -> date | None:
    ends = [b for s, _, b in ws if le._energizes(s)]
    return ends[-1] if ends else None


def project_rows(base: dict[str, Any], result: dict[str, Any]) -> list[dict[str, Any]]:
    """One row per live project for the side panels: type, stage, FC, ratio, and
    the month index of its FC bar (fc_by_month's rule) and of its energization
    (energizations' rule). Sorted by name. Pure."""
    as_of, months = base["as_of"], base["months"]
    fc_start = le._month_start(as_of)
    fc_index = {le.add_months(fc_start, i): i for i in range(le.FC_MONTHS)}
    m_index = {m: i for i, m in enumerate(months)}
    first = le._month_start(as_of)
    ratio = {c["identifier"]: c["ratio"] for c in result["compressed"]}
    ws = windows(result)
    out = []
    for p in base["projects"]:
        fc = p.get("fc")
        end = _energize_end(ws.get(p["identifier"], []))
        en_i = m_index.get(le._month_start(end)) if end else None
        out.append({"id": p["identifier"], "name": p["name"], "type": p.get("ptype") or "none",
                    "stage": p.get("stage") or "", "station": p.get("station") or "",
                    "fc": fc.isoformat() if fc else None, "ratio": ratio.get(p["identifier"]),
                    "placed": p["identifier"] in ws,
                    "fc_i": fc_index.get(le._month_start(fc)) if fc and fc >= as_of else None,
                    "en_i": en_i if en_i is not None and months[en_i] >= first else None})
    return sorted(out, key=lambda r: r["name"])


def kpis(base: dict[str, Any], result: dict[str, Any]) -> dict[str, Any]:
    """The four cards of the main page, computed the way its script does. Pure."""
    months = base["months"]
    ri = report_index(months, base["as_of"])
    exe = [v or 0 for v in (result["series"]["sector"].get(EXECUTION) or [])[ri + 1:ri + 1 + PEAK_MONTHS]]
    pk = max(exe, default=0)
    return {"live": len(base["projects"]), "placed": result["placed"],
            "energize_12": sum(v or 0 for v in result["targets"]["counts"][ri:ri + 12]),
            "peak_exec": pk, "peak_month": months[ri + 1 + exe.index(pk)].isoformat() if pk else None,
            "unrealistic": len(unrealistic(result)), "compressed": len(result["compressed"]),
            "unplaced": len(result["unplaced"])}


def sector_peaks(base: dict[str, Any], series: dict[str, list]) -> dict[str, dict[str, Any]]:
    """Per sector: the report month's value, next month, in 6 months and the
    peak of the next PEAK_MONTHS (with its month). Pure."""
    months = base["months"]
    ri = report_index(months, base["as_of"])
    out = {}
    for k in SECTOR_ORDER:
        vals = series.get(k)
        if not vals:
            continue
        fut = [v or 0 for v in vals[ri + 1:ri + 1 + PEAK_MONTHS]]
        pk = max(fut, default=0)
        out[k] = {"now": vals[ri], "next": fut[0] if fut else None, "in6": fut[5] if len(fut) > 5 else None,
                  "peak": pk, "peak_month": months[ri + 1 + fut.index(pk)].isoformat() if fut else None}
    return out


# ---------------------------------------------------------------- scenario B (Yaron 2026-12-04)

def calibrated(ptype: str | None, station: str, stage: str, base: dict[str, Any]) -> dict[str, Any]:
    """Scenario B's duration for a stage: the managers' calibrated value when
    load_display_config has one, else the engine's effective duration — PENDING. Pure."""
    m = cfg.CALIBRATED_MONTHS.get(ptype or "", {}).get(stage)
    if m is not None:
        return {"days": round(m * la.MONTH_DAYS), "source": cfg.CALIBRATED_SOURCE, "n": None, "pending": False}
    eff = la.effective(ptype or "", station or la.ALL, stage, base["manual"], base["computed"])
    return {"days": eff["days"], "source": la.SOURCES[eff["source"]], "n": eff["n"], "pending": True}


def _dur_a(base: dict[str, Any]):
    def dur(ptype, station, stage):
        return la.effective(ptype, station, stage, base["manual"], base["computed"])["days"]
    return dur


def _dur_b(base: dict[str, Any]):
    def dur(ptype, station, stage):
        return calibrated(ptype, station, stage, base)["days"]
    return dur


def place_both(base: dict[str, Any], low: set[str]) -> tuple[dict, dict, dict]:
    """(placed A, placed B, forward-by-calibrated per project). A = the engine's
    own placement; B = A, except the `low` projects: forward from today on the
    calibrated durations. Pure."""
    as_of, method = base["as_of"], base.get("method", le.DEFAULT_METHOD)
    da, db = _dur_a(base), _dur_b(base)
    pa, pb, fwd = {}, {}, {}
    for p in base["projects"]:
        a = le.place(p, as_of, da, method)
        if a["reason"]:
            continue
        pa[p["identifier"]] = a
        b = le.place(p, as_of, db, "forward")
        fwd[p["identifier"]] = None if b["reason"] else b
        pb[p["identifier"]] = b if p["identifier"] in low and not b["reason"] else a
    return pa, pb, fwd


def two_scenarios(base: dict[str, Any], result: dict[str, Any]) -> dict[str, Any]:
    """Scenario A (by the file's FC) and B (by calibrated durations) on one
    axis: sector series, energizations, and a dumbbell row per low-ratio
    project. Pure."""
    as_of, months = base["as_of"], base["months"]
    low_rows = unrealistic(result)
    low = {c["identifier"] for c in low_rows}
    pa, pb, _ = place_both(base, low)
    names = {p["identifier"]: p["name"] for p in base["projects"]}
    sa = le.series(base["projects"], pa, months, as_of, base["actual"], base["req"])["sector"]
    sb = le.series(base["projects"], pb, months, as_of, base["actual"], base["req"])["sector"]
    by_id = {p["identifier"]: p for p in base["projects"]}
    rows = []
    for c in low_rows:
        a_end, b_end = _energize_end(pa[c["identifier"]]["windows"]), _energize_end(pb[c["identifier"]]["windows"])
        rows.append({"id": c["identifier"], "name": c["name"], "stage": c["stage"], "ratio": c["ratio"],
                     "type": by_id[c["identifier"]].get("ptype") or "none",
                     "a": a_end.isoformat() if a_end else None, "b": b_end.isoformat() if b_end else None,
                     "gap": round((b_end - a_end).days / la.MONTH_DAYS, 1) if a_end and b_end else None})
    rows.sort(key=lambda r: -(r["gap"] or 0))
    return {"months": [m.isoformat() for m in months], "as_of": as_of.isoformat(),
            "a": sa, "b": sb, "low_n": len(low),
            "targets_a": le.energizations({k: v for k, v in pa.items()}, months, as_of, names)["counts"],
            "targets_b": le.energizations({k: v for k, v in pb.items()}, months, as_of, names)["counts"],
            "rows": rows, "capacity": cfg.SECTOR_CAPACITY}


def duration_table(base: dict[str, Any]) -> list[dict[str, Any]]:
    """Scenario B's durations per stage × project type (station ALL), each with
    its source and PENDING until calibrated. Pure."""
    stages: list[str] = []
    for t in la.TYPES:
        for s in la.stages_for(t):
            if s not in stages:
                stages.append(s)
    out = []
    for s in stages:
        cells = {}
        for t in la.TYPES:
            if s in la.stages_for(t):
                c = calibrated(t, la.ALL, s, base)
                cells[t] = {**c, "months": la.months(c["days"])}
        out.append({"stage": s, "cells": cells})
    return out


# ---------------------------------------------------------------- journey

def journeys(base: dict[str, Any], result: dict[str, Any]) -> list[dict[str, Any]]:
    """Per placed project: its stages on the calendar (the engine's windows),
    the file's FC, the date by calibrated durations, and each stage's assumed
    length with its source. Pure."""
    _, _, fwd = place_both(base, set())
    ws = windows(result)
    comp = {c["identifier"]: {x["stage"]: x["orig_days"] for x in c["stages"]} for c in result["compressed"]}
    ratio = {c["identifier"]: c["ratio"] for c in result["compressed"]}
    out = []
    for p in base["projects"]:
        w = ws.get(p["identifier"])
        if not w:
            continue
        station = p.get("station") or la.ALL
        stages = []
        for s, a, b in w:
            eff = la.effective(p.get("ptype") or "", station, s, base["manual"], base["computed"])
            cal = calibrated(p.get("ptype"), station, s, base)
            stages.append({"stage": s, "start": a.isoformat(), "end": b.isoformat(), "days": (b - a).days,
                           "assumed": la.months(eff["days"]), "source": la.SOURCES[eff["source"]], "n": eff["n"],
                           "orig": la.months(comp.get(p["identifier"], {}).get(s)),
                           "sectors": [ss.SECTORS[x] for x in ss.sectors_for(s)], "pending": cal["pending"]})
        f = fwd.get(p["identifier"])
        cal_date = f.get("forward") if f else None
        anchor = p.get("fc") or p.get("dev")
        out.append({"id": p["identifier"], "name": p["name"], "type": p.get("ptype") or "none",
                    "station": p.get("station") or "", "stage": p.get("stage") or "",
                    "sector": [ss.SECTORS[x] for x in ss.sectors_for(p.get("stage"))],
                    "fc": anchor.isoformat() if anchor else None, "anchor": "fc" if p.get("fc") else "dev",
                    "cal": cal_date.isoformat() if cal_date else None, "ratio": ratio.get(p["identifier"]),
                    "late": bool(cal_date and anchor and (cal_date - anchor).days > le.TOLERANCE_DAYS),
                    "stages": stages})
    return sorted(out, key=lambda r: r["name"])


# ---------------------------------------------------------------- assumptions: range per duration

def duration_ranges(frames: ps.Frames, classes: dict) -> dict[tuple[str, str, str], dict[str, int]]:
    """(type, station, stage) → {min_days, max_days, n} of the COMPLETED stage
    runs — the same runs and keys as load_assumptions.computed. Pure."""
    snaps = ps.canonical_snaps(frames.snaps) if not frames.snaps.empty else pd.DataFrame()
    done: dict[tuple[str, str, str], list[int]] = defaultdict(list)
    for run in (lb._segments(snaps) if len(snaps) else []):
        if not run["complete"]:
            continue
        ptype, station = classes.get(run["project_id"], (None, la.ALL))
        keys = [(la.ALL, la.ALL, run["stage"])]
        if ptype:
            keys.append((ptype, la.ALL, run["stage"]))
            if station != la.ALL:
                keys.append((ptype, station, run["stage"]))
        for k in keys:
            done[k].append(int(run["days"]))
    return {k: {"min_days": min(v), "max_days": max(v), "n": len(v)} for k, v in done.items()}


_RANGE_KEY = {"computed": 0, "computed_type": 1, "computed_all": 2}


def range_for(ranges: dict, ptype: str, station: str, stage: str, source: str) -> dict[str, Any] | None:
    """The range behind a row: the level its computed value came from, else the
    most specific level that has runs. In months. Pure."""
    keys = [(ptype, station, stage), (ptype, la.ALL, stage), (la.ALL, la.ALL, stage)]
    if source in _RANGE_KEY:
        keys = keys[_RANGE_KEY[source]:]
    r = next((ranges[k] for k in keys if k in ranges), None)
    if not r:
        return None
    return {"min": la.months(r["min_days"]), "max": la.months(r["max_days"]), "n": r["n"], "thin": r["n"] < la.MIN_N}


# ---------------------------------------------------------------- resources

def resource_coverage(base: dict[str, Any]) -> dict[str, Any]:
    """How many (project type × stage) pairs have at least one resource
    requirement (station ALL), overall and per sector. Pure."""
    have = {(t, s) for (t, st, s), q in base.get("req", {}).items() if st == la.ALL and q}
    pairs = [(t, s) for t in la.TYPES for s in la.stages_for(t)]
    by = {k: [0, 0] for k in SECTOR_ORDER}
    for t, s in pairs:
        for sec in ss.STAGE_SECTORS.get(s, ()):
            label = ss.SECTORS[sec]
            if label in by:
                by[label][1] += 1
                by[label][0] += (t, s) in have
    return {"defined": sum(1 for x in pairs if x in have), "total": len(pairs), "by_sector": by}


def pending_durations(base: dict[str, Any]) -> int:
    """(type × stage) durations on the default — the ones waiting for the managers. Pure."""
    return sum(1 for t in la.TYPES for s in la.stages_for(t)
               if la.effective(t, la.ALL, s, base["manual"], base["computed"])["source"] == "default")


# ---------------------------------------------------------------- previous report

def _base_at(data: dict[str, Any], classes: dict, comp: dict, upto: date | None) -> dict[str, Any] | None:
    """load_engine.snapshot's inputs as of the report `upto` (None = the
    latest), with TODAY's assumptions — so a difference is the file's. Pure."""
    frames = data["frames"]
    if upto is not None:
        mapping = ps.report_dates(frames.snaps)
        keep = [d for d, r in mapping.items() if r <= upto]
        frames = dataclasses.replace(frames, snaps=frames.snaps[frames.snaps["snapshot_date"].isin(keep)])
    projects, as_of, snaps = le.current_projects(frames, classes)
    if as_of is None:
        return None
    months = le.months_between(le.FIRST_MONTH, le.add_months(le._month_start(as_of), le.HORIZON_MONTHS))
    return {"as_of": as_of, "projects": projects, "months": months, "manual": data["manual"], "computed": comp,
            "req": le._req_lookup(data["requirements"], {r.id: r.unit for r in data["resources"]}),
            "actual": le.actual_by_month(snaps, classes, months, as_of), "resources": data["resources"]}


def compare_reports(cur: dict[str, Any], cur_r: dict[str, Any], prev: dict[str, Any], prev_r: dict[str, Any]) -> dict[str, Any]:
    """What changed between two reports: KPI deltas, sector peaks, projects
    whose FC or stage moved, who entered / left the unrealistic list, who
    joined / left the live list. Pure."""
    a = {p["identifier"]: p for p in prev["projects"]}
    b = {p["identifier"]: p for p in cur["projects"]}
    moved = []
    for ident in sorted(set(a) & set(b)):
        x, y = a[ident], b[ident]
        fc_d = (y["fc"] - x["fc"]).days if x.get("fc") and y.get("fc") else None
        stage_moved = (x.get("stage") or "") != (y.get("stage") or "")
        fc_set = bool(x.get("fc")) != bool(y.get("fc"))
        if (fc_d or 0) == 0 and not stage_moved and not fc_set:
            continue
        moved.append({"id": ident, "name": y["name"], "fc_prev": x["fc"].isoformat() if x.get("fc") else None,
                      "fc": y["fc"].isoformat() if y.get("fc") else None,
                      "months": round(fc_d / la.MONTH_DAYS, 1) if fc_d else None,
                      "stage_prev": x.get("stage") or "", "stage": y.get("stage") or ""})
    moved.sort(key=lambda r: (-abs(r["months"] or 0), r["name"]))
    ua = {c["identifier"]: c for c in unrealistic(prev_r)}
    ub = {c["identifier"]: c for c in unrealistic(cur_r)}
    pick = lambda d, ids: sorted(({"id": i, "name": d[i]["name"], "ratio": d[i].get("ratio")} for i in ids),  # noqa: E731
                                 key=lambda r: r["name"])
    return {"as_of": cur["as_of"].isoformat(), "prev_as_of": prev["as_of"].isoformat(),
            "kpis": {"cur": kpis(cur, cur_r), "prev": kpis(prev, prev_r)},
            "sectors": {"cur": sector_peaks(cur, cur_r["series"]["sector"]),
                        "prev": sector_peaks(prev, prev_r["series"]["sector"])},
            "moved": moved,
            "entered": pick(ub, set(ub) - set(ua)), "left": pick(ua, set(ua) - set(ub)),
            "new": pick(b, set(b) - set(a)), "gone": pick(a, set(a) - set(b))}


async def changes_context(session) -> dict[str, Any] | None:
    """The latest report against the one before it (one DB read). None when
    there are fewer than two reports."""
    data = await la.load(session)
    frames = data["frames"]
    reports = sorted(set(ps.report_dates(frames.snaps).values())) if not frames.snaps.empty else []
    if len(reports) < 2:
        return None
    classes = la.project_class(frames, data["links"])
    comp = la.computed(frames, classes)
    cur, prev = _base_at(data, classes, comp, None), _base_at(data, classes, comp, reports[-2])
    if cur is None or prev is None or prev["as_of"] >= cur["as_of"]:
        return None
    return compare_reports(cur, le.run(cur), prev, le.run(prev))
