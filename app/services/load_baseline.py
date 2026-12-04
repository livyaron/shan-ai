"""What the planned load page can stand on — one line of counts in the log.

Read-only. Answers, before anything is built: how many active projects carry a
project type and a station type from the lessons module, whether the file's
"סוג" agrees with it, how deep the weekly history is, and how many stage
durations were seen from entry to exit (by stage × type × station).

Numbers and type/stage labels only — never a project or a person — so the
result can be written to the log (line starts with LOG_PREFIX); that is how a
session without database access reads it. `load_links` is the only own DB
access; `compute` is pure.
"""
from __future__ import annotations

import json
import logging
from collections import Counter, defaultdict
from statistics import median
from typing import Any

import pandas as pd
from sqlalchemy import text

from app.services import pattern_service as ps

logger = logging.getLogger(__name__)

LOG_PREFIX = "LOAD_BASELINE "
NONE = "—"

_LINKS_SQL = text("""
    SELECT lp.shan_project_identifier AS identifier, lp.project_type AS l_type, lp.station_type,
           COALESCE(lp.station_type_set, true) AS station_set
    FROM lessons.projects lp
    WHERE lp.shan_project_identifier IS NOT NULL AND lp.shan_project_identifier <> ''
""")
_LESSONS_TOTAL_SQL = text("SELECT COUNT(*) FROM lessons.projects")


async def load_links(session) -> tuple[pd.DataFrame, int]:
    rows = (await session.execute(_LINKS_SQL)).all()
    total = (await session.execute(_LESSONS_TOTAL_SQL)).scalar() or 0
    return pd.DataFrame(rows, columns=["identifier", "l_type", "station_type", "station_set"]), int(total)


def _segments(snaps: pd.DataFrame) -> list[dict[str, Any]]:
    """Runs of one stage per project over consecutive report dates.
    `complete` = the run's entry and exit were both seen in the history."""
    out: list[dict[str, Any]] = []
    for pid, g in snaps.sort_values("report_date").groupby("project_id"):
        rows = list(zip(g["report_date"], g["stage"]))
        i = 0
        while i < len(rows):
            j = i
            while j + 1 < len(rows) and rows[j + 1][1] == rows[i][1]:
                j += 1
            entered = i > 0
            exited = j + 1 < len(rows)
            end = rows[j + 1][0] if exited else rows[j][0]
            out.append({"project_id": pid, "stage": rows[i][1] or NONE,
                        "days": (end - rows[i][0]).days, "complete": entered and exited,
                        "entered": entered, "exited": exited})
            i = j + 1
    return out


def compute(frames: ps.Frames, links: pd.DataFrame, lessons_total: int) -> dict[str, Any]:
    projects = frames.projects
    active = projects[projects["is_active"].fillna(False).astype(bool)]
    dup = links["identifier"].value_counts()
    first = links.drop_duplicates("identifier")
    act = active.merge(first, on="identifier", how="left")
    linked = act["l_type"].notna()

    def tab(df: pd.DataFrame, a: str, b: str) -> dict[str, dict[str, int]]:
        t: dict[str, dict[str, int]] = defaultdict(dict)
        for (x, y), n in df.fillna(NONE).groupby([a, b]).size().items():
            t[str(x)][str(y)] = int(n)
        return dict(t)

    snaps = ps.canonical_snaps(frames.snaps)
    dates = sorted(snaps["report_date"].unique())
    gaps = [(dates[k + 1] - dates[k]).days for k in range(len(dates) - 1)]
    segs = pd.DataFrame(_segments(snaps)) if not snaps.empty else pd.DataFrame(
        columns=["project_id", "stage", "days", "complete"])
    types = projects[["project_id", "identifier", "project_type"]].merge(first, on="identifier", how="left")
    segs = segs.merge(types, on="project_id", how="left").fillna({"l_type": NONE, "station_type": NONE,
                                                                   "project_type": NONE})
    durations: dict[str, dict[str, Any]] = {}
    for (stage, lt, st), g in segs.groupby(["stage", "l_type", "station_type"]):
        done = g[g["complete"]]["days"].tolist()
        durations[f"{stage} | {lt} | {st}"] = {
            "complete": len(done), "open": int((~g["complete"]).sum()),
            "median_days": median(done) if done else None,
            "max_open_days": int(g[~g["complete"]]["days"].max()) if (~g["complete"]).any() else None}

    return {
        "active": int(len(active)),
        "active_linked_to_lessons": int(linked.sum()),
        "active_unlinked_by_file_type": {str(k): int(v) for k, v in
                                         act[~linked]["project_type"].fillna(NONE).value_counts().items()},
        "lessons_projects_total": lessons_total,
        "lessons_rows_with_identifier": int(len(links)),
        "identifiers_linked_twice": int((dup > 1).sum()),
        "lessons_links_to_unknown_or_inactive": int((~first["identifier"].isin(active["identifier"])).sum()),
        "active_by_lessons_type_x_station": tab(act[linked], "l_type", "station_type"),
        # station_type_set = a person picked the station type; false = still the column default
        "active_station_set_by_lessons_type": tab(act[linked].assign(
            station_set=act[linked]["station_set"].map({True: "set", False: "unset"})), "l_type", "station_set"),
        "active_by_lessons_type_x_station_set_only": tab(act[linked & (act["station_set"] == True)],  # noqa: E712
                                                         "l_type", "station_type"),
        "active_file_type_x_lessons_type": tab(act, "project_type", "l_type"),
        "active_by_stage": {str(k): int(v) for k, v in
                            active.merge(snaps.sort_values("report_date").drop_duplicates("project_id", keep="last")
                                         [["project_id", "stage"]], on="project_id", how="left")["stage"]
                            .fillna(NONE).value_counts().items()},
        "report_dates": {"n": len(dates), "first": str(dates[0]) if dates else None,
                         "last": str(dates[-1]) if dates else None,
                         "gap_days": dict(Counter(gaps))},
        "stage_runs": {"complete": int(segs["complete"].sum()) if len(segs) else 0,
                       "open": int((~segs["complete"]).sum()) if len(segs) else 0},
        "durations_stage_type_station": durations,
    }


async def snapshot(session, log: bool = True) -> dict[str, Any]:
    """Compute now; never raises."""
    try:
        links, total = await load_links(session)
        result = compute(await ps.load_frames(session), links, total)
    except Exception as e:  # noqa: BLE001
        logger.warning("load baseline failed: %s", e)
        print(f"Warning: load baseline failed: {e}", flush=True)
        return {"ok": False}
    if log:
        print(LOG_PREFIX + json.dumps(ps._plain(result), ensure_ascii=False, separators=(",", ":"),
                                      default=str), flush=True)
    return {"ok": True, **result}
