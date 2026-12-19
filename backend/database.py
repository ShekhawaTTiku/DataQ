from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Generator

from sqlalchemy import Boolean, CheckConstraint, DateTime, Float, ForeignKey, ForeignKeyConstraint, Integer, String, Text, create_engine, event, text
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker

from backend.config import get_settings


class Base(DeclarativeBase):
    """SQLAlchemy 2.0 declarative base."""


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


class Dataset(Base):
    """Uploaded dataset metadata and automated profile snapshot."""

    __tablename__ = "datasets"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    filename: Mapped[str] = mapped_column(String(255), nullable=False)
    file_path: Mapped[str] = mapped_column(String(500), nullable=False)
    file_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    sheet_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    selected_sheet: Mapped[str | None] = mapped_column(String(255), nullable=True)
    available_sheets_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    row_count: Mapped[int] = mapped_column(Integer, nullable=False)
    col_count: Mapped[int] = mapped_column(Integer, nullable=False)
    profile_json: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utc_now, nullable=False)


class Blueprint(Base):
    """AI-generated (or fallback) scoring blueprint and user questionnaire context."""

    __tablename__ = "blueprints"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    dataset_id: Mapped[str] = mapped_column(String(36), ForeignKey("datasets.id"), nullable=False, index=True)
    provider_used: Mapped[str] = mapped_column(String(32), nullable=False)
    source_sheet: Mapped[str | None] = mapped_column(String(255), nullable=True)
    model_used: Mapped[str] = mapped_column(String(128), nullable=False)
    fallback_triggered: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    fallback_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    questionnaire_json: Mapped[str] = mapped_column(Text, nullable=False)
    weights_json: Mapped[str] = mapped_column(Text, nullable=False)
    rules_json: Mapped[str] = mapped_column(Text, nullable=False)
    rationale_json: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utc_now, nullable=False)


class QualityRun(Base):
    """Deterministic quality evaluation run linked to a dataset and blueprint."""

    __tablename__ = "quality_runs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    dataset_id: Mapped[str] = mapped_column(String(36), ForeignKey("datasets.id"), nullable=False, index=True)
    blueprint_id: Mapped[str] = mapped_column(String(36), ForeignKey("blueprints.id"), nullable=False, index=True)
    overall_score: Mapped[float] = mapped_column(Float, nullable=False)
    dimension_scores_json: Mapped[str] = mapped_column(Text, nullable=False)
    column_diagnostics_json: Mapped[str] = mapped_column(Text, nullable=False)
    approved_config_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utc_now, nullable=False)


class DatasetAnalysis(Base):
    __tablename__ = "dataset_analysis"
    dataset_id: Mapped[str] = mapped_column(Text, ForeignKey("datasets.id"), primary_key=True)
    profile_id: Mapped[str] = mapped_column(Text, unique=True)
    schema_hash: Mapped[str] = mapped_column(Text)
    reader_json: Mapped[str] = mapped_column(Text)
    analytics_json: Mapped[str] = mapped_column(Text, default="null")


class BlueprintTemplate(Base):
    __tablename__ = "blueprint_templates"
    id: Mapped[str] = mapped_column(Text, primary_key=True)
    name: Mapped[str] = mapped_column(Text)
    name_key: Mapped[str] = mapped_column(Text, unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utc_now)


class BlueprintTemplateVersion(Base):
    __tablename__ = "blueprint_template_versions"
    __table_args__ = (CheckConstraint("version >= 1"),)
    template_id: Mapped[str] = mapped_column(Text, ForeignKey("blueprint_templates.id"), primary_key=True)
    version: Mapped[int] = mapped_column(Integer, primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utc_now)
    context_json: Mapped[str] = mapped_column(Text)
    weights_json: Mapped[str] = mapped_column(Text)
    rules_json: Mapped[str] = mapped_column(Text)
    origins_json: Mapped[str] = mapped_column(Text)
    columns_json: Mapped[str] = mapped_column(Text)
    schema_hash: Mapped[str] = mapped_column(Text)
    scoring_version: Mapped[str] = mapped_column(Text)
    content_hash: Mapped[str] = mapped_column(Text)


class BlueprintDetails(Base):
    __tablename__ = "blueprint_details"
    __table_args__ = (
        ForeignKeyConstraint(["template_id", "template_version"], ["blueprint_template_versions.template_id", "blueprint_template_versions.version"]),
        CheckConstraint("(template_id IS NULL) = (template_version IS NULL)"),
    )
    blueprint_id: Mapped[str] = mapped_column(Text, ForeignKey("blueprints.id"), primary_key=True)
    profile_id: Mapped[str] = mapped_column(Text)
    schema_hash: Mapped[str] = mapped_column(Text)
    parent_blueprint_id: Mapped[str | None] = mapped_column(Text, ForeignKey("blueprints.id"))
    template_id: Mapped[str | None] = mapped_column(Text)
    template_version: Mapped[int | None] = mapped_column(Integer)
    origins_json: Mapped[str] = mapped_column(Text)
    revision_hash: Mapped[str] = mapped_column(Text)


class RunDetails(Base):
    __tablename__ = "run_details"
    __table_args__ = (
        CheckConstraint("kind IN ('original','cleaned','legacy')"),
        ForeignKeyConstraint(["template_id", "template_version"], ["blueprint_template_versions.template_id", "blueprint_template_versions.version"]),
        CheckConstraint("(template_id IS NULL) = (template_version IS NULL)"),
    )
    run_id: Mapped[str] = mapped_column(Text, ForeignKey("quality_runs.id"), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    kind: Mapped[str] = mapped_column(Text)
    filename: Mapped[str | None] = mapped_column(Text)
    sheet: Mapped[str | None] = mapped_column(Text)
    row_count: Mapped[int | None] = mapped_column(Integer)
    col_count: Mapped[int | None] = mapped_column(Integer)
    source_key: Mapped[str | None] = mapped_column(Text)
    schema_hash: Mapped[str | None] = mapped_column(Text)
    comparison_hash: Mapped[str | None] = mapped_column(Text)
    template_id: Mapped[str | None] = mapped_column(Text)
    template_version: Mapped[int | None] = mapped_column(Integer)
    source_run_id: Mapped[str | None] = mapped_column(Text)
    provisional: Mapped[int | None] = mapped_column(Integer)
    health_status: Mapped[str] = mapped_column(Text)
    dimension_summary_json: Mapped[str] = mapped_column(Text)
    analytics_json: Mapped[str | None] = mapped_column(Text)


_settings = get_settings()
_db_url = _settings.get_database_url()
_connect_args = {"check_same_thread": False} if _db_url.startswith("sqlite") else {}

engine = create_engine(_db_url, connect_args=_connect_args, future=True)
if engine.dialect.name == "sqlite":
    @event.listens_for(engine, "connect")
    def _enable_foreign_keys(connection, _record):
        connection.execute("PRAGMA foreign_keys = ON")

SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine, class_=Session)


def init_db() -> None:
    """Create database tables and run idempotent SQLite column migrations."""
    Base.metadata.create_all(bind=engine)
    if engine.dialect.name == "sqlite":
        with engine.begin() as conn:
            # Only these static identifiers can enter the migration SQL.
            additions = {
                "datasets": {"selected_sheet": "VARCHAR(255)", "available_sheets_json": "TEXT",
                             "file_sha256": "VARCHAR(64)"},
                "blueprints": {"source_sheet": "VARCHAR(255)"},
                "quality_runs": {"approved_config_json": "TEXT"},
            }
            for table, columns in additions.items():
                existing = {r[1] for r in conn.execute(text(f"PRAGMA table_info({table})"))}
                for column, sql_type in columns.items():
                    if column not in existing:
                        conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {column} {sql_type}"))
            conn.execute(
                text(
                    "UPDATE datasets SET selected_sheet = sheet_name "
                    "WHERE selected_sheet IS NULL AND sheet_name IS NOT NULL"
                )
            )
            for table, columns in (
                ("run_details", "created_at,run_id"),
                ("run_details", "kind,created_at,run_id"),
                ("run_details", "source_key,kind,created_at,run_id"),
                ("run_details", "schema_hash,kind,created_at,run_id"),
                ("run_details", "template_id,template_version,kind,created_at,run_id"),
                ("quality_runs", "dataset_id,created_at,id"),
            ):
                name = "ix_" + table + "_" + columns.replace(",", "_")
                conn.execute(text(f"CREATE INDEX IF NOT EXISTS {name} ON {table} ({columns})"))
            conn.execute(text("CREATE UNIQUE INDEX IF NOT EXISTS ix_revision_retry ON "
                              "blueprint_details(parent_blueprint_id, revision_hash) WHERE parent_blueprint_id IS NOT NULL"))
        from backend.storage import backfill_runs
        backfill_runs(engine)


def get_db() -> Generator[Session, None, None]:
    """Yield a SQLAlchemy session for FastAPI dependency injection."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
