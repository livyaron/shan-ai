"""Who the load engine sees, and why the rest is out — one log line, counts only.

Read-only diagnostic (user, 2026-12-04, before the P0 fixes). Walks every
active project in the projects table through the same filters the engine uses,
in order, and gives each the FIRST reason it drops out:

    not_in_last_report → out_of_load (קדם ניידות) → closed stage
    → live → engine reason (no_type / stage_unknown / missing_duration / no_target)
    → placed → no stage before energization (fc_feasibility skips it) → assessed

Each reason also carries the full set of reasons a project has (a project with
no type AND no stage is counted under both), so no "other" bucket is left.
It adds the integrity counts behind findings T1/T2/T5/T6/T8 and the sector
series for the next 24 months — the "before" side of the P0 comparison.
Numbers and stage/type labels only, never a project or a person.
`compute` is pure; `snapshot` reads through the engine's own loaders.
"""
from __future__ import annotations

import json
from collections import Counter
from datetime import date
from typing import Any

import pandas as pd

from app.services import fc_feasibility as ff
from app.services import lessons_project_link as lpl
from app.services import load_assumptions as la
from app.services import load_engine as le
from app.services import pattern_service as ps
from app.services import stage_sectors as ss

LOG_PREFIX = "LOAD_POPULATION "
HORIZON = 24


def _all_reasons(p: dict[str, Any], dur) -> list[str]:
    """Every reason place() could give, not only the first. Pure."""
    out = []
    if not p.get("ptype"):
        out.append("no_type")
    if not p.get("stage"):
        out.append("empty_stage")
    rem = le.remaining(p.get("stage") or "")
    if p.get("stage") and not rem:
        out.append("stage_unknown")
    if rem and p.get("ptype") and any(dur(p["ptype"], p.get("station") or la.ALL, s) is None for s in rem):
        out.append("missing_duration")
    if not p.get("fc") and not p.get("dev"):
        out.append("no_target")
    return out


def compute(frames: ps.Frames, base: dict[str, Any]) -> dict[str, Any]:
    as_of: date = base["as_of"]
    projects = frames.projects
    active = projects[projects["is_active"].fillna(False).astype(bool)]
    snaps = ps.canonical_snaps(frames.snaps) if not frames.snaps.empty else pd.DataFrame()
    at_last = snaps[snaps["report_date"] == as_of] if not snaps.empty else snaps
    last_stage = dict(zip(at_last["project_id"], at_last["stage"]))
    file_type = dict(zip(projects["project_id"], projects["project_type"]))
    live_ids = {p["pid"] for p in base["projects"]}

    def dur(ptype, station, stage):
        return la.effective(ptype, station, stage, base["manual"], base["computed"])["days"]

    funnel: Counter = Counter()
    detail: dict[str, Counter] = {}
    for pid in active["project_id"]:
        if pid not in last_stage:
            funnel["not_in_last_report"] += 1
        elif lpl.excluded({"project_type": file_type.get(pid)}):
            funnel["out_of_load"] += 1
        elif ss.is_closed(last_stage[pid]):
            funnel["closed_stage"] += 1
        elif pid in live_ids:
            funnel["live"] += 1
        else:
            funnel["unexplained"] += 1          # must stay 0 — the engine's own filter
    # the projects in the last report that are NOT active (they enter the actual months)
    inactive_in_report = int((~at_last["project_id"].isin(active["project_id"])).sum()) if len(at_last) else 0

    placed, unplaced, no_pre, assessed = 0, Counter(), Counter(), 0
    flags: Counter = Counter()
    integrity = Counter()
    for p in base["projects"]:
        pl = le.place(p, as_of, dur, le.DEFAULT_METHOD)
        if pl["reason"]:
            unplaced[pl["reason"]] += 1
            detail.setdefault(pl["reason"], Counter()).update(["+".join(_all_reasons(p, dur)) or "—"])
            continue
        placed += 1
        flags.update(pl["flags"])
        if pl.get("anchor") == "dev":
            integrity["dev_anchor"] += 1
        if ff.assess_one(p, as_of, ff._Dur(base["manual"], base["computed"])) is None:
            no_pre[p["stage"] or "—"] += 1
        else:
            assessed += 1
        # T1: the current stage already ran past its assumed length
        d0 = dur(p["ptype"], p.get("station") or la.ALL, p["stage"])
        if d0 is not None and (p.get("elapsed") or 0) > d0:
            integrity["overrun_current_stage"] += 1
            if pl.get("compressed"):
                integrity["overrun_and_compressed"] += 1
        # T2/T3: energization placed after the target it was compressed to
        target = p.get("fc") or p.get("dev")
        ends = [b for s, _, b in pl["windows"] if s == le.ENERGIZE_STAGE or le.COVERS.get(s) == le.ENERGIZE_STAGE]
        if pl.get("compressed") and ends and target and ends[-1] > target:
            integrity["compressed_energize_after_target"] += 1
        if pl.get("compressed") and any(x["days"] == 1 for x in pl["compressed"]["stages"]):
            integrity["compressed_one_day_stage"] += 1
        # T8: a window that covers no 15th is counted in no month
        for s, a, b in pl["windows"]:
            mids = [date(m.year, m.month, le.MID) for m in le.months_between(a, b)]
            if not any(a <= m < b for m in mids):
                integrity["window_counted_in_no_month"] += 1
                integrity[f"uncounted_stage|{s}"] += 1

    run = le.run(base)
    months = base["months"]
    rm = date(as_of.year, as_of.month, 1)
    i = months.index(rm) if rm in months else 0
    sector = {k: v[i:i + HORIZON + 1] for k, v in run["series"]["sector"].items()}
    actual_rm = len(base["actual"].get(rm, []))
    return {
        "as_of": as_of.isoformat(),
        "active_in_projects_table": int(len(active)),
        "funnel": dict(funnel),
        "inactive_rows_in_last_report": inactive_in_report,
        "live": len(base["projects"]), "placed": placed,
        "unplaced_first_reason": dict(unplaced),
        "unplaced_all_reasons": {k: dict(v) for k, v in detail.items()},
        "placed_not_assessed_by_stage": dict(no_pre), "assessed": assessed,
        "flags": dict(flags), "integrity": dict(integrity),
        "report_month_actual_rows": actual_rm,
        "report_month_rows_not_placed": actual_rm - placed,
        "sector_from_report_month": {"months": [m.isoformat()[:7] for m in months[i:i + HORIZON + 1]],
                                     "series": sector},
    }


async def snapshot(session, log: bool = True) -> dict[str, Any]:
    """Compute now; never raises."""
    try:
        base = await le.snapshot(session)
        if base["as_of"] is None:
            return {"ok": False}
        result = compute(await ps.load_frames(session), base)
    except Exception as e:  # noqa: BLE001 — a diagnostic never stops the app
        print(f"Warning: load population failed: {e}", flush=True)
        return {"ok": False}
    if log:
        print(LOG_PREFIX + json.dumps(ps._plain(result), ensure_ascii=False, separators=(",", ":"), default=str),
              flush=True)
    return {"ok": True, **result}



# ---------------------------------------------------------------- P0 shadow comparison

COMPARE_PREFIX = "LOAD_P0_COMPARE "
RUNS = (("none", frozenset()), ("T1", frozenset({"T1"})), ("T2", frozenset({"T2"})),
        ("T6", frozenset({"T6"})), ("T8", frozenset({"T8"})), ("all", le.P0_ALL))


def _one(base: dict[str, Any], rel: dict, rows: list, tri: dict) -> dict[str, Any]:
    from app.services import load_scenarios as lsc
    run = le.run(base)
    months, as_of = base["months"], base["as_of"]
    rm = date(as_of.year, as_of.month, 1)
    i = months.index(rm) if rm in months else 0
    cut = slice(i, i + HORIZON + 1)
    def dur(t, st, s):
        return la.effective(t, st, s, base["manual"], base["computed"])["days"]

    integrity: Counter = Counter()
    for x in base["projects"]:
        pl = le.place(x, as_of, dur, le.DEFAULT_METHOD)
        if pl["reason"]:
            continue
        integrity.update(pl["flags"])
        if pl.get("compressed") and any(c["days"] == 1 for c in pl["compressed"]["stages"]):
            integrity["compressed_one_day_stage"] += 1
        integrity["window_covers_no_15th"] += sum(1 for _, a, b in pl["windows"] if not le._covers_a_mid(a, b))
    ffr = ff.assess(base)["portfolio"]
    real = next(s for s in lsc.build(base, rel, rows, tri) if s["key"] == "realistic")
    rrun = le.run(base, real["changes"])
    return {"placed": run["placed"], "flags_and_integrity": dict(integrity),
            "sector": {k: v[cut] for k, v in run["series"]["sector"].items()},
            "unplaced_first_model_month": {k: v[i + 1] for k, v in run["series"].get("unplaced", {}).items()},
            "unstaged_first_model_month": {k: v[i + 1] for k, v in run["series"].get("unstaged", {}).items()},
            "feasibility": {k: ffr[k] for k in ("n", "expected", "share", "p10", "p90", "by_level")},
            "realistic": {"affected": len(real["changes"]),
                          "sector": {k: v[cut] for k, v in rrun["series"]["sector"].items()}}}


def compare(base: dict[str, Any], rel: dict, rows: list, tri: dict) -> dict[str, Any]:
    """Every P0 fix alone and all together, on the same inputs. Synchronous on
    purpose: the switch is restored before any other request can run. Pure
    apart from the switch it restores."""
    saved = le.P0_FIXES
    out: dict[str, Any] = {"as_of": base["as_of"].isoformat(), "runs": {}}
    try:
        for name, fixes in RUNS:
            le.P0_FIXES = fixes
            out["runs"][name] = _one(base, rel, rows, tri)
    finally:
        le.P0_FIXES = saved
    m0 = base["months"]
    rm = date(base["as_of"].year, base["as_of"].month, 1)
    i = m0.index(rm) if rm in m0 else 0
    out["months"] = [m.isoformat()[:7] for m in m0[i:i + HORIZON + 1]]
    return out


async def compare_snapshot(session) -> dict[str, Any]:
    """Reads the inputs (awaits), then compares with no await in between. Never raises."""
    try:
        from app.services import forecast_reliability as fr
        from app.services import insight_triage as it
        base = await le.snapshot(session)
        if base["as_of"] is None:
            return {"ok": False}
        frames, p = await ps.frames_and_patterns(session)
        result = compare(base, fr.analyse(frames), p.get("projects", []), it.triage_all(p))
    except Exception as e:  # noqa: BLE001 — a diagnostic never stops the app
        print(f"Warning: load P0 compare failed: {e}", flush=True)
        return {"ok": False}
    print(COMPARE_PREFIX + json.dumps(ps._plain(result), ensure_ascii=False, separators=(",", ":"), default=str),
          flush=True)
    return {"ok": True, **result}
