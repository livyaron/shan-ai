from sqlalchemy import Column, Integer, BigInteger, String, Text, DateTime, Date, Boolean, ForeignKey, Enum, JSON, Float, Index, UniqueConstraint, LargeBinary
from sqlalchemy.ext.declarative import declarative_base
from sqlalchemy.orm import relationship
from pgvector.sqlalchemy import Vector
from datetime import datetime
import enum

Base = declarative_base()

class RoleEnum(str, enum.Enum):
    PROJECT_MANAGER = "project_manager"
    DEPARTMENT_MANAGER = "department_manager"
    DEPUTY_DIVISION_MANAGER = "deputy_division_manager"
    DIVISION_MANAGER = "division_manager"
    VIEWER = "viewer"

class DecisionTypeEnum(str, enum.Enum):
    INFO = "info"
    NORMAL = "normal"
    CRITICAL = "critical"
    UNCERTAIN = "uncertain"

class DecisionStatusEnum(str, enum.Enum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"
    EXECUTED = "executed"

class DistributionTypeEnum(str, enum.Enum):
    INFO = "info"
    EXECUTION = "execution"
    APPROVAL = "approval"

class RaciRoleEnum(str, enum.Enum):
    RESPONSIBLE = "R"
    ACCOUNTABLE = "A"
    CONSULTED = "C"
    INFORMED = "I"

class DistributionStatusEnum(str, enum.Enum):
    PENDING = "pending"
    ACKNOWLEDGED = "acknowledged"
    APPROVED = "approved"
    REJECTED = "rejected"
    DONE = "done"

class User(Base):
    __tablename__ = "users"

    id = Column(Integer, primary_key=True, index=True)
    telegram_id = Column(BigInteger, unique=True, index=True, nullable=True)
    username = Column(String(255), unique=True, index=True)
    password_hash = Column(String(255), nullable=False, default="$2b$12$KIXxPfIPJ0hwi0pYjZlVBe82rJmDreXxB0E8hSXIWkIV9O8Y3bPha")  # default: bcrypt("1234")
    # "עדיין סיסמת ברירת המחדל?" — bcrypt cannot be asked this per page load
    # (a checkpw per user would cost seconds), so the answer is cached here and
    # kept current by every write path. NULL = not checked yet (backfilled at
    # startup); it never means False.
    password_is_default = Column(Boolean, nullable=True)
    role = Column(Enum(RoleEnum), nullable=True, default=None)
    email = Column(String(255), nullable=True)
    registration_code = Column(String(10), unique=True, nullable=True, index=True)
    profile_token = Column(String(32), unique=True, nullable=True, index=True)
    photo_path = Column(String(512), nullable=True)
    avatar_path = Column(String(512), nullable=True)
    is_admin = Column(Boolean, default=False, nullable=False)
    job_title = Column(String(255), nullable=True)
    responsibilities = Column(Text, nullable=True)   # תחומי אחריות — used for AI RACI assignment
    hierarchy_level = Column(Integer, nullable=True)
    # חדר מבצעים: which board layout this user sees. NULL = the default
    # (war_room_styles.DEFAULT_STYLE), so nobody gets a new screen unasked.
    war_room_style = Column(String(16), nullable=True)
    sector = Column(String(16), nullable=True)   # stage_sectors key; decides the patterns view (PLAN.md P3)
    manager_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    manager = relationship("User", remote_side="User.id", foreign_keys="User.manager_id", uselist=False)
    messages = relationship("Message", back_populates="user")
    decisions = relationship("Decision", back_populates="submitter", foreign_keys="Decision.submitter_id")

class Message(Base):
    __tablename__ = "messages"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), index=True)
    content = Column(Text)
    telegram_message_id = Column(Integer)
    created_at = Column(DateTime, default=datetime.utcnow, index=True)

    user = relationship("User", back_populates="messages")

class Decision(Base):
    __tablename__ = "decisions"

    id = Column(Integer, primary_key=True, index=True)
    submitter_id = Column(Integer, ForeignKey("users.id"), index=True)

    type = Column(Enum(DecisionTypeEnum))
    status = Column(Enum(DecisionStatusEnum), default=DecisionStatusEnum.PENDING)

    summary = Column(Text)
    problem_description = Column(Text)
    recommended_action = Column(Text)
    requires_approval = Column(Boolean, default=False)

    assumptions = Column(Text)  # JSON string of assumptions list
    risks = Column(Text)  # JSON string of risks list
    measurability = Column(String(50))  # MEASURABLE, PARTIAL, NOT_MEASURABLE

    feedback_score = Column(Integer, nullable=True)       # 1-5 rating
    feedback_notes = Column(Text, nullable=True)
    feedback_requested_at = Column(DateTime, nullable=True)

    embedding = Column(Vector(384), nullable=True)        # pgvector RAG

    created_at = Column(DateTime, default=datetime.utcnow, index=True)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    completed_at = Column(DateTime, nullable=True)

    is_relevant        = Column(Boolean, nullable=False, default=True, server_default="true")
    irrelevant_reason  = Column(Text, nullable=True)
    irrelevant_at      = Column(DateTime, nullable=True)
    irrelevant_by_id   = Column(Integer, ForeignKey("users.id"), nullable=True)
    # Optional link to a master-file project (project_links). ALTERed in at
    # startup; SET NULL — a project row going away never deletes a decision.
    project_id         = Column(Integer, ForeignKey("projects.id", ondelete="SET NULL"),
                                nullable=True, index=True)

    submitter = relationship("User", back_populates="decisions", foreign_keys=[submitter_id])
    irrelevant_by = relationship("User", foreign_keys=[irrelevant_by_id])
    # selectin: loaded with the row, so a card can show it after the session closes.
    project = relationship("Project", foreign_keys=[project_id], lazy="selectin")
    distributions = relationship("DecisionDistribution", back_populates="decision", cascade="all, delete-orphan")
    raci_roles = relationship("DecisionRaciRole", back_populates="decision", cascade="all, delete-orphan")


class DecisionDistribution(Base):
    __tablename__ = "decision_distributions"

    id = Column(Integer, primary_key=True, index=True)
    decision_id = Column(Integer, ForeignKey("decisions.id"), index=True)
    user_id = Column(Integer, ForeignKey("users.id"), index=True)
    distribution_type = Column(Enum(DistributionTypeEnum))
    status = Column(Enum(DistributionStatusEnum), default=DistributionStatusEnum.PENDING)
    sent_at = Column(DateTime, nullable=True)
    responded_at = Column(DateTime, nullable=True)
    notes = Column(Text, nullable=True)

    decision = relationship("Decision", back_populates="distributions")
    user = relationship("User")


class DecisionFeedback(Base):
    __tablename__ = "decision_feedbacks"

    id          = Column(Integer, primary_key=True, index=True)
    decision_id = Column(Integer, ForeignKey("decisions.id"), index=True)
    user_id     = Column(Integer, ForeignKey("users.id"), index=True)
    score       = Column(Integer)           # 1-5
    notes       = Column(Text, nullable=True)
    created_at  = Column(DateTime, default=datetime.utcnow)

    decision = relationship("Decision")
    user     = relationship("User")


class KnowledgeFile(Base):
    __tablename__ = "knowledge_files"

    id            = Column(Integer, primary_key=True, index=True)
    original_name = Column(String(255))
    file_path     = Column(String(512))
    file_type     = Column(String(10))           # pdf | docx | xlsx
    file_size     = Column(Integer, default=0)
    uploader_id   = Column(Integer, ForeignKey("users.id"), nullable=True)
    summary       = Column(Text, nullable=True)
    chunk_count   = Column(Integer, default=0)
    status        = Column(String(20), default="processing")  # processing | ready | error
    is_master     = Column(Boolean, default=False, nullable=False, server_default="false")
    created_at    = Column(DateTime, default=datetime.utcnow)

    uploader = relationship("User")
    chunks   = relationship("KnowledgeChunk", back_populates="file", cascade="all, delete-orphan")


class KnowledgeChunk(Base):
    __tablename__ = "knowledge_chunks"

    id        = Column(Integer, primary_key=True, index=True)
    file_id   = Column(Integer, ForeignKey("knowledge_files.id"), index=True)
    chunk_idx = Column(Integer)
    content   = Column(Text)
    embedding = Column(Vector(384), nullable=True)

    file = relationship("KnowledgeFile", back_populates="chunks")


class LessonLearned(Base):
    __tablename__ = "lessons_learned"

    id            = Column(Integer, primary_key=True, index=True)
    decision_id   = Column(Integer, ForeignKey("decisions.id"), nullable=False, index=True)
    lesson_text   = Column(Text, nullable=False)
    decision_type = Column(String(20), nullable=True)   # info/normal/critical/uncertain
    tags          = Column(Text, nullable=True)          # JSON array of keywords
    embedding     = Column(Vector(384), nullable=True)
    created_at    = Column(DateTime, default=datetime.utcnow)

    decision = relationship("Decision")


class KnowledgeSummary(Base):
    """Per decision-type aggregated knowledge summary, regenerated after each batch extraction."""
    __tablename__ = "knowledge_summaries"

    id            = Column(Integer, primary_key=True, index=True)
    decision_type = Column(String(20), nullable=False, unique=True, index=True)
    summary_text  = Column(Text, nullable=False)
    lesson_count  = Column(Integer, default=0)
    updated_at    = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class DecisionRaciRole(Base):
    __tablename__ = "decision_raci_roles"

    id             = Column(Integer, primary_key=True, index=True)
    decision_id    = Column(Integer, ForeignKey("decisions.id"), nullable=False, index=True)
    user_id        = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    role           = Column(Enum(RaciRoleEnum), nullable=False)
    assigned_by_ai = Column(Boolean, default=True, nullable=False)
    created_at     = Column(DateTime, default=datetime.utcnow)

    decision = relationship("Decision", back_populates="raci_roles")
    user     = relationship("User")


class QueryLog(Base):
    """Logs every RAG query with AI response and user feedback."""
    __tablename__ = "query_logs"

    id            = Column(Integer, primary_key=True, index=True)
    question      = Column(Text, nullable=False)
    ai_response   = Column(Text, nullable=False)
    sources_used  = Column(JSON, nullable=True)       # [{"file": "name.xlsx"}, ...]
    user_feedback = Column(Integer, default=0)         # 1=up, -1=down, 0=none
    admin_note    = Column(Text, nullable=True)
    is_accurate   = Column(Boolean, nullable=True)
    analyzed      = Column(Boolean, default=False)     # True after optimization run consumed this log
    failure_type  = Column(String(20), nullable=True)  # taxonomy: WRONG_PROJECT|MISSING_DATA|HALLUCINATION|UNSTABLE|STRUCTURE|REFUSED (legacy: TERMINOLOGY)
    fix_suggestion = Column(Text, nullable=True)
    user_id       = Column(Integer, ForeignKey("users.id"), nullable=True)
    timestamp     = Column(DateTime, default=datetime.utcnow, index=True)
    llm_provider  = Column(String(50), nullable=True)   # "Groq" | "Gemma"
    is_fallback   = Column(Boolean, nullable=True)      # True if backup provider was used
    judge_verdict = Column(String(10), nullable=True)   # "PASS" | "PARTIAL" | "FAIL" — set by eval_judge_service
    judged_against_gold = Column(Boolean, nullable=True)  # True=compared to real gold, False=LLM-guessed reference, None=not judged

    user = relationship("User")


class QuerySynonym(Base):
    """Learned synonyms from optimization runs, used to expand future queries."""
    __tablename__ = "query_synonyms"

    id         = Column(Integer, primary_key=True)
    original   = Column(String(255), unique=True, nullable=False, index=True)
    synonyms   = Column(JSON, nullable=False)   # list of strings
    source     = Column(String(20), default="ai")  # "ai" or "admin"
    created_at = Column(DateTime, default=datetime.utcnow)


class LLMConfig(Base):
    """Per-usage LLM provider configuration, managed from the admin dashboard."""
    __tablename__ = "llm_config"

    usage_name  = Column(String(64), primary_key=True)   # e.g. "decision_analysis"
    provider    = Column(String(16), nullable=False, default="groq")  # groq | gemma | auto
    fallback    = Column(Boolean, nullable=False, default=True)
    label_he    = Column(String(128), nullable=True)      # Hebrew display label
    updated_at  = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    updated_by  = Column(String(255), nullable=True)


class RACISuggestionStatusEnum(str, enum.Enum):
    PENDING = "pending"    # not yet acted upon
    ACCEPTED = "accepted"  # user accepted as-is
    EDITED = "edited"      # user changed roles before saving


class RACISuggestion(Base):
    """Stores each AI RACI proposal per decision for learning and visibility."""
    __tablename__ = "raci_suggestions"

    id                   = Column(Integer, primary_key=True, index=True)
    decision_id          = Column(Integer, ForeignKey("decisions.id"), unique=True, index=True)
    suggested_assignments = Column(JSON)          # [{user_id, role, reason}]
    final_assignments    = Column(JSON, nullable=True)  # [{user_id, role}] after user edits
    outcome              = Column(Enum(RACISuggestionStatusEnum), default=RACISuggestionStatusEnum.PENDING)
    edit_reason          = Column(Text, nullable=True)  # entered on web by manager
    reason_analyzed      = Column(Boolean, default=False, server_default="false")
    created_at           = Column(DateTime, default=datetime.utcnow)
    accepted_at          = Column(DateTime, nullable=True)

    decision = relationship("Decision")


class RACIRule(Base):
    """Manual override rules injected into the RACI AI prompt."""
    __tablename__ = "raci_rules"

    id             = Column(Integer, primary_key=True, index=True)
    title          = Column(String(255), nullable=False)
    rule_text      = Column(Text, nullable=False)  # Hebrew text injected verbatim
    is_active      = Column(Boolean, default=True, nullable=False)
    created_by_id  = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at     = Column(DateTime, default=datetime.utcnow)

    created_by = relationship("User")


class Project(Base):
    """Project management — synced from master file, updated via project_sync service."""
    __tablename__ = "projects"

    id                    = Column(Integer, primary_key=True, index=True)
    project_identifier    = Column(String(100), unique=True, index=True, nullable=False)
    name                  = Column(String(500), nullable=True)
    project_type          = Column(String(100), nullable=True)
    stage                 = Column(String(100), nullable=True)
    manager               = Column(String(255), nullable=True)
    weekly_report         = Column(Text, nullable=True)
    weekly_report_brief   = Column(String(500), nullable=True)
    risks                 = Column(Text, nullable=True)
    to_handle             = Column(Text, nullable=True)
    dev_plan_date         = Column(Date, nullable=True)
    estimated_finish_date = Column(Date, nullable=True)
    # Master-file columns captured for the pattern engine (PLAN.md P0). ALTERed
    # in at startup (app/main.py) — create_all never alters an existing table.
    finish_date_text      = Column(Text, nullable=True)        # יעד חשמול מסתמן when it is prose, not a date
    controller            = Column(String(255), nullable=True)  # תו"ב
    short_supervisors     = Column(Boolean, nullable=True)      # חוסר במשגיחים
    short_testers         = Column(Boolean, nullable=True)      # חוסר בבודקים
    critical_tier         = Column(String(32), nullable=True)   # פרויקטים קריטים
    approved_date         = Column(Date, nullable=True)         # יעד חשמול מאושר ע"י מנהל האגף (read from its text if prose)
    approved_text         = Column(Text, nullable=True)         # …the same cell when it is prose
    last_updated          = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    is_active             = Column(Boolean, default=True, nullable=False)

    snapshots = relationship("ProjectSnapshot", back_populates="project", order_by="ProjectSnapshot.snapshot_date")


class ProjectSnapshot(Base):
    __tablename__ = "project_snapshots"

    id                    = Column(Integer, primary_key=True)
    project_id            = Column(Integer, ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    snapshot_date         = Column(Date, nullable=False, index=True)
    stage                 = Column(String(100), nullable=True)
    estimated_finish_date = Column(Date, nullable=True)
    dev_plan_date         = Column(Date, nullable=True)
    risks                 = Column(Text, nullable=True)
    to_handle             = Column(Text, nullable=True)
    weekly_report_brief   = Column(String(500), nullable=True)
    is_active             = Column(Boolean, nullable=True)
    risk_score            = Column(Integer, nullable=True)
    days_overdue          = Column(Integer, nullable=True)
    finish_date_text      = Column(Text, nullable=True)
    controller            = Column(String(255), nullable=True)
    short_supervisors     = Column(Boolean, nullable=True)
    short_testers         = Column(Boolean, nullable=True)
    critical_tier         = Column(String(32), nullable=True)
    approved_date         = Column(Date, nullable=True)
    approved_text         = Column(Text, nullable=True)
    created_at            = Column(DateTime, default=datetime.utcnow)

    project               = relationship("Project", back_populates="snapshots")

    __table_args__ = (UniqueConstraint("project_id", "snapshot_date"),)


class ProjectWeeklyEntry(Base):
    """One `פירוט שבועי <date>` cell of the master file (PLAN.md P0).

    Every weekly file repeats the whole history of weekly columns; the sync used
    to keep only the last one. A later report may correct an earlier week, so
    the row keeps the newest `source_report_date` — an older file replayed
    during a backfill never overwrites what a newer file said.
    """
    __tablename__ = "project_weekly_entries"

    id                 = Column(Integer, primary_key=True)
    project_id         = Column(Integer, ForeignKey("projects.id", ondelete="CASCADE"),
                                nullable=False, index=True)
    week_date          = Column(Date, nullable=False, index=True)
    text               = Column(Text, nullable=False)
    text_hash          = Column(String(16), nullable=False)
    source_report_date = Column(Date, nullable=False)
    created_at         = Column(DateTime, default=datetime.utcnow)
    updated_at         = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    __table_args__ = (UniqueConstraint("project_id", "week_date"),)


class ProjectReport(Base):
    __tablename__ = "project_reports"

    id             = Column(Integer, primary_key=True, index=True)
    user_id        = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    generated_at   = Column(DateTime, default=datetime.utcnow, nullable=False, index=True)
    report_data    = Column(JSON, nullable=True)
    html_content   = Column(Text, nullable=True)

    user = relationship("User")


class ProjectReportSchedule(Base):
    __tablename__ = "project_report_schedules"

    id            = Column(Integer, primary_key=True, index=True)
    user_id       = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), unique=True, nullable=False, index=True)
    enabled       = Column(Boolean, default=False, nullable=False)
    day_of_week   = Column(Integer, nullable=True)   # 0=Sun … 6=Sat; None = every day
    hour_il       = Column(Integer, default=8,  nullable=False)  # Israel time
    minute_il     = Column(Integer, default=0,  nullable=False)
    last_sent_at  = Column(DateTime, nullable=True)
    created_by_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    # User (weekly) report schedule
    ur_enabled    = Column(Boolean, default=False, nullable=False)
    ur_dow        = Column(Integer, nullable=True)
    ur_hour_il    = Column(Integer, default=8,  nullable=False)
    ur_minute_il  = Column(Integer, default=0,  nullable=False)
    ur_last_sent_at = Column(DateTime, nullable=True)

    user       = relationship("User", foreign_keys=[user_id])
    created_by = relationship("User", foreign_keys=[created_by_id])


class MissionStatusEnum(str, enum.Enum):
    # Stored as VARCHAR (not PG enum) — see .claude/rules/missions-war-room.md; never convert to a PG enum.
    # open/closed only: the intermediate 'in_progress' is removed. Progress is
    # reported via MissionUpdate rows, not a status change. Legacy rows are
    # normalized to 'open' at startup (app/main.py).
    OPEN = "open"
    DONE = "done"
    CANCELLED = "cancelled"


class Mission(Base):
    """Operations-room mission (חדר מבצעים) — Eisenhower urgent×important board."""
    __tablename__ = "missions"

    id              = Column(Integer, primary_key=True, index=True)
    title           = Column(String(255), nullable=False)
    description     = Column(Text, nullable=True)
    is_urgent       = Column(Boolean, nullable=False, default=False, server_default="false")
    is_important    = Column(Boolean, nullable=False, default=False, server_default="false")
    status          = Column(String(20), nullable=False, default="open", server_default="open")
    owner_id        = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    created_by_id   = Column(Integer, ForeignKey("users.id"), nullable=True)
    due_date        = Column(Date, nullable=True)   # Israel-local calendar day
    overdue_notified_at = Column(DateTime, nullable=True)   # set only after a successful alert send
    created_at      = Column(DateTime, default=datetime.utcnow)
    updated_at      = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    completed_at    = Column(DateTime, nullable=True)
    # משימת המשך: the mission this one grew out of. SET NULL and not CASCADE on
    # purpose — losing the parent must never delete work that is still open; the
    # chain simply stops one link earlier.
    parent_id       = Column(Integer, ForeignKey("missions.id", ondelete="SET NULL"),
                             nullable=True, index=True)
    # Optional link to a master-file project (project_links). ALTERed in at startup.
    project_id      = Column(Integer, ForeignKey("projects.id", ondelete="SET NULL"),
                             nullable=True, index=True)

    owner      = relationship("User", foreign_keys=[owner_id])
    created_by = relationship("User", foreign_keys=[created_by_id])
    parent     = relationship("Mission", remote_side=[id], foreign_keys=[parent_id])
    project    = relationship("Project", foreign_keys=[project_id], lazy="selectin")
    updates    = relationship(
        "MissionUpdate",
        cascade="all, delete-orphan",
        order_by="MissionUpdate.created_at",
    )
    due_changes = relationship(
        "MissionDueChange",
        cascade="all, delete-orphan",
        order_by="MissionDueChange.created_at",
    )

    __table_args__ = (Index("ix_missions_status_due", "status", "due_date"),)


class MissionUpdate(Base):
    """Free-text status update on a mission (חדר מבצעים). Append-only log.

    author_id is nullable and author_name is a snapshot on purpose: deleting a
    user must never erase who reported what.
    """
    __tablename__ = "mission_updates"

    id          = Column(Integer, primary_key=True, index=True)
    mission_id  = Column(Integer, ForeignKey("missions.id", ondelete="CASCADE"),
                         nullable=False, index=True)
    text        = Column(Text, nullable=False)
    # None = ordinary status update, "close" = the note written while closing.
    kind        = Column(String(16), nullable=True)
    author_id   = Column(Integer, ForeignKey("users.id"), nullable=True)
    author_name = Column(String(100), nullable=True)
    created_at  = Column(DateTime, default=datetime.utcnow)

    author = relationship("User", foreign_keys=[author_id])


class MissionDueChange(Base):
    """One postponement of a mission's target date (חדר מבצעים). Append-only.

    Written only when an EXISTING target date is moved: setting a first date is
    not a postponement, and the card's "נדחה N פעמים" counter reads len(rows),
    so a first-set row would make that counter lie.

    requested_by / changed_by_name are snapshots for the same reason
    MissionUpdate.author_name is one: deleting a user must never erase who asked
    for a delay. requested_by also holds names that are not users at all — a
    committee, a contractor, a customer — which is most of why dates move.
    """
    __tablename__ = "mission_due_changes"

    id              = Column(Integer, primary_key=True, index=True)
    mission_id      = Column(Integer, ForeignKey("missions.id", ondelete="CASCADE"),
                             nullable=False, index=True)
    old_date        = Column(Date, nullable=True)   # NULL only on a cleared target
    new_date        = Column(Date, nullable=True)   # NULL = the target was removed
    reason          = Column(Text, nullable=True)
    requested_by    = Column(String(120), nullable=True)   # free text or a username
    requested_by_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    changed_by_id   = Column(Integer, ForeignKey("users.id"), nullable=True)
    changed_by_name = Column(String(100), nullable=True)
    created_at      = Column(DateTime, default=datetime.utcnow)


class MissionReportCache(Base):
    """Day-cache for the expensive חדר מבצעים artifacts (XLSX + AI narratives).

    The in-process dicts in missions_report_service die with the container, so a
    Railway redeploy after the 04:10 prewarm used to leave the 🧠 סיכום AI button
    cold — and paying a full board scan + Groq call — for the rest of the day.
    Persisting here makes the cache survive a restart.

    kind: "summary" (focus summary HTML) | "ai_insights" (report narrative) |
          "report" (XLSX bytes).
    """
    __tablename__ = "mission_report_cache"

    id           = Column(Integer, primary_key=True)
    day          = Column(Date, nullable=False)        # Israel-local calendar day
    kind         = Column(String(16), nullable=False)
    text         = Column(Text, nullable=True)
    blob         = Column(LargeBinary, nullable=True)
    filename     = Column(String(255), nullable=True)
    generated_at = Column(String(32), nullable=True)   # display stamp, as built
    created_at   = Column(DateTime, default=datetime.utcnow)

    __table_args__ = (UniqueConstraint("day", "kind", name="uq_mission_report_cache_day_kind"),)


class PatternAIAnalysis(Base):
    """One AI reading of the patterns page (PLAN.md P5), per report date.

    kind: "division" | "sector:<key>" | "project:<identifier>". The numbers in
    it come from the engine; the handling level from insight_triage — the model
    wrote only the prose. A newer report date simply gets new rows.
    """
    __tablename__ = "pattern_ai_analyses"

    id         = Column(Integer, primary_key=True)
    kind       = Column(String(160), nullable=False)
    as_of      = Column(Date, nullable=False)
    payload    = Column(JSON, nullable=False)
    provider   = Column(String(40), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)

    __table_args__ = (UniqueConstraint("kind", "as_of", name="uq_pattern_ai_kind_as_of"),)


class ProjectExecSummary(Base):
    """The master file's "תקציר הנהלה" sheet, as parsed (app/services/exec_summary.py).

    One row per LIVE master upload; the dashboard shows the newest. Its shape
    (how many KPIs, which tables) follows the file, so it is stored as JSON.
    """
    __tablename__ = "project_exec_summaries"

    id          = Column(Integer, primary_key=True)
    sheet_name  = Column(String(120), nullable=False)
    as_of       = Column(Date, nullable=True)          # the date in the sheet name
    source_file = Column(String(300), nullable=True)
    payload     = Column(JSON, nullable=False)
    created_at  = Column(DateTime, default=datetime.utcnow)


class ProjectContractSheet(Base):
    """The master file's "סטטוס התקשרויות קבלנים ותיחורים" sheet, as parsed
    (app/services/contracts_sheet.py). One row per LIVE master upload; the page
    shows the newest. The diary prose is read by rules, so it is stored as JSON."""
    __tablename__ = "project_contract_sheets"

    id          = Column(Integer, primary_key=True)
    sheet_name  = Column(String(120), nullable=False)
    as_of       = Column(Date, nullable=True)          # the sheet's own date
    report_date = Column(Date, nullable=True)          # the master file's report date
    source_file = Column(String(300), nullable=True)
    payload     = Column(JSON, nullable=False)
    created_at  = Column(DateTime, default=datetime.utcnow)


# =============================================================================
# Eval & Self-Repair Loop tables
# =============================================================================

class EvalRun(Base):
    """One pass of the 4-agent eval loop: probe -> judge -> repair -> verify."""
    __tablename__ = "eval_runs"

    id                     = Column(Integer, primary_key=True, index=True)
    started_at             = Column(DateTime, default=datetime.utcnow, index=True)
    finished_at            = Column(DateTime, nullable=True)
    status                 = Column(String(20), default="running")  # running | completed | failed | aborted
    error                  = Column(Text, nullable=True)
    n_probes               = Column(Integer, default=0)
    n_pass                 = Column(Integer, default=0)
    n_partial              = Column(Integer, default=0)
    n_fail                 = Column(Integer, default=0)
    n_proposals_created    = Column(Integer, default=0)
    n_proposals_applied    = Column(Integer, default=0)
    triggered_by_user_id   = Column(Integer, ForeignKey("users.id"), nullable=True)
    config_json            = Column(JSON, nullable=True)   # batch size, seed_failures flag, audit log array
    failed_questions       = Column(JSON, nullable=True)   # [{"question","score"}] for FAIL rows in this run

    triggered_by = relationship("User")


# Only one EvalRun may be 'running' at a time — partial unique index on Postgres.
Index(
    "ix_eval_runs_only_one_running",
    EvalRun.status,
    unique=True,
    postgresql_where=(EvalRun.status == "running"),
)


class RepairProposal(Base):
    """One proposed fix produced by the Repair agent. NOT applied until verifier approves."""
    __tablename__ = "repair_proposals"

    id                  = Column(Integer, primary_key=True, index=True)
    eval_run_id         = Column(Integer, ForeignKey("eval_runs.id"), nullable=True, index=True)
    type                = Column(String(32), nullable=False)
    # type ∈ {add_synonym, add_abbreviation, prompt_patch, stop_word_remove, field_alias}
    patch_json          = Column(JSON, nullable=False)        # the structured change to apply
    rationale           = Column(Text, nullable=True)
    risk                = Column(String(10), default="low")   # low | medium | high
    predicted_log_ids   = Column(JSON, nullable=True)         # list[int] — QueryLog rows the patch should help
    status              = Column(String(20), default="pending", index=True)
    # status ∈ {pending, awaiting_approval, applied, rejected, reverted}
    reject_reason       = Column(Text, nullable=True)
    delta_pass_rate     = Column(Float, nullable=True)        # after - before on failing set
    regression_count    = Column(Integer, nullable=True)      # how many control queries broke
    before_snapshot     = Column(JSON, nullable=True)         # [{q, a, verdict}] for failing set BEFORE
    after_snapshot      = Column(JSON, nullable=True)         # [{q, a, verdict}] for failing set AFTER
    created_at          = Column(DateTime, default=datetime.utcnow, index=True)
    applied_at          = Column(DateTime, nullable=True)
    applied_by_id       = Column(Integer, ForeignKey("users.id"), nullable=True)
    applied_artifact_id = Column(Integer, nullable=True)
    # ↑ id of the row created in the fix-type's target table on apply,
    # used by _unapply_patch for clean rollback.

    eval_run    = relationship("EvalRun")
    applied_by  = relationship("User")


class PromptOverride(Base):
    """Override for one of the canned RAG system prompts. Set active=True to take effect."""
    __tablename__ = "prompt_overrides"

    id                  = Column(Integer, primary_key=True, index=True)
    usage               = Column(String(64), nullable=False, index=True)
    # usage ∈ {rag_specific, rag_list}  (matches knowledge_service prompt slots)
    content             = Column(Text, nullable=False)
    active              = Column(Boolean, default=False)
    created_at          = Column(DateTime, default=datetime.utcnow)
    source_proposal_id  = Column(Integer, ForeignKey("repair_proposals.id"), nullable=True)

    source_proposal = relationship("RepairProposal")


# At most one active PromptOverride per usage.
Index(
    "ix_prompt_overrides_one_active_per_usage",
    PromptOverride.usage,
    unique=True,
    postgresql_where=(PromptOverride.active.is_(True)),
)


class SystemFlag(Base):
    """Single-row toggles read by long-running services. Used for the eval-loop kill switch."""
    __tablename__ = "system_flags"

    key        = Column(String(64), primary_key=True)
    value      = Column(String(255), nullable=True)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class EvalGoldAnswer(Base):
    """Human-approved correct answer for an eval question. Immutable ground truth."""
    __tablename__ = "eval_gold_answers"

    id                   = Column(Integer, primary_key=True)
    question_hash        = Column(String(64), unique=True, nullable=False, index=True)
    question             = Column(Text, nullable=False)
    gold_answer          = Column(Text, nullable=False)
    target_project       = Column(String(255), nullable=True)
    target_field         = Column(String(64),  nullable=True)
    source               = Column(String(32),  default="manual")
    approved_by_user_id  = Column(Integer, ForeignKey("users.id"), nullable=True)
    approved_at          = Column(DateTime, nullable=True)
    created_at           = Column(DateTime, default=datetime.utcnow)
    last_live_verdict    = Column(String(10), nullable=True)   # PASS | FAIL
    last_live_score      = Column(Float, nullable=True)
    last_live_at         = Column(DateTime, nullable=True)

    approved_by = relationship("User")


class ProjectAlias(Base):
    """Free-text project-name -> project_id mapping. Looked up before fuzzy match.

    Created by the repair loop's `project_alias` fix-type, by manual admin entry,
    or by a /ask thumbs-down correction. Multiple aliases may point to the same project.
    """
    __tablename__ = "project_aliases"

    id                = Column(Integer, primary_key=True)
    project_id        = Column(Integer, ForeignKey("projects.id", ondelete="CASCADE"),
                               nullable=False, index=True)
    alias_text        = Column(String(255), nullable=False)
    normalized_alias  = Column(String(255), unique=True, nullable=False, index=True)
    source            = Column(String(32),  nullable=False, default="manual")
    created_by_id     = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at        = Column(DateTime, default=datetime.utcnow)

    project    = relationship("Project")
    created_by = relationship("User")


class IntentOverride(Base):
    """Pin a normalized question to a forced project_tools intent + param.

    Skips LLM intent detection for that exact question. Hash-keyed so no fuzzy
    overlap with other questions is possible.
    """
    __tablename__ = "intent_overrides"

    id                      = Column(Integer, primary_key=True)
    question_pattern_hash   = Column(String(64), unique=True, nullable=False, index=True)
    forced_intent           = Column(String(32), nullable=False)
    forced_param            = Column(String(255), nullable=True)
    source                  = Column(String(32), nullable=False, default="manual")
    created_by_id           = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at              = Column(DateTime, default=datetime.utcnow)


class AnswerFeedback(Base):
    """Per-click feedback row for a /ask answer.

    Written on every thumbs-up/down click. 👍 may trigger auto-gold conversion
    (handled by answer_feedback_service); 👎 may trigger a single-question
    repair cycle. The row records the action regardless of whether the
    follow-up step ran.
    """
    __tablename__ = "answer_feedback"

    id              = Column(Integer, primary_key=True)
    query_log_id    = Column(Integer, ForeignKey("query_logs.id", ondelete="CASCADE"),
                             nullable=False, index=True)
    user_id         = Column(Integer, ForeignKey("users.id"), nullable=True)
    vote            = Column(String(4), nullable=False)  # "up" | "down"
    correction_text = Column(Text, nullable=True)
    gold_id         = Column(Integer, ForeignKey("eval_gold_answers.id"), nullable=True)
    created_at      = Column(DateTime, default=datetime.utcnow, index=True)

    query_log = relationship("QueryLog")
    user      = relationship("User")


class CorrectionPin(Base):
    """Verbatim pinned answer for a normalized question. Highest-priority
    lookup in ask_router — bypasses all LLM calls when hit.
    Pin proposals from the repair loop need human approval before insertion.
    """
    __tablename__ = "correction_pins"

    id                = Column(Integer, primary_key=True)
    question_hash     = Column(String(64), unique=True, nullable=False, index=True)
    pinned_answer     = Column(Text, nullable=False)
    scope_project_id  = Column(Integer, ForeignKey("projects.id", ondelete="SET NULL"),
                               nullable=True)
    expires_at        = Column(DateTime, nullable=True)
    source            = Column(String(32), nullable=False, default="manual")
    created_by_id     = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at        = Column(DateTime, default=datetime.utcnow)

    scope_project = relationship("Project")
    created_by    = relationship("User")


class RouteTrace(Base):
    """Per-answer routing trace. 1:1 with QueryLog (when log_to_db=True).

    Used by the learning-effectiveness dashboard to answer "which rules fire
    most?" and "where does the loop spend its time?" without parsing the
    sources_used JSON on QueryLog.
    """
    __tablename__ = "route_traces"

    id                = Column(Integer, primary_key=True)
    query_log_id      = Column(Integer, ForeignKey("query_logs.id", ondelete="CASCADE"),
                               nullable=False, index=True)
    path              = Column(String(32), nullable=False)   # correction_pin | decision | project_tools | rag
    intent            = Column(String(32), nullable=True)
    param             = Column(String(255), nullable=True)
    applied_rule_ids  = Column(JSON, nullable=True)          # list[str] e.g. ["project_alias:12"]
    ms_total          = Column(Integer, nullable=True)
    ms_llm            = Column(Integer, nullable=True)
    created_at        = Column(DateTime, default=datetime.utcnow, index=True)

    query_log = relationship("QueryLog")


class ReportHistory(Base):
    """Per-user weekly report history. Sections stored as JSON; raw_data snapshot
    enables structured delta computation on next generation."""
    __tablename__ = "report_history"

    id           = Column(Integer, primary_key=True)
    user_id      = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    sections     = Column(JSON, nullable=False)
    # sections keys: prologue | decisions | projects | summary | delta (null on first run)
    raw_data     = Column(JSON, nullable=True)
    # raw_data: structured snapshot used to compute delta for the next report
    generated_at = Column(DateTime, default=datetime.utcnow, index=True)
    triggered_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    sent_via     = Column(String(32), nullable=True)  # "telegram" | "dashboard" | "cron"

    user = relationship("User", foreign_keys=[user_id])


class MemoryNote(Base):
    """Organizational memory note — the second brain's spine table.

    Facts taught by users ("זכור ש..."), extracted from project-snapshot diffs,
    or (future) auto-extracted from messages. Retrieved by ask_router and
    injected into every answer path. `status` is VARCHAR — never a PG enum.
    Canonical retrieval predicate: status='active' AND superseded_by_id IS NULL
    AND (valid_until IS NULL OR valid_until > now()).
    """
    __tablename__ = "memory_notes"

    id               = Column(Integer, primary_key=True, index=True)
    content          = Column(Text, nullable=False)
    embedding        = Column(Vector(384), nullable=True)
    created_by_id    = Column(Integer, ForeignKey("users.id"), nullable=True)
    project_id       = Column(Integer, ForeignKey("projects.id", ondelete="SET NULL"),
                              nullable=True, index=True)
    tags             = Column(JSON, nullable=True)          # e.g. {"field": "manager"} for snapshot diffs
    status           = Column(String(20), nullable=False, default="active",
                              server_default="active", index=True)   # active | pending | rejected
    source           = Column(String(32), nullable=False, default="user_taught",
                              server_default="user_taught")  # user_taught | snapshot_diff | auto_extracted
    superseded_by_id = Column(Integer, ForeignKey("memory_notes.id"), nullable=True)
    valid_until      = Column(DateTime, nullable=True)
    created_at       = Column(DateTime, default=datetime.utcnow, index=True)
    updated_at       = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    created_by    = relationship("User")
    project       = relationship("Project")
    superseded_by = relationship("MemoryNote", remote_side="MemoryNote.id", uselist=False)


class JobRun(Base):
    """Single-run claim rows for background jobs (second brain phase 0 guard).

    A job claims (job_name, run_key) via INSERT ... ON CONFLICT DO NOTHING before
    doing work — a second instance (redeploy overlap, accidental extra process)
    loses the claim and skips. run_key is typically the date for daily jobs.
    """
    __tablename__ = "job_runs"

    id         = Column(Integer, primary_key=True)
    job_name   = Column(String(64), nullable=False)
    run_key    = Column(String(32), nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)

    __table_args__ = (UniqueConstraint("job_name", "run_key"),)


class ReportFingerprint(Base):
    """Last-sent content hash per (user, scheduled report) — see report_gate.

    A daily report is skipped when its content hash equals the last one sent,
    except on the weekly day. New table → create_all builds it; no ALTER needed.
    """
    __tablename__ = "report_fingerprints"

    id          = Column(Integer, primary_key=True)
    user_id     = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    report_kind = Column(String(32), nullable=False)
    fingerprint = Column(String(64), nullable=False)
    sent_at     = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    __table_args__ = (UniqueConstraint("user_id", "report_kind"),)


class ConversationSummary(Base):
    """Rolling per-user conversation summary (second brain, Option D).

    Regenerated nightly from the user's recent messages + query_logs answers;
    injected as conversation context when a fresh session starts, so the bot
    has continuity across days.
    """
    __tablename__ = "conversation_summaries"

    id         = Column(Integer, primary_key=True)
    user_id    = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"),
                        unique=True, nullable=False, index=True)
    summary    = Column(Text, nullable=False)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    user = relationship("User")


class ProjectDossier(Base):
    """Living per-project brief (second brain phase 2).

    Aggregates the project's master-file row, project-linked memory notes, and
    recent snapshot history into one Groq-generated Hebrew brief. Regenerated by
    a drip cron (K per cycle) only when `source_hash` changes — never in bulk,
    to protect the Groq TPD budget. `is_dirty` marks it for the next drip.
    """
    __tablename__ = "project_dossiers"

    id           = Column(Integer, primary_key=True, index=True)
    project_id   = Column(Integer, ForeignKey("projects.id", ondelete="CASCADE"),
                          unique=True, nullable=False, index=True)
    content      = Column(Text, nullable=True)
    source_hash  = Column(String(64), nullable=True)
    is_dirty     = Column(Boolean, nullable=False, default=True, server_default="true", index=True)
    last_error   = Column(Text, nullable=True)
    generated_at = Column(DateTime, nullable=True)
    updated_at   = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    project = relationship("Project")


class ManagerAlias(Base):
    """A name as the weekly master file spells it (מנה"פ column) → the system
    user it is (PLAN.md §4). Confirmed by an admin, never auto-linked: a wrong
    link shows a PM someone else's projects. SET NULL keeps the name known
    when the user is deleted."""
    __tablename__ = "manager_aliases"

    id         = Column(Integer, primary_key=True)
    alias      = Column(String(255), unique=True, nullable=False)
    user_id    = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    user = relationship("User")


class PendingDecision(Base):
    """A decision the user submitted that could not be analyzed at submit time
    (all LLM providers rate-limited / quota-exhausted). Queued here and retried by
    a background worker so nothing the user typed is ever lost. On success the worker
    pushes the AI preview back to the user via Telegram for approval as usual."""
    __tablename__ = "pending_decisions"

    id              = Column(Integer, primary_key=True)
    user_id         = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    telegram_id     = Column(BigInteger, nullable=False, index=True)  # chat to push preview back to
    raw_text        = Column(Text, nullable=False)
    conv_ctx        = Column(JSON, nullable=True)                     # conversation context snapshot
    attempts        = Column(Integer, default=0)
    status          = Column(String(20), default="queued", index=True)  # queued | done | failed
    created_at      = Column(DateTime, default=datetime.utcnow, index=True)
    last_attempt_at = Column(DateTime, nullable=True)
    processed_at    = Column(DateTime, nullable=True)

    user = relationship("User")


# ── Load analysis — assumptions (load_assumptions.py is the only reader/writer) ──
# Keys are the lessons module's codes: project_type (lessons_project_link.TYPE_LABELS),
# station_type (project_visual.STATION_LABELS; "" = every station of that type),
# stage (stage_sectors.STAGE_ORDER / ENERGY_STORAGE).

class LoadDuration(Base):
    """A person's stage duration for one project type (× station type)."""
    __tablename__ = "load_durations"
    __table_args__ = (UniqueConstraint("project_type", "station_type", "stage"),)

    id           = Column(Integer, primary_key=True)
    project_type = Column(String(32), nullable=False)
    station_type = Column(String(32), nullable=False, default="")
    stage        = Column(String(100), nullable=False)
    manual_days  = Column(Integer, nullable=True)
    note         = Column(Text, nullable=True)
    updated_by   = Column(String(255), nullable=True)
    updated_at   = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class LoadResource(Base):
    """A resource a stage needs: a role, a contractor kind or equipment."""
    __tablename__ = "load_resources"

    id         = Column(Integer, primary_key=True)
    name       = Column(String(120), unique=True, nullable=False)
    kind       = Column(String(16), nullable=False, default="internal")   # internal | contractor | equipment
    unit       = Column(String(32), nullable=False, default="אחוז משרה")   # load_assumptions.PERCENT_UNIT
    is_active  = Column(Boolean, nullable=False, default=True)
    created_at = Column(DateTime, default=datetime.utcnow)


class LoadRequirement(Base):
    """How much of one resource one project needs while in one stage."""
    __tablename__ = "load_requirements"
    __table_args__ = (UniqueConstraint("project_type", "station_type", "stage", "resource_id"),)

    id           = Column(Integer, primary_key=True)
    project_type = Column(String(32), nullable=False)
    station_type = Column(String(32), nullable=False, default="")
    stage        = Column(String(100), nullable=False)
    resource_id  = Column(Integer, ForeignKey("load_resources.id", ondelete="CASCADE"), nullable=False, index=True)
    quantity     = Column(Float, nullable=False)
    updated_by   = Column(String(255), nullable=True)
    updated_at   = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class LoadAssumptionChange(Base):
    """Every change to an assumption — so a load curve that moved can be told
    apart from an assumption someone edited (the "versions" of the assumptions)."""
    __tablename__ = "load_assumption_changes"

    id         = Column(Integer, primary_key=True)
    entity     = Column(String(16), nullable=False)        # duration | requirement | resource
    key        = Column(JSON, nullable=False)
    old_value  = Column(JSON, nullable=True)
    new_value  = Column(JSON, nullable=True)
    changed_by = Column(String(255), nullable=True)
    changed_at = Column(DateTime, default=datetime.utcnow, index=True)


class LoadScenario(Base):
    """A saved what-if: changes on top of the baseline of one report date (load_engine)."""
    __tablename__ = "load_scenarios"

    id         = Column(Integer, primary_key=True)
    name       = Column(String(200), nullable=False)
    as_of      = Column(Date, nullable=True)            # the report date the scenario was built on
    changes    = Column(JSON, nullable=False)           # [{identifier, kind: delay|freeze|cancel, months, from}]
    created_by = Column(String(255), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, index=True)
