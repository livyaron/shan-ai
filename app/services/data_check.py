"""בדיקת נתונים — what blocks the load page, by name, fixable in place (admin only).

The counts are `load_baseline` (logged, no names); this is the same reading
WITH names, behind the admin login, plus the one-click fixes. Every fix goes
through the module that owns the field — nothing here re-spells a rule:

    station type  lessons.projects.station_type (+ station_type_set) — the
                  module owns it; labels from project_visual.STATION_LABELS
    file type     lessons_project_link.project_type_for / TYPE_LABELS
    missing type  lessons_project_link.complete (master_overrides + create)
    create        lessons_project_link.create_missing
    bad link      lessons_project_link.link(…, None)

The file (stage, type, name) is never written: a missing stage is listed with
where to fix it in the master file. Suggestions (station from the name) are
pre-selected hints only — nothing is saved without the admin's click.
`load_rows` is the only DB access; `issues` is pure.
"""
from __future__ import annotations

from typing import Any

from sqlalchemy import text

from app.services import lessons_project_link as lpl
from app.services import project_visual as pv
from app.services import stage_sectors as ss

MOBILITY = "mobility"
KINDS = ("station", "no_site", "type_unknown", "type_mismatch", "missing_type", "to_create", "bad_link",
         "no_stage", "out_of_scope", "closed_active")

_ACTIVE_SQL = text("""
    SELECT p.project_identifier AS identifier, p.name, p.manager, p.stage, p.project_type AS file_type,
           lp.id AS lp_id, lp.project_type AS l_type, lp.station_type, NULLIF(TRIM(lp.site), '') AS site,
           COALESCE(lp.station_type_set, true) AS station_set
    FROM public.projects p
    LEFT JOIN lessons.projects lp ON lp.shan_project_identifier = p.project_identifier
    WHERE p.is_active ORDER BY p.name
""")
_BAD_LINKS_SQL = text("""
    SELECT lp.id AS lp_id, lp.name, lp.shan_project_identifier AS identifier
    FROM lessons.projects lp
    LEFT JOIN public.projects p ON p.project_identifier = lp.shan_project_identifier AND p.is_active
    WHERE lp.shan_project_identifier IS NOT NULL AND lp.shan_project_identifier <> '' AND p.id IS NULL
    ORDER BY lp.name
""")
# What was already chosen per site — one site is one station (user 2026-11-28)
_SITE_SQL = text("""
    SELECT TRIM(site) AS site, station_type FROM lessons.projects
    WHERE COALESCE(station_type_set, true) AND COALESCE(TRIM(site), '') <> ''
""")
_KNOWN_SITES_SQL = text("""
    SELECT DISTINCT TRIM(site) FROM lessons.projects WHERE COALESCE(TRIM(site), '') <> '' ORDER BY 1
""")


async def load_rows(session) -> tuple[list[dict[str, Any]], list[dict[str, Any]], set[str], dict[str, set[str]], list[str]]:
    active = [dict(r) for r in (await session.execute(_ACTIVE_SQL)).mappings().all()]
    bad = [dict(r) for r in (await session.execute(_BAD_LINKS_SQL)).mappings().all()]
    chosen: dict[str, set[str]] = {}
    for site, station in (await session.execute(_SITE_SQL)).all():
        chosen.setdefault(site, set()).add(station)
    sites = [r[0] for r in (await session.execute(_KNOWN_SITES_SQL)).all()]
    return active, bad, await lpl._dismissed_ids(session), chosen, sites


def is_mobile(r: dict[str, Any]) -> bool:
    """A mobile substation by definition (project_visual's reading): the lessons
    type is ניידות, or the file's type or the name says ניידת/ניידות."""
    return (r.get("l_type") == MOBILITY or bool(pv.NAME_MOBILE.search(r.get("file_type") or ""))
            or bool(pv.NAME_MOBILE.search(r.get("name") or "")))


def station_hint(name: str | None) -> str | None:
    """A pre-selected suggestion from the project's name — never saved on its own."""
    if pv.NAME_CLOSED.search(name or ""):
        return "closed"
    if pv.NAME_OPEN.search(name or ""):
        return "open"
    return None


def site_hint(name: str | None, known: list[str]) -> str | None:
    """A site already used in the module that the project's name contains
    (longest wins: "באר שבע צפון" over "באר שבע"). A hint only. Pure."""
    text_ = f" {' '.join((name or '').split())} "
    hits = [s for s in known if s and f" {s} " in text_]
    return max(hits, key=len) if hits else None


def issues(active: list[dict[str, Any]], bad_links: list[dict[str, Any]],
           dismissed: set[str] = frozenset(),
           site_choices: dict[str, set[str]] | None = None,
           known_sites: list[str] | None = None) -> dict[str, list[dict[str, Any]]]:
    """Every row that needs a person, by kind (KINDS). Pure.

    A station-type row's suggestion, strongest first: the one type already
    chosen on another project of the same site (one site = one station, user
    2026-11-28) · a mobile substation for a mobility project · the name."""
    site_choices = site_choices or {}
    out: dict[str, list[dict[str, Any]]] = {k: [] for k in KINDS}
    for r in active:
        stage = ss.normalize_stage(r.get("stage"))
        if not stage:
            out["no_stage"].append(r)
        elif ss.is_closed(stage):
            out["closed_active"].append(r)
        mobile = is_mobile(r)
        expected = lpl.master_type({"stage": r.get("stage"), "project_type": r.get("file_type")})
        if r.get("lp_id") is None:
            if lpl.excluded({"project_type": r.get("file_type")}) or r.get("identifier") in dismissed:
                out["out_of_scope"].append(r)
            elif expected is None:
                out["missing_type"].append(r)
            else:
                out["to_create"].append(r)
            continue
        if expected is None and not mobile and r.get("file_type"):
            out["type_unknown"].append(r)
        elif expected is not None and expected != r.get("l_type"):
            out["type_mismatch"].append({**r, "expected": expected})
        elif expected is None and mobile and r.get("l_type") != MOBILITY:
            out["type_mismatch"].append({**r, "expected": MOBILITY})
        if not r.get("site"):
            out["no_site"].append({**r, "site_hint": site_hint(r.get("name"), known_sites or [])})
        if not r.get("station_set"):
            same_site = site_choices.get(r.get("site") or "", set())
            if len(same_site) == 1:
                hint, why = next(iter(same_site)), "site"
            elif mobile:
                hint, why = "mobile_substation", "mobile"
            else:
                hint = station_hint(r.get("name"))
                why = "name" if hint else None
            out["station"].append({**r, "hint": hint, "hint_why": why})
    out["bad_link"] = list(bad_links)
    out["station"].sort(key=lambda r: (r.get("site") is None, r.get("site") or "", r.get("name") or ""))
    return out


def station_sites(rows: list[dict[str, Any]]) -> dict[str, int]:
    """Sites holding 2+ station-type rows — set once for the whole site. Pure."""
    counts: dict[str, int] = {}
    for r in rows:
        if r.get("site"):
            counts[r["site"]] = counts.get(r["site"], 0) + 1
    return {s: n for s, n in counts.items() if n > 1}


def summary(found: dict[str, list[dict[str, Any]]]) -> dict[str, int]:
    return {k: len(v) for k, v in found.items()}


# ---------------------------------------------------------------- fixes (admin)

TYPE_CHOICES = lpl.TYPE_LABELS


async def set_station(session, admin, items: list[dict[str, Any]]) -> tuple[int, str | None]:
    """items = [{lp_id, station}] → saved, problem."""
    done = 0
    for it in items:
        station = it.get("station")
        if station not in pv.STATION_LABELS:
            return done, "סוג תחנה לא מוכר"
        row = (await session.execute(text(
            "UPDATE lessons.projects SET station_type = :s, station_type_set = true "
            "WHERE id = :p RETURNING name"), {"s": station, "p": int(it["lp_id"])})).first()
        if row is None:
            return done, "פרויקט הלקחים לא קיים"
        await lpl._log(session, admin, "station_type_set", it["lp_id"], row[0],
                       f"סוג תחנה: {pv.STATION_LABELS[station]} (מסך בדיקת נתונים)")
        done += 1
    return done, None


async def set_lessons_type(session, admin, lp_id: int, project_type: str) -> str | None:
    """Align a linked lessons project's type (the file's is unknown or differs)."""
    if project_type not in TYPE_CHOICES:
        return "סוג פרויקט לא מוכר"
    row = (await session.execute(text(
        "UPDATE lessons.projects SET project_type = :t WHERE id = :p RETURNING name"),
        {"t": project_type, "p": lp_id})).first()
    if row is None:
        return "פרויקט הלקחים לא קיים"
    await lpl._log(session, admin, "project_type_set", lp_id, row[0],
                   f"סוג פרויקט: {TYPE_CHOICES[project_type]} (מסך בדיקת נתונים)")
    return None


SITE_MAX = 120


async def set_sites(session, admin, items: list[dict[str, Any]]) -> tuple[int, str | None]:
    """items = [{lp_id, site}] → saved, problem. The module owns the site."""
    done = 0
    for it in items:
        site = " ".join(str(it.get("site") or "").split())
        if not site or len(site) > SITE_MAX:
            return done, "שם אתר ריק או ארוך מדי"
        row = (await session.execute(text(
            "UPDATE lessons.projects SET site = :s WHERE id = :p RETURNING name"),
            {"s": site, "p": int(it["lp_id"])})).first()
        if row is None:
            return done, "פרויקט הלקחים לא קיים"
        await lpl._log(session, admin, "site_set", it["lp_id"], row[0], f"אתר: {site} (מסך בדיקת נתונים)")
        done += 1
    return done, None


async def apply(session, admin, body: dict[str, Any]) -> dict[str, Any]:
    """One action from the page. Returns {ok, error?, done?}. Commits on success."""
    action = body.get("action")
    if action == "station":
        done, err = await set_station(session, admin, list(body.get("items") or []))
    elif action == "site":
        done, err = await set_sites(session, admin, list(body.get("items") or []))
    elif action == "lessons_type":
        done, err = 1, await set_lessons_type(session, admin, int(body["lp_id"]), str(body.get("project_type")))
    elif action == "complete_type":
        done, err = 1, await lpl.complete(session, admin, str(body["identifier"]),
                                          project_type=str(body.get("project_type")))
    elif action == "create":
        done, err = await lpl.create_missing(session, admin, {str(body["identifier"])})
        if not err and not done:
            err = "הפרויקט לא נוצר — ייתכן שהוא ממתין להחלטה בלשונית קישור פרויקטים"
    elif action == "unlink":
        done, err = 1, await lpl.link(session, admin, int(body["lp_id"]), None)
    else:
        return {"ok": False, "error": "פעולה לא מוכרת"}
    if err:
        await session.rollback()
        return {"ok": False, "error": err, "done": 0}
    await session.commit()
    return {"ok": True, "done": done}
