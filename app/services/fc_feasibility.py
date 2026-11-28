"""FC feasibility — can a project still meet its forecast date (FC)?

The one definition, used by the patterns page, the delays page and the project
page (user decision 2026-11-28, audit alternative B):

  ratio = time left until FC / time the stages left need by the assumptions
          (load_assumptions.effective — manual → computed → default)

and the chance to meet FC, treating the stages' real total as lognormal around
the assumptions (median = the assumptions, spread SIGMA):

  p = Φ(ln(ratio) / SIGMA)      ratio 1 → 50%, 0.5 → 8%, 0.8 → 33%, 1.5 → 79%

A project whose FC has already passed (not energized) is 0. Portfolio: the
expected number that meet FC (Σp) and a P10–P90 range from the exact
Poisson-binomial distribution. Code computes every number; nothing here is an
LLM's. Pure, except `compute`.
"""
from __future__ import annotations

from math import erf, log, sqrt
from typing import Any

from app.services import load_assumptions as la
from app.services import load_engine as le

SIGMA = 0.5            # spread of the real total around the assumptions (ln units) — to be calibrated
RED, YELLOW = 0.5, 0.8  # ratio below RED = red, below YELLOW = yellow (≈ TSPI bands)
LEVELS = {"red": "לא סביר", "yellow": "בסיכון", "green": "סביר", "past": "התאריך עבר"}


def chance(ratio: float) -> float:
    """P(the stages left finish by FC). Pure."""
    if ratio <= 0:
        return 0.0
    return round(0.5 * (1 + erf(log(ratio) / (SIGMA * sqrt(2)))), 3)


def level(ratio: float | None, past: bool) -> str:
    if past:
        return "past"
    if ratio is None or ratio >= YELLOW:
        return "green"
    return "red" if ratio < RED else "yellow"


def assess_one(p: dict[str, Any], as_of, dur) -> dict[str, Any] | None:
    """None when the project cannot be assessed (no FC, no type, unknown stage,
    or past energization). Pure."""
    target = p.get("fc") or p.get("dev")            # no FC → the development plan's date (load_engine)
    if not target or not p.get("ptype"):
        return None
    pl = le.place(p, as_of, dur, "scaled")
    if pl["reason"] or pl.get("forward") is None:
        return None
    needed = (pl["forward"] - as_of).days
    available = (target - as_of).days
    past = available < 0
    ratio = None if past else round(max(available, 1) / max(needed, 1), 2)
    defaulted = any(la.effective(p["ptype"], p.get("station") or la.ALL, s, *dur.args)["source"] == "default"
                    for s, _, _ in pl["windows"]) if hasattr(dur, "args") else None
    return {"identifier": p["identifier"], "name": p["name"], "stage": p["stage"], "ptype": p["ptype"],
            "fc": target.isoformat(), "anchor": pl.get("anchor", "fc"), "forward": pl["forward"].isoformat(),
            "compressed": pl.get("compressed"),
            "needed_months": round(needed / la.MONTH_DAYS, 1), "available_months": round(available / la.MONTH_DAYS, 1),
            "ratio": ratio, "p": 0.0 if past else chance(ratio), "level": level(ratio, past), "defaulted": defaulted,
            # how much later than the energization date the assumptions land (0 = fits)
            "future_delay_months": round(max((pl["forward"] - target).days, 0) / la.MONTH_DAYS, 1)}


def _poisson_binomial(ps: list[float]) -> list[float]:
    dist = [1.0]
    for q in ps:
        nxt = [0.0] * (len(dist) + 1)
        for k, v in enumerate(dist):
            nxt[k] += v * (1 - q)
            nxt[k + 1] += v * q
        dist = nxt
    return dist


def _quantile(dist: list[float], q: float) -> int:
    acc = 0.0
    for k, v in enumerate(dist):
        acc += v
        if acc >= q:
            return k
    return len(dist) - 1


DELAY_BUCKETS = (("בזמן", 0, 1), ("עד 3 חודשים", 1, 3), ("4–6 חודשים", 3, 6), ("7–12 חודשים", 6, 12),
                 ("שנה–שנתיים", 12, 24), ("מעל שנתיים", 24, 10 ** 6))


def future_delays(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Expected delay past the energization date, by size. Pure."""
    d = sorted(r["future_delay_months"] for r in rows)
    late = [x for x in d if x >= 1]
    return {"buckets": {k: sum(1 for x in d if lo <= x < hi) for k, lo, hi in DELAY_BUCKETS},
            "late": len(late), "median_late": late[len(late) // 2] if late else None,
            "total_months": round(sum(d))}


PAST_MOVED = 1.0      # moved later by ≥ 1 month since the first date given = "slipped before"
LOW_CHANCE = 0.33     # below = "unlikely ahead"
QUADRANTS = {"chronic": "נדחה בעבר · לא צפוי לעמוד", "hidden": "יציב עד היום · לא צפוי לעמוד",
             "recovering": "נדחה בעבר · צפוי לעמוד", "steady": "יציב · צפוי לעמוד"}


def link_history(rows: list[dict[str, Any]], history: list[dict[str, Any]]) -> dict[str, Any]:
    """Past (forecast_reliability per-project rows: months moved, postponements)
    × future (the chance here) — each row gets its past, and a quadrant. Pure."""
    past = {h["id"]: h for h in history or []}
    quads = {k: 0 for k in QUADRANTS}
    for r in rows:
        h = past.get(r["identifier"]) or {}
        r["past_moved_months"] = h.get("net_months")
        r["past_postponements"] = h.get("later")
        slipped = (h.get("net_months") or 0) >= PAST_MOVED
        low = r["p"] < LOW_CHANCE
        r["quadrant"] = ("chronic" if low else "recovering") if slipped else ("hidden" if low else "steady")
        quads[r["quadrant"]] += 1
    return {"quadrants": quads, "labels": QUADRANTS, "with_history": sum(1 for r in rows if r["identifier"] in past)}


def portfolio(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Expected number that meet FC, its P10–P90 range, and counts by level. Pure."""
    ps = [r["p"] for r in rows]
    dist = _poisson_binomial(ps)
    n = len(rows)
    by_level = {k: sum(1 for r in rows if r["level"] == k) for k in LEVELS}
    exp = round(sum(ps), 1)
    return {"n": n, "expected": exp, "share": round(100 * exp / n) if n else None,
            "p10": _quantile(dist, 0.1), "p90": _quantile(dist, 0.9), "by_level": by_level,
            "defaulted": sum(1 for r in rows if r.get("defaulted"))}


class _Dur:
    """dur(ptype, station, stage) with its manual/computed tables kept for `assess_one`."""

    def __init__(self, manual: dict, computed: dict):
        self.args = (manual, computed)

    def __call__(self, ptype, station, stage):
        return la.effective(ptype, station, stage, *self.args)["days"]


def assess(base: dict[str, Any], allowed: set | None = None) -> dict[str, Any]:
    """Every live project a viewer may see (`allowed` = project identifiers, None = all). Pure."""
    if base.get("as_of") is None:
        return {"as_of": None, "rows": [], "portfolio": portfolio([]), "by_type": {}, "future": future_delays([])}
    dur = _Dur(base["manual"], base["computed"])
    rows = [r for p in base["projects"] if (allowed is None or p["identifier"] in allowed)
            and (r := assess_one(p, base["as_of"], dur))]
    rows.sort(key=lambda r: (r["p"], r["ratio"] or 0))
    by_type: dict[str, list] = {}
    for r in rows:
        by_type.setdefault(r["ptype"], []).append(r)
    return {"as_of": base["as_of"].isoformat(), "rows": rows, "portfolio": portfolio(rows),
            "future": future_delays(rows),
            "by_type": {k: portfolio(v) for k, v in by_type.items()},
            "sigma": SIGMA, "red": RED, "yellow": YELLOW}


async def compute(session, allowed: set | None = None, history: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    out = assess(await le.snapshot(session), allowed)
    if history is not None:
        out["history"] = link_history(out["rows"], history)
    return out
