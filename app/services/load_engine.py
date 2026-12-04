"""מנוע עומסים — each project's remaining stages on the calendar, month by month,
and the same with a what-if scenario on top.

Placement (user decision 2026-11-28, option ג):
    BACKWARD from the forecast energization date: the stages up to and including
    ENERGIZE_STAGE end on the target, laid out backward with the effective
    durations (load_assumptions.effective); stages after it (טופס 4) follow it.
    FORWARD check: today + what is left of the current stage + the following
    stages up to energization. Later than the target by more than
    TOLERANCE_DAYS → flag `late_vs_target` (the assumptions say the target cannot
    be met). A target already past → placed forward (flag `past_due`). A stage
    that would start before today is squeezed to start today (flag `squeezed`).
    No target / unknown stage / a stage with no duration → not placed, with the
    reason — never a guess.

Months before the report month are ACTUAL (the last report of each month, from
the engine's canonical snapshots); the report month onward is the MODEL.
A project counts in a month when its window covers the 15th. Sector series
come from stage_sectors and are never summed (עבודה אזרחית והרכבות is in two).

What-if changes (`apply_changes`, pure, on a copy): delay (target + N months),
freeze (no load from month F for N months, everything after moves N months),
cancel (out of the load). The live data is never touched.
`snapshot` builds the inputs (one DB read through load_assumptions.load);
everything else is pure.
"""
from __future__ import annotations

import copy
from collections import defaultdict
from datetime import date, timedelta
from typing import Any

import pandas as pd

from app.services import lessons_project_link as lpl
from app.services import load_assumptions as la
from app.services import pattern_service as ps
from app.services import stage_sectors as ss

ENERGIZE_STAGE = "בדיקות"
# The road a project travels (user order 2026-10-24). A combined stage stands
# for the steps it covers: after it the road resumes past the last one.
PATH: tuple[str, ...] = ("הקפאת תכולה", "הקפאת תצורה", "תכנון", "קבלת היתר", "בחירת קבלן", "לקראת ביצוע",
                         "עבודה אזרחית", "הרכבה חשמלית", "בדיקות", "טופס 4")
COVERS = {"עבודה אזרחית והרכבות": "הרכבה חשמלית", "הרכבה חשמלית ובדיקות": "בדיקות",
          ss.ENERGY_STORAGE: "בדיקות"}      # a storage agreement runs to energization


def remaining(stage: str) -> list[str] | None:
    """The stages still ahead, the current one first. None for a stage off the road. Pure."""
    if stage in PATH:
        return list(PATH[PATH.index(stage):])
    if stage in COVERS:
        return [stage, *PATH[PATH.index(COVERS[stage]) + 1:]]
    return None


def _energizes(stage: str) -> bool:
    return stage == ENERGIZE_STAGE or COVERS.get(stage) == ENERGIZE_STAGE
TOLERANCE_DAYS = 30
# Shadow switch for the P0 audit fixes (user 2026-12-04): production runs with
# none until the before/after comparison is approved; LOAD_P0_COMPARE turns
# them on one by one inside a single synchronous call and restores them.
P0_FIXES: frozenset[str] = frozenset()
P0_ALL = frozenset({"T1", "T2", "T5", "T6", "T8"})
OVERRUN_FLOOR_DAYS = 30   # T1: what an overrun current stage keeps — one report month, not a forecast
HORIZON_MONTHS = 36
FIRST_MONTH = date(2026, 1, 1)
MID = 15
KINDS = ("delay", "freeze", "cancel")
UNSTAGED = "ללא שלב"
REASONS = {"no_type": "אין סוג פרויקט", "no_target": "אין יעד חשמול בתאריך", "stage_unknown": "שלב לא מוכר / ריק",
           "missing_duration": "חסר משך בהנחות היסוד"}


def _month_start(d: date) -> date:
    return date(d.year, d.month, 1)


def add_months(d: date, n: int) -> date:
    y, m = divmod(d.month - 1 + n, 12)
    return date(d.year + y, m + 1, 1)


def months_between(first: date, last: date) -> list[date]:
    out, m = [], _month_start(first)
    while m <= last:
        out.append(m)
        m = add_months(m, 1)
    return out


def _days(months: float) -> int:
    return round(months * la.MONTH_DAYS)


# ---------------------------------------------------------------- inputs

def out_of_load(frames: ps.Frames) -> set:
    """Project ids that are not part of the load at all: קדם ניידות (user
    2026-11-28) — the same file types the lessons module keeps out. Pure."""
    return {r["project_id"] for r in frames.projects.to_dict("records")
            if lpl.excluded({"project_type": r.get("project_type")})}


def current_projects(frames: ps.Frames, classes: dict) -> tuple[list[dict[str, Any]], date | None, pd.DataFrame]:
    """The live projects at the last report (active, not finished, not
    `out_of_load`), with type, station, stage, forecast and days already spent
    in the stage. The snapshots returned are without the out-of-load projects. Pure."""
    snaps = ps.canonical_snaps(frames.snaps) if not frames.snaps.empty else pd.DataFrame()
    if snaps.empty:
        return [], None, snaps
    snaps = snaps[~snaps["project_id"].isin(out_of_load(frames))]
    if snaps.empty:
        return [], None, snaps
    as_of = max(snaps["report_date"])
    last = snaps[snaps["report_date"] == as_of].merge(frames.projects, on="project_id")
    last = last[last["is_active"].astype(bool) & ~last["stage"].map(ss.is_closed)]
    entered: dict[Any, date] = {}
    for pid, g in snaps.sort_values("report_date").groupby("project_id"):
        stages, dates = list(g["stage"]), list(g["report_date"])
        i = len(stages) - 1
        while i > 0 and stages[i - 1] == stages[-1]:
            i -= 1
        entered[pid] = dates[i]
    out = []
    for r in last.to_dict("records"):
        ptype, station = classes.get(r["project_id"], (None, la.ALL))
        fc, dev = r.get("fc"), r.get("dev")
        out.append({
            "pid": r["project_id"], "identifier": r["identifier"], "name": r.get("name") or r["identifier"],
            "manager": r.get("manager"), "ptype": ptype, "station": station, "stage": ss.normalize_stage(r["stage"]),
            "fc": None if fc is None or pd.isna(fc) else pd.Timestamp(fc).date(),
            "dev": None if dev is None or pd.isna(dev) else pd.Timestamp(dev).date(),
            "elapsed": max(0, (as_of - entered.get(r["project_id"], as_of)).days),
        })
    return out, as_of, snaps


# ---------------------------------------------------------------- placement

METHODS = ("standard", "scaled", "forward")
# user decision 2026-11-28 (audit, alternative B): FC is the anchor and every
# stage left is walked — stretched or compressed by one ratio to fit today → FC
DEFAULT_METHOD = "scaled"


def place(p: dict[str, Any], as_of: date, dur, method: str = "standard") -> dict[str, Any]:
    """dur(ptype, station, stage) → days | None. Returns {windows, flags, reason, forward}.
    method: "standard" — standard durations back from the target; "scaled" — the
    stages left are stretched / compressed by one ratio to fit today → target
    (`ratio` = available / needed); "forward" — standard durations from today. Pure."""
    ptype, stage = p.get("ptype"), p.get("stage")
    if not ptype:
        return {"windows": [], "flags": [], "reason": "no_type"}
    rem = remaining(stage)
    if not rem:
        return {"windows": [], "flags": [], "reason": "stage_unknown"}
    d = {s: dur(ptype, p.get("station") or la.ALL, s) for s in rem}
    missing = [s for s in rem if d[s] is None]
    if missing:
        return {"windows": [], "flags": [], "reason": "missing_duration", "missing": missing}
    cut = next((i for i, s in enumerate(rem) if _energizes(s)), None)
    pre = rem[:cut + 1] if cut is not None else []
    post = rem[len(pre):]
    left_now = max(d[stage] - int(p.get("elapsed") or 0), 0)
    # T1 (audit 2026-12-04): a stage already longer than its assumed length is
    # still the stage the report shows — it keeps OVERRUN_FLOOR_DAYS, never a day
    overrun = "T1" in P0_FIXES and int(p.get("elapsed") or 0) >= d[stage] > 0
    if overrun:
        left_now = OVERRUN_FLOOR_DAYS
    forward = as_of + timedelta(days=left_now + sum(d[s] for s in pre[1:])) if pre else None
    fc, flags, anchor = p.get("fc"), (["overrun"] if overrun else []), "fc"
    if fc is None and p.get("dev"):
        # no FC: the development plan's date is the anchor (user decision 2026-11-28)
        fc, anchor = p["dev"], "dev"
        flags.append("dev_anchor")
    if fc is None and pre:
        return {"windows": [], "flags": [], "reason": "no_target"}
    target = fc
    if pre and method == "forward":
        target = forward
    elif pre and fc < as_of:
        flags.append("past_due")
        target = forward
    elif pre and forward > fc + timedelta(days=TOLERANCE_DAYS):
        flags.append("late_vs_target")
    if pre and method == "scaled" and "past_due" not in flags and forward > target:
        # compress only what does not fit; a project that fits keeps the standard placement
        scaled = _scaled if P0_FIXES & {"T1", "T2"} else _scaled_v0
        out = scaled(p, as_of, d, pre, post, left_now, target, forward, flags, fc)
        out["anchor"] = anchor
        return out
    windows: list[tuple[str, date, date]] = []
    end = target
    for s in reversed(pre):
        start = end - timedelta(days=d[s])
        windows.insert(0, (s, start, end))
        end = start
    if windows and windows[0][1] < as_of and "past_due" not in flags:
        squeezed = []
        for s, a, b in windows:
            squeezed.append((s, max(a, as_of), max(b, as_of + timedelta(days=1))))
        if any(a < as_of for _, a, _ in windows[1:]):
            flags.append("squeezed")
        windows = squeezed
    # the project is in its current stage TODAY: when the chain back from a far
    # target would start later, the current stage absorbs the slack — it never
    # drops out of the load between today and the chain's start
    if windows and windows[0][0] == stage and windows[0][1] > as_of:
        windows[0] = (stage, as_of, windows[0][2])
    start = target if pre else as_of
    for i, s in enumerate(post):
        length = left_now if (not pre and i == 0) else d[s]
        windows.append((s, start, start + timedelta(days=max(length, 1))))
        start = start + timedelta(days=max(length, 1))
    return {"windows": windows, "flags": flags, "reason": None, "forward": forward, "anchor": anchor,
            "late_days": (forward - fc).days if forward and fc and "late_vs_target" in flags else None}


def _scaled_v0(p, as_of, d, pre, post, left_now, target, forward, flags, fc) -> dict[str, Any]:
    """FC-constrained: the stages left, in order, from today, each × one ratio
    (= days to the target / days they need), the last one ending on the target.
    Every stage keeps ≥ 1 day; nothing starts before today. The original and
    compressed length of each stage is kept for display. Pure."""
    orig = [(s, left_now if i == 0 else d[s]) for i, s in enumerate(pre)]
    needed = max(sum(x for _, x in orig), 1)
    available = max((target - as_of).days, len(pre))
    ratio = available / needed
    windows, stages, start = [], [], as_of
    for i, (s, o) in enumerate(orig):
        end = target if i == len(orig) - 1 else start + timedelta(days=max(round(o * ratio), 1))
        end = max(end, start + timedelta(days=1))
        windows.append((s, start, end))
        stages.append({"stage": s, "orig_days": o, "days": (end - start).days,
                       "start": start.isoformat(), "end": end.isoformat()})
        start = end
    for s in post:
        windows.append((s, start, start + timedelta(days=max(d[s], 1))))
        start += timedelta(days=max(d[s], 1))
    flags = flags + ["fc_constrained"]
    return {"windows": windows, "flags": flags, "reason": None, "forward": forward, "ratio": round(ratio, 2),
            "compressed": {"ratio": round(ratio, 2), "needed_days": needed, "available_days": available,
                           "stages": stages},
            "late_days": (forward - fc).days if "late_vs_target" in flags else None}


def _allocate(lengths: list[int], total: int) -> list[int]:
    """Split `total` days over the stages in proportion to their lengths, each
    ≥ 1, summing EXACTLY to `total` (largest remainder). Needs total ≥ len. Pure."""
    n, need = len(lengths), max(sum(lengths), 1)
    share = [x * total / need for x in lengths]
    out = [max(int(v), 1) for v in share]
    order = sorted(range(n), key=lambda i: share[i] - int(share[i]), reverse=True)
    k = 0
    while sum(out) < total:
        out[order[k % n]] += 1
        k += 1
    while sum(out) > total:                     # the ≥ 1 floors overshot: take from the longest
        i = max((j for j in range(n) if out[j] > 1), key=lambda j: out[j])
        out[i] -= 1
    return out


def _scaled(p, as_of, d, pre, post, left_now, target, forward, flags, fc) -> dict[str, Any]:
    """FC-constrained: the stages left, in order, from today, each × one ratio
    (= days to the target / days they need), the last one ending on the target.
    Every stage keeps ≥ 1 day; nothing starts before today; the days add up
    exactly to the target (T3). An overrun current stage keeps its floor and the
    rest share what is left (T1). Fewer days than stages = `infeasible_schedule`:
    one day each, energization after the target by `overflow_days` — shown,
    never hidden (T2). The original and compressed length of each stage is kept
    for display. Pure."""
    orig = [(s, left_now if i == 0 else d[s]) for i, s in enumerate(pre)]
    needed = max(sum(x for _, x in orig), 1)
    days_left = max((target - as_of).days, 0)
    flags = flags + ["fc_constrained"]
    overflow = 0
    if days_left < len(pre):
        flags.append("infeasible_schedule")
        lengths = [1] * len(pre)
        overflow = len(pre) - days_left
    elif "overrun" in flags and len(pre) > 1:
        first = min(left_now, days_left - (len(pre) - 1))
        lengths = [first] + _allocate([o for _, o in orig[1:]], days_left - first)
    else:
        lengths = _allocate([o for _, o in orig], days_left)
    ratio = days_left / needed
    windows, stages, start = [], [], as_of
    for (s, o), n in zip(orig, lengths):
        end = start + timedelta(days=n)
        windows.append((s, start, end))
        stages.append({"stage": s, "orig_days": o, "days": n, "start": start.isoformat(), "end": end.isoformat()})
        start = end
    for s in post:
        windows.append((s, start, start + timedelta(days=max(d[s], 1))))
        start += timedelta(days=max(d[s], 1))
    return {"windows": windows, "flags": flags, "reason": None, "forward": forward, "ratio": round(ratio, 2),
            "compressed": {"ratio": round(ratio, 2), "needed_days": needed, "available_days": days_left,
                           "overflow_days": overflow, "stages": stages},
            "late_days": (forward - fc).days if "late_vs_target" in flags else None}


def apply_changes(projects: list[dict[str, Any]], changes: list[dict[str, Any]], as_of: date
                  ) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    """A copy of the projects with the scenario's target changes, + the freezes
    to cut out of their windows after placement. Pure."""
    out = copy.deepcopy(projects)
    by_id = {p["identifier"]: p for p in out}
    freezes: dict[str, dict[str, Any]] = {}
    cancelled = set()
    for c in changes:
        p = by_id.get(str(c.get("identifier")))
        kind = c.get("kind")
        if p is None or kind not in KINDS:
            continue
        n = int(c.get("months") or 0)
        if kind == "cancel":
            cancelled.add(p["identifier"])
        elif kind == "delay" and p.get("fc"):
            p["fc"] = p["fc"] + timedelta(days=_days(n))
        elif kind == "delay" and p.get("dev") and "T5" in P0_FIXES:
            # T5: a project anchored on its development-plan date moves with it
            p["dev"] = p["dev"] + timedelta(days=_days(n))
        elif kind == "freeze" and n > 0:
            frm = c.get("from")
            start = max(date.fromisoformat(frm) if frm else as_of, as_of)
            freezes[p["identifier"]] = {"from": start, "days": _days(n)}
    return [p for p in out if p["identifier"] not in cancelled], freezes


def freeze_windows(windows: list[tuple[str, date, date]], frm: date, days: int) -> list[tuple[str, date, date]]:
    """No load from `frm` for `days`; everything after moves by `days`. Pure."""
    shift = timedelta(days=days)
    out = []
    for s, a, b in windows:
        if b <= frm:
            out.append((s, a, b))
        elif a >= frm:
            out.append((s, a + shift, b + shift))
        else:
            out.append((s, a, frm))
            out.append((s, frm + shift, b + shift))
    return out


# ---------------------------------------------------------------- monthly series

def _req_lookup(reqs: list[Any], units: dict[int, str] | None = None) -> dict[tuple[str, str, str], dict[int, float]]:
    """Requirements in the load's unit — a percent of a position becomes people."""
    out: dict[tuple[str, str, str], dict[int, float]] = defaultdict(dict)
    for q in reqs:
        out[(q.project_type, q.station_type or la.ALL, q.stage)][q.resource_id] = la.people(
            q.quantity, (units or {}).get(q.resource_id))
    return out


def _need(req: dict, ptype: str | None, station: str, stage: str) -> dict[int, float]:
    return req.get((ptype or "", station, stage)) or req.get((ptype or "", la.ALL, stage)) or {}


def series(projects: list[dict[str, Any]], placed: dict[str, dict], months: list[date], as_of: date,
           actual: dict[date, list[tuple[str | None, str, str]]], req: dict) -> dict[str, Any]:
    """Monthly counts by stage / sector and demand by resource. Pure.
    Up to and including the report month: ACTUAL (`actual[month]` = [(ptype,
    station, stage)]); a month with no report before it is None — never 0.
    After the report month: the MODEL."""
    by = {"stage": defaultdict(lambda: [0] * len(months)), "sector": defaultdict(lambda: [0] * len(months)),
          "resource": defaultdict(lambda: [0.0] * len(months)), "unstaged": defaultdict(lambda: [0] * len(months)),
          # the same demand with FC-constrained intensity: a stage compressed to a
          # share of its length needs the same work in less time → × orig / compressed
          "resource_fc": defaultdict(lambda: [0.0] * len(months)),
          # T6: live projects the model could not place, in the model months —
          # by stage when the stage is known, so the report-month step is visible
          "unplaced": defaultdict(lambda: [0] * len(months))}

    def add(i: int, ptype: str | None, station: str, stage: str, factor: float = 1.0) -> None:
        # an empty / unseen stage is a data-quality item: counted apart, never drawn as a sector's load
        if ss.sectors_for(stage) == (ss.UNKNOWN,):
            by["unstaged"][UNSTAGED][i] += 1
            return
        by["stage"][stage][i] += 1
        for sec in ss.sectors_for(stage):
            by["sector"][ss.SECTORS[sec]][i] += 1
        for rid, q in _need(req, ptype, station, stage).items():
            by["resource"][str(rid)][i] = round(by["resource"][str(rid)][i] + q, 2)
            by["resource_fc"][str(rid)][i] = round(by["resource_fc"][str(rid)][i] + q * factor, 2)

    report_month = _month_start(as_of)
    by_ident = {p["identifier"]: p for p in projects}
    missing: list[int] = []
    for i, m in enumerate(months):
        if m <= report_month:
            if m not in actual:
                missing.append(i)
            for ptype, station, stage in actual.get(m, []):
                add(i, ptype, station, stage)
            continue
        mid = date(m.year, m.month, MID)
        for ident, pl in placed.items():
            p = by_ident[ident]
            for s, a, b in pl["windows"]:
                if a <= mid < b:
                    add(i, p.get("ptype"), p.get("station") or la.ALL, s, intensity(pl, s))
                    break
            # T8 (user 2026-12-04): a stage that covers no 15th is counted in the
            # month that holds its midpoint — as a stage, and in a sector the
            # project is not already counted in that month. Resources stay on the
            # 15th rule (a share-of-month demand is P1.2).
            if "T8" not in P0_FIXES:
                continue
            counted = {s for s, a, b in pl["windows"] if a <= mid < b}
            secs = {sec for s in counted for sec in ss.sectors_for(s)}
            for s, a, b in pl["windows"]:
                if s in counted or _covers_a_mid(a, b) or _month_start(a + (b - a) / 2) != m:
                    continue
                by["stage"][s][i] += 1
                counted.add(s)
                for sec in ss.sectors_for(s):
                    if sec not in secs:
                        by["sector"][ss.SECTORS[sec]][i] += 1
                        secs.add(sec)
        for p in projects if "T6" in P0_FIXES else ():
            if p["identifier"] not in placed:
                stage = p.get("stage") or ""
                if ss.sectors_for(stage) == (ss.UNKNOWN,):
                    by["unstaged"][UNSTAGED][i] += 1
                else:
                    by["unplaced"][stage][i] += 1
    out = {k: {kk: list(vv) for kk, vv in v.items()} for k, v in by.items()}
    for view in out.values():
        for vals in view.values():
            for i in missing:
                vals[i] = None
    return out


def _covers_a_mid(a: date, b: date) -> bool:
    """Does the window [a, b) hold the MID-th of some month? Pure."""
    m = _month_start(a)
    while m < b:
        if a <= date(m.year, m.month, MID) < b:
            return True
        m = add_months(m, 1)
    return False


MAX_INTENSITY = 2.0   # user decision 2026-11-28: a compressed stage needs at most ×2 resources


def intensity(pl: dict[str, Any], stage: str) -> float:
    """× on a stage's resources when FC compressed it: original / compressed
    length, capped at MAX_INTENSITY. Pure."""
    for x in (pl.get("compressed") or {}).get("stages", []):
        if x["stage"] == stage and x["days"] > 0:
            return round(min(max(x["orig_days"], 1) / x["days"], MAX_INTENSITY), 2)
    return 1.0


def actual_by_month(snaps: pd.DataFrame, classes: dict, months: list[date], as_of: date
                    ) -> dict[date, list[tuple[str | None, str, str]]]:
    """Each month up to the report month: who was in which stage, by the last
    report on or before the month's end — a month with no report of its own
    carries the previous one (the weekly file is the only source); a month
    before the first report is absent. Pure."""
    if snaps.empty:
        return {}
    report_month = _month_start(as_of)
    out = {}
    dates = sorted(snaps["report_date"].unique())
    for m in months:
        if m > report_month:
            break
        end = add_months(m, 1) - timedelta(days=1)
        before = [d for d in dates if d <= end]
        if not before:
            continue
        rows = snaps[snaps["report_date"] == before[-1]]
        out[m] = [(*classes.get(pid, (None, la.ALL)), ss.normalize_stage(st))
                  for pid, st in zip(rows["project_id"], rows["stage"]) if not ss.is_closed(st)]
    return out


def run(base: dict[str, Any], changes: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """The whole picture for the baseline, or a scenario on top of it. Pure."""
    as_of = base["as_of"]
    projects, freezes = apply_changes(base["projects"], changes or [], as_of) if changes else (base["projects"], {})

    def dur(ptype, station, stage):
        return la.effective(ptype, station, stage, base["manual"], base["computed"])["days"]

    placed, unplaced, flagged = {}, [], []
    for p in projects:
        pl = place(p, as_of, dur, base.get("method", DEFAULT_METHOD))
        if pl["reason"]:
            unplaced.append({"identifier": p["identifier"], "name": p["name"], "stage": p["stage"],
                             "reason": pl["reason"], "missing": pl.get("missing", [])})
            continue
        if p["identifier"] in freezes:
            f = freezes[p["identifier"]]
            pl["windows"] = freeze_windows(pl["windows"], f["from"], f["days"])
        placed[p["identifier"]] = pl
        if pl["flags"]:
            flagged.append({"identifier": p["identifier"], "name": p["name"], "stage": p["stage"],
                            "flags": pl["flags"], "late_days": pl.get("late_days"),
                            "fc": p["fc"].isoformat() if p.get("fc") else None,
                            "forward": pl["forward"].isoformat() if pl.get("forward") else None})
    s = series(projects, placed, base["months"], as_of, base["actual"], base["req"])
    defaulted = sum(1 for p in projects if p["identifier"] in placed and any(
        la.effective(p.get("ptype"), p.get("station") or la.ALL, st, base["manual"], base["computed"])["source"] == "default"
        for st, _, _ in placed[p["identifier"]]["windows"]))
    late = sorted((f for f in flagged if "late_vs_target" in f["flags"]), key=lambda f: -(f["late_days"] or 0))
    by_id = {p["identifier"]: p for p in projects}
    compressed = sorted(({"identifier": k, "name": by_id[k]["name"], "stage": by_id[k]["stage"],
                          "target": next((w[2] for w in v["windows"] if _energizes(w[0])), None),
                          "anchor": v.get("anchor", "fc"), **v["compressed"]}
                         for k, v in placed.items() if v.get("compressed")), key=lambda c: c["ratio"])
    for c in compressed:
        c["target"] = c["target"].isoformat() if c["target"] else None
    names = {p["identifier"]: p["name"] for p in projects}
    return {"series": s, "placed": len(placed), "unplaced": unplaced, "flagged": flagged, "late": late,
            "past_due_n": sum(1 for f in flagged if "past_due" in f["flags"]),
            "compressed": compressed, "dev_anchor": sum(1 for v in placed.values() if v.get("anchor") == "dev"),
            "targets": energizations(placed, base["months"], as_of, names), "defaulted": defaulted,
            "windows": {k: [(st, a.isoformat(), b.isoformat()) for st, a, b in v["windows"]] for k, v in placed.items()}}


FC_MONTHS = 36


def fc_by_month(projects: list[dict[str, Any]], as_of: date, n: int = FC_MONTHS) -> dict[str, Any]:
    """Every live project's forecast date (FC) by month, from the report month
    for `n` months, by project type — the file's own dates, no model. An FC
    already past is counted apart, a project with none too. Pure."""
    start = _month_start(as_of)
    months = [add_months(start, i) for i in range(n)]
    index = {m: i for i, m in enumerate(months)}
    by_type: dict[str, list[int]] = defaultdict(lambda: [0] * n)
    names: dict[str, list[str]] = defaultdict(list)
    past, past_names, beyond, none = 0, [], 0, 0
    for p in projects:
        fc = p.get("fc")
        if fc is None:
            none += 1
            continue
        if fc < as_of:
            past += 1
            past_names.append(p["name"])
            continue
        i = index.get(_month_start(fc))
        if i is None:
            beyond += 1
            continue
        by_type[p.get("ptype") or "none"][i] += 1
        names[str(i)].append(p["name"])
    return {"months": [m.isoformat() for m in months], "by_type": dict(by_type),
            "names": {k: sorted(v) for k, v in names.items()},
            "past": past, "past_names": sorted(past_names), "beyond": beyond, "none": none}


def energizations(placed: dict[str, dict], months: list[date], as_of: date,
                  names: dict[str, str]) -> dict[str, Any]:
    """Per month from the report month: how many projects reach energization —
    the end of the stage that energizes (the target, or the forward date when
    the target is past) — and which. Pure."""
    first = _month_start(as_of)
    index = {m: i for i, m in enumerate(months)}
    counts = [None if m < first else 0 for m in months]
    who: dict[int, list[str]] = defaultdict(list)
    for ident, pl in placed.items():
        ends = [b for s, _, b in pl["windows"] if _energizes(s)]
        if not ends:
            continue
        i = index.get(_month_start(ends[-1]))
        if i is not None and counts[i] is not None:
            counts[i] += 1
            who[i].append(names.get(ident, ident))
    return {"counts": counts, "names": {str(i): sorted(v) for i, v in who.items()}}


def diff(baseline: dict[str, Any], scenario: dict[str, Any]) -> dict[str, Any]:
    """Scenario − baseline per series, and which months moved. Pure."""
    out: dict[str, dict[str, list[float]]] = {}
    for view, groups in scenario["series"].items():
        out[view] = {}
        for key in set(groups) | set(baseline["series"][view]):
            a = baseline["series"][view].get(key)
            b = groups.get(key)
            n = len(a or b)
            a, b = a or [0] * n, b or [0] * n
            delta = [round((y or 0) - (x or 0), 2) for x, y in zip(a, b)]
            if any(delta):
                out[view][key] = delta
    return out


async def snapshot(session) -> dict[str, Any]:
    """The baseline inputs (one DB read). Everything after is pure."""
    data = await la.load(session)
    classes = la.project_class(data["frames"], data["links"])
    projects, as_of, snaps = current_projects(data["frames"], classes)
    if as_of is None:
        return {"as_of": None, "projects": [], "months": []}
    months = months_between(FIRST_MONTH, add_months(_month_start(as_of), HORIZON_MONTHS))
    return {"as_of": as_of, "projects": projects, "months": months, "manual": data["manual"],
            "computed": la.computed(data["frames"], classes),
            "req": _req_lookup(data["requirements"], {r.id: r.unit for r in data["resources"]}),
            "actual": actual_by_month(snaps, classes, months, as_of), "resources": data["resources"]}
