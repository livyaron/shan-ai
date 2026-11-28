"""Load alternatives — the same load under every energization anchor × stage
placement, measured side by side (counts only, never names).

Anchors: dev (the development plan's finish date), fc (the forecast — today's
default), fc_adj (the forecast moved by the stage's historical slip rate, as the
"realistic" automatic scenario does), and assumptions (no anchor: forward from
today on the standard durations). Methods: standard (durations back from the
anchor), scaled (the stages left stretched / compressed to fit today → anchor).
Pure, except `compute`.
"""
from __future__ import annotations

import copy
from datetime import date, timedelta
from statistics import median
from typing import Any

from app.services import forecast_reliability as fr
from app.services import load_engine as le
from app.services import load_scenarios as lsc
from app.services import pattern_service as ps

ANCHORS = ("dev", "fc", "fc_adj")
RATIO_BUCKETS = ((0.5, "lt_0.5"), (0.8, "0.5-0.8"), (1.2, "0.8-1.2"), (float("inf"), "gt_1.2"))


def anchored(projects: list[dict[str, Any]], anchor: str, rel: dict[str, Any], as_of: date) -> list[dict[str, Any]]:
    """A copy whose `fc` is the anchor's date. Pure."""
    out = copy.deepcopy(projects)
    for p in out:
        if anchor == "dev":
            p["fc"] = p.get("dev")
        elif anchor == "fc_adj" and p.get("fc") and p["fc"] > as_of:
            per_year = lsc._rate(rel, p.get("stage") or "").get("slip_months_per_year")
            if per_year and per_year > 0:
                p["fc"] = p["fc"] + timedelta(days=round(per_year * (p["fc"] - as_of).days / lsc.YEAR_DAYS * le.la.MONTH_DAYS))
    return out


def _bucket(r: float) -> str:
    return next(k for lim, k in RATIO_BUCKETS if r < lim)


def metrics(base: dict[str, Any], run: dict[str, Any], placed_ratios: list[float]) -> dict[str, Any]:
    """What one alternative draws, in numbers. Pure."""
    months, as_of = base["months"], base["as_of"]
    rm = date(as_of.year, as_of.month, 1)
    i = months.index(rm) if rm in months else 0
    sec = run["series"]["sector"]
    out = {"placed": run["placed"], "no_anchor": sum(1 for u in run["unplaced"] if u["reason"] == "no_target"),
           "late": len(run["late"]), "past_due": run["past_due_n"],
           "energize_12m": sum((x or 0) for x in (run["targets"].get("counts") or [])[:12])}
    out["sector"] = {k: {"now": v[i], "next": v[i + 1] if i + 1 < len(v) else None,
                         "peak24": max((x or 0) for x in v[i + 1:i + 25]) if i + 1 < len(v) else None}
                     for k, v in sec.items()}
    if placed_ratios:
        b: dict[str, int] = {}
        for r in placed_ratios:
            b[_bucket(r)] = b.get(_bucket(r), 0) + 1
        out["ratio"] = {"median": round(median(placed_ratios), 2), "buckets": b}
    return out


def measure(base: dict[str, Any], rel: dict[str, Any]) -> dict[str, Any]:
    """Every alternative + how the two dates compare. Pure."""
    as_of, projects = base["as_of"], base["projects"]
    gaps = [round((p["fc"] - p["dev"]).days / le.la.MONTH_DAYS, 1) for p in projects if p.get("fc") and p.get("dev")]
    dates = {"live": len(projects), "fc": sum(1 for p in projects if p.get("fc")),
             "dev": sum(1 for p in projects if p.get("dev")), "both": len(gaps),
             "fc_after_dev": sum(1 for g in gaps if g > 1), "fc_before_dev": sum(1 for g in gaps if g < -1),
             "gap_median_m": median(gaps) if gaps else None,
             "dev_past": sum(1 for p in projects if p.get("dev") and p["dev"] < as_of),
             "fc_past": sum(1 for p in projects if p.get("fc") and p["fc"] < as_of)}
    out: dict[str, Any] = {"as_of": as_of.isoformat(), "dates": dates, "alts": {}}
    for anchor in ANCHORS:
        projs = anchored(projects, anchor, rel, as_of)
        for method in ("standard", "scaled"):
            b = {**base, "projects": projs, "method": method}
            run = le.run(b)
            ratios = []
            if method == "scaled":
                dur = lambda t, s, st: le.la.effective(t, s, st, base["manual"], base["computed"])["days"]  # noqa: E731
                ratios = [pl["ratio"] for p in projs if (pl := le.place(p, as_of, dur, "scaled")).get("ratio") is not None]
            out["alts"][f"{anchor}|{method}"] = metrics(b, run, ratios)
    run = le.run({**base, "method": "forward"})
    out["alts"]["assumptions|forward"] = metrics(base, run, [])
    return out


async def compute(session) -> dict[str, Any]:
    base = await le.snapshot(session)
    if base["as_of"] is None:
        return {"as_of": None}
    frames, _ = await ps.frames_and_patterns(session)
    return measure(base, fr.analyse(frames))
