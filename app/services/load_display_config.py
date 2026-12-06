"""Display-only settings for the load screens (תצוגה בלבד — never read by load_engine).

Yaron's decision 2026-12-04 14:48: a project whose urgency ratio (days to the
FC / days the stages need) is under UNREALISTIC_RATIO is shown two ways side by
side — A by the file's FC (the engine as it is), B by calibrated stage
durations. The calibration waits for the managers' input: until a value is
entered here, B uses the duration the engine already uses
(load_assumptions.effective) and the screen labels every such stage PENDING.
Never put a number here that the managers did not give.
"""
from __future__ import annotations

# Yaron 2026-12-04: under this ratio the FC date is not realistic
UNREALISTIC_RATIO = 0.3

# Calibrated stage durations for scenario B, in months: {project type: {stage: months}}.
# EMPTY ON PURPOSE — managers' calibration pending. A missing entry = the
# engine's current effective duration, shown with PENDING.
CALIBRATED_MONTHS: dict[str, dict[str, float]] = {}
CALIBRATED_SOURCE = "כיול מנהלים"
PENDING = "ממתין לכיול מנהלים"

# Capacity per sector (projects in parallel). None = not defined: the resources
# table (load_assumptions) is not complete yet — the gauges say so, no guess.
SECTOR_CAPACITY: dict[str, float | None] = {
    "מגזר תכנון": None, "מגזר פיקוח": None, "מגזר ביצוע": None, "ניהול פרויקטים": None,
}
NO_CAPACITY = "אין קיבולת מוגדרת"

# The model has no inflow of new projects (Ben's note 2026-12-04): past this
# many months after the report the load can only fall — drawn as a partial horizon.
PARTIAL_HORIZON_MONTHS = 12
