from __future__ import annotations

import hashlib
import json
import uuid
import tempfile
from contextlib import asynccontextmanager, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

from typing import Literal
from backend import history, reports, analytics, rules, templates
from backend.schemas import TemplatePage, TemplateDetail, TemplateMatch
from backend.schemas import AnalyticsPage, AnalyticsSnapshot
from fastapi import Query, Depends, FastAPI, File, HTTPException, Response, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text
from sqlalchemy.exc import OperationalError, SQLAlchemyError
from sqlalchemy.orm import Session
from pydantic import ValidationError

from backend.cleaning import CleaningError, clean_dataframe, export_cleaned
from backend.config import BASE_DIR, get_settings
from backend.database import Blueprint, BlueprintDetails, Dataset, DatasetAnalysis, QualityRun, RunDetails, get_db, init_db
from backend.storage import canonical_hash, comparison_hash, replace_analysis, run_details, schema_hash
from backend.formats import FORMATS
from backend.llm_service import generate_blueprint
from backend.profiler import ProfileError, profile_dataframe, profile_file
from backend.schemas import (
    ApprovedConfiguration,
    ApprovalEvidence,
    ReaderSpec,
    RuleOrigin,
    RunSummary,
    BlueprintResponse,
    CleaningAction,
    CleaningRequest,
    ColumnDiagnostic,
    ColumnProfile,
    ContextQuestionnaire,
    DatasetUploadResponse,
    DimensionResult,
    HealthResponse,
    QualityReportResponse,
    ScoreInput,
    SelectSheetRequest,
    SheetInfo,
    SuggestedRules,
)
from backend.scoring import SCORING_VERSION, classify_health_status, load_dataset_for_scoring, resolve_validity_checks, run_deterministic_scoring


@asynccontextmanager
async def lifespan(_app: FastAPI):
    """Initialize SQLite tables and upload folder on startup."""
    get_settings().get_upload_dir()
    init_db()
    yield


app = FastAPI(
    title="DataQ",
    version="2.0.0",
    lifespan=lifespan,
)

app.include_router(history.router)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:5173",
        "http://127.0.0.1:5173",
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.exception_handler(SQLAlchemyError)
async def storage_error(_request, exc: SQLAlchemyError):
    if isinstance(exc, OperationalError) and any(word in str(exc.orig).lower() for word in ("locked", "busy")):
        return JSONResponse(status_code=503, content={"detail": "Storage is busy. Try again."})
    return JSONResponse(status_code=500, content={"detail": "Could not save or read local storage. Try again."})


@app.get("/api/health", response_model=HealthResponse)
def health_check() -> HealthResponse:
    """Return backend health and boolean provider configuration status."""
    settings = get_settings()
    return HealthResponse(
        status="ok",
        gemini_configured=settings.is_gemini_configured(),
        gemini_model=settings.GEMINI_MODEL,
        groq_configured=settings.is_groq_configured(),
        groq_model=settings.GROQ_MODEL,
    )


def _extract_profile_snapshot(profile: dict) -> dict:
    return {
        "filename": profile["filename"],
        "sheet_name": profile["sheet_name"],
        "selected_sheet": profile["selected_sheet"],
        "available_sheets": profile["available_sheets"],
        "warnings": profile["warnings"],
        "row_count": profile["row_count"],
        "col_count": profile["col_count"],
        "overall_null_percentage": profile["overall_null_percentage"],
        "columns": profile["columns"],
    }


def _build_upload_response(dataset_id: str, filename: str, profile: dict, analysis: DatasetAnalysis) -> DatasetUploadResponse:
    return DatasetUploadResponse(
        dataset_id=dataset_id,
        filename=filename,
        sheet_name=profile["selected_sheet"],
        selected_sheet=profile["selected_sheet"],
        available_sheets=[SheetInfo.model_validate(s) for s in profile["available_sheets"]],
        warnings=profile["warnings"],
        row_count=profile["row_count"],
        col_count=profile["col_count"],
        overall_null_percentage=profile["overall_null_percentage"],
        columns=[ColumnProfile.model_validate(c) for c in profile["columns"]],
        preview_rows=profile["preview_rows"],
        profile_id=analysis.profile_id, schema_hash=analysis.schema_hash, reader=profile["reader"], analytics_available=True,
    )


@app.post("/api/datasets/upload", response_model=DatasetUploadResponse)
def upload_dataset(
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
) -> DatasetUploadResponse:
    """Upload and profile a supported local dataset and persist its metadata."""
    settings = get_settings()
    filename = Path((file.filename or "upload").replace("\\", "/")).name
    ext = Path(filename).suffix.lower()
    if ext not in FORMATS:
        raise HTTPException(
            status_code=400,
            detail="Unsupported file format. Choose CSV, XLSX, XLS, TXT, JSON, XML or Parquet.",
        )

    dataset_id = str(uuid.uuid4())
    upload_dir = settings.get_upload_dir()
    dest_path = upload_dir / f"{dataset_id}{ext}"
    max_bytes = settings.MAX_UPLOAD_MB * 1024 * 1024

    total_written = 0
    digest = hashlib.sha256()
    try:
        with dest_path.open("wb") as out_file:
            while True:
                chunk = file.file.read(1024 * 1024)
                if not chunk:
                    break
                total_written += len(chunk)
                if total_written > max_bytes:
                    raise HTTPException(
                        status_code=413,
                        detail=f"File exceeds the {settings.MAX_UPLOAD_MB} MB upload limit.",
                    )
                digest.update(chunk)
                out_file.write(chunk)

        if total_written == 0:
            raise HTTPException(status_code=400, detail="Uploaded file is empty.")

        profile = profile_file(dest_path, filename=filename, max_upload_mb=settings.MAX_UPLOAD_MB)
    except HTTPException:
        dest_path.unlink(missing_ok=True)
        raise
    except ProfileError as exc:
        dest_path.unlink(missing_ok=True)
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    except Exception as exc:
        dest_path.unlink(missing_ok=True)
        raise HTTPException(status_code=400, detail="Failed to process file. Check the format and headers.") from exc

    profile_without_preview = _extract_profile_snapshot(profile)

    db_dataset = Dataset(
        id=dataset_id,
        filename=filename,
        file_path=str(dest_path),
        file_sha256=digest.hexdigest(),
        sheet_name=profile["selected_sheet"],
        selected_sheet=profile["selected_sheet"],
        available_sheets_json=json.dumps(profile["available_sheets"]),
        row_count=profile["row_count"],
        col_count=profile["col_count"],
        profile_json=json.dumps(profile_without_preview),
    )
    try:
        db.add(db_dataset)
        db.flush()
        analysis = replace_analysis(db, dataset_id, profile)
        response = _build_upload_response(dataset_id, filename, profile, analysis)
        db.commit()
        return response
    except Exception:
        db.rollback()
        dest_path.unlink(missing_ok=True)
        raise


@contextmanager
def _verified_copy(dataset: Dataset):
    """Parse only the bounded private copy of the bytes that were hashed."""
    with tempfile.TemporaryDirectory(prefix="dataq-read-") as folder:
        path = Path(folder) / Path(dataset.file_path).name
        digest = hashlib.sha256()
        limit = get_settings().MAX_UPLOAD_MB * 1024 * 1024
        size = 0
        try:
            with Path(dataset.file_path).open("rb") as stream, path.open("wb") as copy:
                while chunk := stream.read(1024 * 1024):
                    size += len(chunk)
                    if size > limit:
                        raise HTTPException(413, "File exceeds the upload limit. Upload a smaller file.")
                    digest.update(chunk)
                    copy.write(chunk)
        except OSError as exc:
            raise HTTPException(404, "Uploaded file is missing or unreadable. Upload it again.") from exc
        fingerprint = digest.hexdigest()
        if dataset.file_sha256 and fingerprint != dataset.file_sha256:
            raise HTTPException(409, "The saved file changed. Upload it again before continuing.")
        yield path, fingerprint


def _profile_token(db: Session, dataset_id: str) -> str | None:
    analysis = db.get(DatasetAnalysis, dataset_id)
    return analysis.profile_id if analysis else None


def _lock_profile(db: Session, dataset_id: str, token: str | None, digest: str | None) -> Dataset:
    db.rollback()
    if db.bind.dialect.name == "sqlite":
        try:
            db.execute(text("BEGIN IMMEDIATE"))
        except OperationalError as exc:
            db.rollback()
            raise HTTPException(503, "Storage is busy. Try again.") from exc
    dataset = db.get(Dataset, dataset_id)
    if dataset is None or dataset.file_sha256 != digest or _profile_token(db, dataset_id) != token:
        db.rollback()
        raise HTTPException(409, "The active profile changed. Review the current dataset and try again.")
    return dataset


def _analysis_for(db: Session, dataset: Dataset) -> DatasetAnalysis:
    analysis = db.get(DatasetAnalysis, dataset.id)
    if analysis:
        return analysis
    if not dataset.file_sha256:
        raise HTTPException(409, "This profile predates file verification. Upload the file again.")
    dataset_id, digest = dataset.id, dataset.file_sha256
    previous = json.loads(dataset.profile_json)
    try:
        with _verified_copy(dataset) as (path, _):
            profile = profile_file(path, dataset.filename, get_settings().MAX_UPLOAD_MB, dataset.selected_sheet)
    except ProfileError as exc:
        raise HTTPException(exc.status_code, exc.detail) from exc
    def identity(columns):
        return [(c["name"], c["inferred_type"]) for c in columns]
    if identity(previous["columns"]) != identity(profile["columns"]):
        raise HTTPException(409, "The stored profile no longer matches the source. Reselect the sheet or upload again.")
    _lock_profile(db, dataset_id, None, digest)
    analysis = replace_analysis(db, dataset_id, profile)
    try:
        db.commit()
    except Exception:
        db.rollback()
        raise
    return analysis


def _validate_columns(questionnaire: ContextQuestionnaire, profile: dict) -> None:
    columns = {c["name"] for c in profile["columns"]}
    for col in (questionnaire.primary_key_column, questionnaire.date_column):
        if col is not None and col not in columns:
            raise HTTPException(422, "Select a key and date column from the current worksheet.")


@app.post("/api/datasets/{dataset_id}/select-sheet", response_model=DatasetUploadResponse)
def select_dataset_sheet(
    dataset_id: str,
    payload: SelectSheetRequest,
    db: Session = Depends(get_db),
    expected_profile_id: str | None = None,
) -> DatasetUploadResponse:
    """Re-profile a worksheet of an uploaded workbook and update SQLite."""
    dataset = db.get(Dataset, dataset_id)
    if dataset is None:
        raise HTTPException(status_code=404, detail="Dataset not found.")

    file_path = Path(dataset.file_path)
    if not FORMATS.get(file_path.suffix.lower()) or not FORMATS[file_path.suffix.lower()].workbook:
        raise HTTPException(
            status_code=400,
            detail="Sheet selection is only supported for XLS and XLSX workbooks.",
        )

    token = _profile_token(db, dataset_id)
    digest = dataset.file_sha256
    if expected_profile_id is not None and expected_profile_id != token:
        raise HTTPException(409, "The active profile changed. Review the current dataset.")
    settings = get_settings()
    try:
        with _verified_copy(dataset) as (verified_path, fingerprint):
            profile = profile_file(
                verified_path,
                filename=dataset.filename,
                max_upload_mb=settings.MAX_UPLOAD_MB,
                sheet_name=payload.sheet_name,
                available_sheets=json.loads(dataset.available_sheets_json or "[]") if dataset.file_sha256 else None,
            )
    except ProfileError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc

    profile_without_preview = _extract_profile_snapshot(profile)

    dataset = _lock_profile(db, dataset_id, token, digest)
    dataset.file_sha256 = fingerprint
    dataset.sheet_name = profile["selected_sheet"]
    dataset.selected_sheet = profile["selected_sheet"]
    dataset.available_sheets_json = json.dumps(profile["available_sheets"])
    dataset.row_count = profile["row_count"]
    dataset.col_count = profile["col_count"]
    dataset.profile_json = json.dumps(profile_without_preview)
    analysis = replace_analysis(db, dataset_id, profile)
    response = _build_upload_response(dataset.id, dataset.filename, profile, analysis)
    try:
        db.commit()
    except Exception:
        db.rollback()
        raise
    return response


@app.post("/api/datasets/{dataset_id}/blueprint", response_model=BlueprintResponse)
def create_blueprint(
    dataset_id: str,
    questionnaire: ContextQuestionnaire,
    db: Session = Depends(get_db),
    use_cloud: bool = True,
    expected_profile_id: str | None = None,
) -> BlueprintResponse:
    """Generate a scoring blueprint from metadata-only profile + questionnaire."""
    dataset = db.get(Dataset, dataset_id)
    if dataset is None:
        raise HTTPException(status_code=404, detail="Dataset not found.")

    if not dataset.file_sha256:
        raise HTTPException(409, "This profile predates file verification. Upload the file again.")
    analysis = _analysis_for(db, dataset)
    token, schema, digest = analysis.profile_id, analysis.schema_hash, dataset.file_sha256
    if expected_profile_id is not None and expected_profile_id != token:
        raise HTTPException(409, "The active profile changed. Review the current dataset.")
    profile = json.loads(dataset.profile_json)
    _validate_columns(questionnaire, profile)
    source_sheet = dataset.selected_sheet or dataset.sheet_name
    # Release the read transaction while waiting on a provider.
    db.commit()
    result = generate_blueprint(
        profile=profile, questionnaire=questionnaire, settings=get_settings(), use_cloud=use_cloud
    )
    dataset = _lock_profile(db, dataset_id, token, digest)
    if source_sheet != (dataset.selected_sheet or dataset.sheet_name):
        raise HTTPException(409, "The sheet changed during planning. Review the new context.")

    blueprint_id = str(uuid.uuid4())
    db_blueprint = Blueprint(
        id=blueprint_id,
        dataset_id=dataset_id,
        source_sheet=source_sheet,
        provider_used=result["provider_used"],
        model_used=result["model_used"],
        fallback_triggered=result["fallback_triggered"],
        fallback_reason=result["fallback_reason"],
        questionnaire_json=questionnaire.model_dump_json(),
        weights_json=result["weights"].model_dump_json(),
        rules_json=result["suggested_rules"].model_dump_json(),
        rationale_json=json.dumps(
            {
                "overall_strategy": result["overall_strategy"],
                "dimension_rationales": result["dimension_rationales"].model_dump(),
            }
        ),
    )
    origins = [RuleOrigin(id=rule.id, origin="local" if result["provider_used"] == "default_fallback" else "planner", editable=False)
               for field in SuggestedRules.model_fields for rule in getattr(result["suggested_rules"], field)]
    try:
        db.add(db_blueprint)
        db.flush()
        db.add(BlueprintDetails(blueprint_id=blueprint_id, profile_id=token, schema_hash=schema,
                                origins_json=json.dumps([origin.model_dump() for origin in origins]),
                                revision_hash=canonical_hash("blueprint:1", [schema, SCORING_VERSION,
                                    questionnaire.model_dump(mode="json"), result["weights"].model_dump(mode="json"),
                                    result["suggested_rules"].model_dump(mode="json")])))
        db.commit()
    except Exception:
        db.rollback()
        raise

    return BlueprintResponse(
        blueprint_id=blueprint_id,
        dataset_id=dataset_id,
        provider_used=result["provider_used"],
        model_used=result["model_used"],
        fallback_triggered=result["fallback_triggered"],
        fallback_reason=result["fallback_reason"],
        weights=result["weights"],
        overall_strategy=result["overall_strategy"],
        dimension_rationales=result["dimension_rationales"],
        suggested_rules=result["suggested_rules"],
        profile_id=token, origins=origins,
    )


@app.post("/api/datasets/{dataset_id}/score", response_model=QualityReportResponse)
def score_dataset(
    dataset_id: str,
    payload: ScoreInput,
    db: Session = Depends(get_db),
) -> QualityReportResponse:
    """Run deterministic 6-dimension scoring using the user-confirmed blueprint."""
    dataset = db.get(Dataset, dataset_id)
    if dataset is None:
        raise HTTPException(status_code=404, detail="Dataset not found.")

    blueprint = db.get(Blueprint, payload.blueprint_id)
    if blueprint is None or blueprint.dataset_id != dataset_id:
        raise HTTPException(status_code=404, detail="Blueprint not found for this dataset.")

    target_sheet = dataset.selected_sheet or dataset.sheet_name
    if not dataset.file_sha256 or blueprint.source_sheet != target_sheet:
        raise HTTPException(409, "This blueprint does not match the current sheet. Generate a new blueprint.")
    if payload.questionnaire != ContextQuestionnaire.model_validate_json(blueprint.questionnaire_json):
        raise HTTPException(409, "Context changed. Generate a new blueprint before scoring.")
    # Review permits weight edits and rule switches, never rule replacement.
    approved = SuggestedRules.model_validate_json(blueprint.rules_json)
    for field in SuggestedRules.model_fields:
        original = getattr(approved, field)
        edited = getattr(payload.rules, field)
        if len(original) != len(edited) or any(
            a.model_copy(update={"enabled": b.enabled}) != b for a, b in zip(original, edited)
        ):
            raise HTTPException(422, "The suggested rules changed. Only enable or disable existing rules.")
    profile = json.loads(dataset.profile_json)
    _validate_columns(payload.questionnaire, profile)
    analysis = _analysis_for(db, dataset)
    token, schema, digest = analysis.profile_id, analysis.schema_hash, dataset.file_sha256
    details = db.get(BlueprintDetails, blueprint.id)
    if details and details.parent_blueprint_id:
        rules.unique_checks(payload.rules)
    if details and details.profile_id != token:
        raise HTTPException(409, "This blueprint belongs to an earlier profile. Generate a new blueprint.")
    try:
        reader = ReaderSpec.model_validate_json(analysis.reader_json)
    except ValidationError as exc:
        raise HTTPException(409, "The saved reader is unsupported. Reselect or upload the dataset again.") from exc
    settings = get_settings()
    try:
        with _verified_copy(dataset) as (path, fingerprint):
            df = load_dataset_for_scoring(path, selected_sheet=target_sheet,
                                          max_upload_mb=settings.MAX_UPLOAD_MB, reader=reader)
    except ProfileError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc

    if list(df.columns) != [column["name"] for column in profile["columns"]]:
        raise HTTPException(409, "The source columns no longer match this profile. Upload or reselect the file.")

    raw = analysis.analytics_json
    if not raw or raw == "null":
        raw = analytics.snapshot(df, profile["columns"]).model_dump_json()
    else:
        try:
            saved = AnalyticsSnapshot.model_validate_json(raw)
            if saved.row_count != len(df) or [c.name for c in saved.columns] != list(df.columns):
                raise ValueError()
        except ValueError as exc:
            raise HTTPException(409, "Invalid statistics. Reselect the sheet or upload again.") from exc
    now = datetime.now(timezone.utc)
    config = ApprovedConfiguration(
        **payload.model_dump(),
        selected_sheet=target_sheet,
        filename=dataset.filename,
        file_sha256=fingerprint,
        reference_utc=now.isoformat(),
        scoring_version=SCORING_VERSION,
        warnings=profile.get("warnings", []),
        evidence=ApprovalEvidence(profile_id=token, schema_hash=schema, reader=reader,
                                  parent_blueprint_id=details.parent_blueprint_id if details else None,
                                  template=rules.reference(db, details),
                                  origins=json.loads(details.origins_json) if details else [],
                                  resolved_validity_checks=resolve_validity_checks(profile, payload.rules), approval_hash=""),
    )
    config.evidence.approval_hash = _approval_hash(config)
    score_output = run_deterministic_scoring(
        df=df,
        profile=profile,
        weights=payload.weights,
        rules=payload.rules,
        questionnaire=payload.questionnaire,
        reference_now=now,
    )

    _lock_profile(db, dataset_id, token, digest)
    blueprint = db.get(Blueprint, payload.blueprint_id)
    db.get(DatasetAnalysis, dataset_id).analytics_json = raw
    return _save_run(db, dataset_id, blueprint, config, score_output, now, analytics_json=raw)


def _approval_hash(config: ApprovedConfiguration) -> str:
    value = config.model_dump(mode="json", exclude={"cleaning", "warnings"})
    value["evidence"].pop("approval_hash")
    return canonical_hash("approval:1", value)


def _save_run(
    db: Session, dataset_id: str, blueprint: Blueprint, config: ApprovedConfiguration,
    score_output: dict, now: datetime, *, analytics_json: str, source_columns: list[dict] | None = None,
) -> QualityReportResponse:
    run_id = str(uuid.uuid4())
    db_run = QualityRun(
        id=run_id,
        dataset_id=dataset_id,
        blueprint_id=blueprint.id,
        overall_score=score_output["overall_score"],
        approved_config_json=config.model_dump_json(),
        created_at=now,
        dimension_scores_json=json.dumps([d.model_dump(mode="json") for d in score_output["dimensions"]]),
        column_diagnostics_json=json.dumps([c.model_dump(mode="json") for c in score_output["column_diagnostics"]]),
    )
    try:
        db.add(db_run)
        db.flush()
        summary = run_details(db_run, config.filename)
        if config.evidence and config.evidence.template:
            summary.update(template_id=config.evidence.template.template_id, template_version=config.evidence.template.version)
        summary["analytics_json"] = analytics_json
        summary["health_status"] = score_output["health_status"]
        summary["comparison_hash"] = comparison_hash(config, score_output["dimensions"],
                                                   [column.model_dump() for column in score_output["column_diagnostics"]], source_columns)
        db.add(RunDetails(**summary))
        db.flush()
        response = get_quality_run(dataset_id, run_id, db)
        db.commit()
    except Exception:
        db.rollback()
        raise

    return response


@app.get("/api/datasets/{dataset_id}/runs/{run_id}", response_model=QualityReportResponse)
def get_quality_run(
    dataset_id: str,
    run_id: str,
    db: Session = Depends(get_db),
) -> QualityReportResponse:
    """Retrieve a saved deterministic quality scoring run."""
    run = db.get(QualityRun, run_id)
    if run is None or run.dataset_id != dataset_id:
        raise HTTPException(status_code=404, detail="Quality run not found.")

    blueprint = db.get(Blueprint, run.blueprint_id)
    provider_used = blueprint.provider_used if blueprint else "unknown"
    model_used = blueprint.model_used if blueprint else "unknown"

    try:
        dimensions = [DimensionResult.model_validate(d) for d in json.loads(run.dimension_scores_json)]
        column_diagnostics = [ColumnDiagnostic.model_validate(c) for c in json.loads(run.column_diagnostics_json)]
        config = ApprovedConfiguration.model_validate_json(run.approved_config_json) if run.approved_config_json else None
    except (ValueError, ValidationError) as exc:
        raise HTTPException(409, "Saved run evidence is unreadable. Create a new score.") from exc

    detail = db.get(RunDetails, run_id)
    summary = None
    if detail:
        try:
            summary = RunSummary(
                run_id=run.id, dataset_id=dataset_id, blueprint_id=run.blueprint_id,
                created_at=run.created_at.replace(tzinfo=timezone.utc).isoformat(),
                template=config.evidence.template if config and config.evidence else None,
                kind=detail.kind, filename=detail.filename, sheet=detail.sheet,
                row_count=detail.row_count, col_count=detail.col_count, source_key=detail.source_key,
                schema_hash=detail.schema_hash, comparison_hash=detail.comparison_hash,
                source_run_id=detail.source_run_id, provisional=bool(detail.provisional) if detail.provisional is not None else None,
                overall_score=run.overall_score, health_status=detail.health_status, provider_used=provider_used,
                scoring_version=config.scoring_version if config else None, analytics_available=bool(detail.analytics_json),
                dimensions=json.loads(detail.dimension_summary_json),
            )
        except ValueError:
            # The optional summary can be unreadable while the original evidence remains valid.
            summary = None
    return QualityReportResponse(
        run_id=run.id,
        dataset_id=run.dataset_id,
        blueprint_id=run.blueprint_id,
        overall_score=run.overall_score,
        health_status=summary.health_status if summary else classify_health_status(run.overall_score),
        dimensions=dimensions,
        column_diagnostics=column_diagnostics,
        provider_used=provider_used,
        model_used=model_used,
        created_at=run.created_at.replace(tzinfo=timezone.utc).isoformat(),
        approved_config=config,
        run_summary=summary,
    )


def _prepare_copy(
    db: Session, dataset_id: str, source_run_id: str, actions: list[CleaningAction], *, replay: bool = False,
):
    source = get_quality_run(dataset_id, source_run_id, db)
    config = source.approved_config
    if not config or config.cleaning or config.scoring_version != SCORING_VERSION:
        raise HTTPException(409, "Start from a verified score of the original dataset.")
    dataset = db.get(Dataset, dataset_id)
    if dataset is None:
        raise HTTPException(404, "Dataset not found.")
    if not replay and config.selected_sheet != (dataset.selected_sheet or dataset.sheet_name):
        raise HTTPException(409, "The sheet changed. Score the current worksheet before cleaning.")
    if not dataset.file_sha256 or dataset.file_sha256 != config.file_sha256:
        raise HTTPException(409, "The upload no longer matches the approved score. Upload it again.")
    reader = config.evidence.reader if config.evidence else None
    detail = db.get(RunDetails, source_run_id)
    if config.evidence is None and detail and detail.schema_hash is not None:
        raise HTTPException(409, "The saved approval evidence is missing. Score the dataset again.")
    if config.evidence and _approval_hash(config) != config.evidence.approval_hash:
        raise HTTPException(409, "The saved approval no longer matches its fingerprint. Score the dataset again.")
    if reader is None and Path(dataset.file_path).suffix.lower() not in {".csv", ".xlsx"}:
        raise HTTPException(409, "The saved reader settings are missing. Score the dataset again.")
    if not replay and config.evidence and _profile_token(db, dataset_id) != config.evidence.profile_id:
        raise HTTPException(409, "The active profile changed. Score the current worksheet before cleaning.")
    # A saved download remains bound to the scored sheet even after a later sheet switch.
    profile = {"columns": [col.model_dump() for col in source.column_diagnostics]}
    if config.evidence and (schema_hash(profile["columns"]) != config.evidence.schema_hash
            or resolve_validity_checks(profile, config.rules) != config.evidence.resolved_validity_checks):
        raise HTTPException(409, "The saved schema or validity checks no longer match the approval. Score the dataset again.")
    try:
        with _verified_copy(dataset) as (path, fingerprint):
            if fingerprint != config.file_sha256:
                raise HTTPException(409, "The source bytes no longer match the approved score.")
            df = load_dataset_for_scoring(path, config.selected_sheet, get_settings().MAX_UPLOAD_MB,
                                          reader=reader, legacy_index=reader is None)
        if list(df.columns) != [col.name for col in source.column_diagnostics]:
            raise HTTPException(409, "The columns no longer match this score. Score the dataset again.")
        cleaned, summary = clean_dataframe(df, profile, config, source.run_id, source.overall_score, actions)
    except ProfileError as exc:
        raise HTTPException(exc.status_code, exc.detail) from exc
    except CleaningError as exc:
        raise HTTPException(409 if replay else 422, str(exc)) from exc
    return cleaned, summary, config, profile


@app.post("/api/datasets/{dataset_id}/runs/{run_id}/clean", response_model=QualityReportResponse)
def clean_dataset(
    dataset_id: str, run_id: str, payload: CleaningRequest, db: Session = Depends(get_db),
) -> QualityReportResponse:
    """Save a separate score and the selected recipe, without changing the uploaded bytes."""
    cleaned, summary, config, source_profile = _prepare_copy(db, dataset_id, run_id, payload.actions)
    blueprint = db.get(Blueprint, config.blueprint_id)
    if blueprint is None or blueprint.dataset_id != dataset_id or blueprint.source_sheet != config.selected_sheet:
        raise HTTPException(409, "The original blueprint is unavailable. Generate a new blueprint.")
    profile = profile_dataframe(cleaned, summary.filename, config.selected_sheet)
    result = run_deterministic_scoring(
        cleaned, profile, config.weights, config.rules, config.questionnaire,
        datetime.fromisoformat(config.reference_utc), validity_profile=source_profile,
    )
    raw = analytics.snapshot(cleaned, profile["columns"]).model_dump_json()
    config.cleaning = summary
    config.warnings = list(dict.fromkeys([*config.warnings, *profile["warnings"]]))
    dataset = db.get(Dataset, dataset_id)
    token = config.evidence.profile_id if config.evidence else _profile_token(db, dataset_id)
    _lock_profile(db, dataset_id, token, dataset.file_sha256)
    blueprint = db.get(Blueprint, config.blueprint_id)
    return _save_run(db, dataset_id, blueprint, config, result, datetime.now(timezone.utc), analytics_json=raw, source_columns=source_profile["columns"])


@app.get("/api/datasets/{dataset_id}/runs/{run_id}/download", response_class=Response)
def download_cleaned(dataset_id: str, run_id: str, db: Session = Depends(get_db)) -> Response:
    """Replay a saved cleaning recipe locally and return only the scored table."""
    report = get_quality_run(dataset_id, run_id, db)
    config = report.approved_config
    if not config or not config.cleaning:
        raise HTTPException(409, "Create a cleaned copy before downloading.")
    saved = config.cleaning
    if config.evidence and _approval_hash(config) != config.evidence.approval_hash:
        raise HTTPException(409, "The saved approval no longer matches its fingerprint. Run cleaning again.")
    cleaned, summary, source, _ = _prepare_copy(db, dataset_id, saved.source_run_id, saved.changes, replay=True)
    if summary != saved or config.model_dump(exclude={"cleaning", "warnings"}) != source.model_dump(exclude={"cleaning", "warnings"}):
        raise HTTPException(409, "This copy could not be reproduced. Run cleaning again.")
    content, mime = export_cleaned(cleaned, source.selected_sheet,
                                   cleaned_format=source.evidence.reader.cleaned_format if source.evidence else None)
    return Response(content, media_type=mime, headers={
        "Content-Disposition": f"attachment; filename*=UTF-8''{quote(saved.filename, safe='')}",
        "Cache-Control": "no-store",
        "X-Content-Type-Options": "nosniff",
    })


@app.get("/api/datasets/{dataset_id}/analytics")
def current_statistics(dataset_id: str, profile_id: str, offset: int = Query(0, ge=0),
                       limit: int = Query(16, ge=1, le=64), db: Session = Depends(get_db)) -> AnalyticsPage:
    item = db.get(DatasetAnalysis, dataset_id)
    if not item:
        raise HTTPException(404, "Profile not found.")
    if item.profile_id != profile_id:
        raise HTTPException(409, "The profile changed. Review the active worksheet.")
    return analytics.page(item.analytics_json, offset, limit)


@app.get("/api/datasets/{dataset_id}/runs/{run_id}/analytics")
def saved_statistics(dataset_id: str, run_id: str, offset: int = Query(0, ge=0),
                     limit: int = Query(16, ge=1, le=64), db: Session = Depends(get_db)) -> AnalyticsPage:
    run = db.get(QualityRun, run_id)
    if not run or run.dataset_id != dataset_id:
        raise HTTPException(404, "Run not found.")
    return analytics.page(getattr(db.get(RunDetails, run_id), "analytics_json", None), offset, limit)


def _current(db, dataset_id, token):
    dataset = db.get(Dataset,dataset_id)
    if not dataset:
        raise HTTPException(404, "Dataset not found.")
    return _lock_profile(db,dataset_id,token,dataset.file_sha256)


@app.post("/api/datasets/{dataset_id}/blueprints/{blueprint_id}/revisions")
def revise_blueprint(dataset_id: str, blueprint_id: str, payload: rules.Revision,
                     db: Session = Depends(get_db)) -> BlueprintResponse:
    return rules.revise(db,_current(db,dataset_id,payload.profile_id),blueprint_id,payload)


def _save_template(db,payload,tid=None):
    db.execute(text("BEGIN IMMEDIATE"))
    report = get_quality_run(payload.dataset_id,payload.run_id,db)
    config = report.approved_config
    if config and not config.evidence and report.run_summary and report.run_summary.schema_hash:
        raise HTTPException(409,"Approval evidence is missing. Score again before saving.")
    if config and config.evidence and _approval_hash(config)!=config.evidence.approval_hash:
        raise HTTPException(409,"Approval changed. Score again before saving.")
    return templates.save(db,report,payload,tid)


@app.post("/api/templates")
def create_template(payload: templates.Create,db: Session = Depends(get_db)) -> TemplateDetail:
    return _save_template(db,payload)


@app.post("/api/templates/{template_id}/versions")
def append_template(template_id: str,payload: templates.Append,db: Session = Depends(get_db)) -> TemplateDetail:
    return _save_template(db,payload,template_id)


@app.get("/api/templates")
def list_templates(q: str = Query("",max_length=100), cursor: str | None = None,
                   limit: int = Query(25,ge=1,le=100), db: Session = Depends(get_db)) -> TemplatePage:
    return templates.listing(db,q,cursor,limit)


@app.get("/api/templates/{template_id}/versions")
def template_versions(template_id: str,cursor: str | None = None,limit: int = Query(25,ge=1,le=100),
                      db: Session = Depends(get_db)) -> TemplatePage:
    return templates.listing(db,"",cursor,limit,template_id)


@app.get("/api/templates/{template_id}/versions/{version}")
def template_version(template_id: str,version: int,db: Session = Depends(get_db)) -> TemplateDetail:
    return templates.detail(db,template_id,version)


@app.post("/api/datasets/{dataset_id}/template-match")
def template_match(dataset_id: str,payload: templates.Selection,db: Session = Depends(get_db)) -> TemplateMatch:
    dataset = db.get(Dataset,dataset_id)
    if not dataset:
        raise HTTPException(404,"Dataset not found.")
    if _profile_token(db,dataset_id)!=payload.profile_id:
        raise HTTPException(409,"Profile changed. Review the active worksheet.")
    return templates.match(db,dataset,payload)


@app.post("/api/datasets/{dataset_id}/apply-template")
def apply_template(dataset_id: str,payload: templates.Apply,db: Session = Depends(get_db)) -> BlueprintResponse:
    dataset = _current(db,dataset_id,payload.profile_id)
    _validate_columns(payload.questionnaire,json.loads(dataset.profile_json))
    return templates.apply(db,dataset,payload)


@app.get("/api/datasets/{dataset_id}/runs/{run_id}/report")
def export_report(dataset_id: str,run_id: str,format: Literal["pdf","html","xlsx"],db: Session = Depends(get_db)):
    report = get_quality_run(dataset_id,run_id,db)
    raw = getattr(db.get(RunDetails,run_id),"analytics_json",None)
    db.rollback()
    return reports.download(report,raw,format)


@app.delete("/api/templates/{template_id}")
def delete_template(template_id: str,expected_version: int = Query(ge=1),db: Session = Depends(get_db)):
    db.execute(text("BEGIN IMMEDIATE"))
    return templates.remove(db,template_id,expected_version)


# === Single-Command Demo Mode: Optional Compiled Frontend Static Serving ===
DIST_DIR = BASE_DIR / "frontend" / "dist"
if DIST_DIR.is_dir() and (DIST_DIR / "index.html").is_file():
    assets_dir = DIST_DIR / "assets"
    if assets_dir.is_dir():
        app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="frontend-assets")

    @app.get("/{full_path:path}", include_in_schema=False)
    def serve_spa(full_path: str):
        if full_path == "api" or full_path.startswith("api/"):
            return JSONResponse(status_code=404, content={"detail": "Not found"})
        candidate = (DIST_DIR / full_path).resolve()
        if full_path and candidate.is_file() and candidate.is_relative_to(DIST_DIR.resolve()):
            return FileResponse(str(candidate))
        return FileResponse(str(DIST_DIR / "index.html"))
