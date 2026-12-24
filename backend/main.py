from __future__ import annotations

import hashlib
import hmac
import json
import uuid
import tempfile
from contextlib import asynccontextmanager, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

from typing import Literal
from backend import history, ollama_demo, reports, analytics, rules, templates
from backend.schemas import TemplatePage, TemplateDetail, TemplateMatch
from backend.schemas import AnalyticsPage, AnalyticsSnapshot
from fastapi import Query, Depends, FastAPI, File, HTTPException, Request, Response, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.exceptions import RequestValidationError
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
    OfflineReview,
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
        return JSONResponse(status_code=503, content={"detail": "Storage is busy. Try again.", "code": "storage_busy"})
    return JSONResponse(status_code=500, content={"detail": "Could not save or read local storage. Try again.", "code": "storage_error"})


@app.exception_handler(RequestValidationError)
async def validation_error_handler(request: Request, exc: RequestValidationError):
    path = request.url.path
    if path.startswith("/api/datasets/") and any(
        suffix in path for suffix in ("/blueprint", "/preview", "/revisions", "/score")
    ):
        return JSONResponse(
            status_code=422,
            content={
                "detail": "Invalid request parameters or body. Review your inputs and try again.",
                "code": "invalid_request",
            },
        )
    from fastapi.exception_handlers import request_validation_exception_handler
    return await request_validation_exception_handler(request, exc)


@app.exception_handler(ollama_demo.OfflineDemoError)
async def offline_demo_error(_request: Request, exc: ollama_demo.OfflineDemoError):
    return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail, "code": exc.code})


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
        offline_ai_enabled=bool(settings.OFFLINE_AI_ENABLED),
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


def _create_blueprint_offline(
    dataset_id: str,
    questionnaire: ContextQuestionnaire,
    expected_profile_id: str,
    db: Session,
) -> BlueprintResponse:
    settings = get_settings()
    if not settings.OFFLINE_AI_ENABLED:
        raise ollama_demo.OfflineDemoError(
            409,
            "offline_disabled",
            "Offline AI planning is disabled on this server. Enable OFFLINE_AI_ENABLED or choose the local baseline.",
        )

    dataset = db.get(Dataset, dataset_id)
    if dataset is None:
        raise HTTPException(status_code=404, detail="Dataset not found.")
    if not dataset.file_sha256:
        raise ollama_demo.OfflineDemoError(
            409,
            "stale_source",
            "This profile predates file verification. Upload the file again.",
        )

    existing_analysis = db.get(DatasetAnalysis, dataset_id)
    if existing_analysis is None or existing_analysis.profile_id != expected_profile_id:
        raise ollama_demo.OfflineDemoError(
            409,
            "stale_profile",
            "The active profile changed. Review the current dataset and try again.",
        )

    analysis = existing_analysis
    token, schema, digest = analysis.profile_id, analysis.schema_hash, dataset.file_sha256
    try:
        reader = ReaderSpec.model_validate_json(analysis.reader_json)
    except ValidationError:
        raise ollama_demo.OfflineDemoError(
            409,
            "stale_profile",
            "The saved reader is unsupported. Reselect or upload the dataset again.",
        ) from None

    profile_json = dataset.profile_json
    profile = ollama_demo.validate_profile_shape(profile_json)
    try:
        _validate_columns(questionnaire, profile)
    except HTTPException:
        raise ollama_demo.OfflineDemoError(
            422,
            "invalid_request",
            "Select a key and date column from the current worksheet.",
        ) from None

    target_sheet = dataset.selected_sheet or dataset.sheet_name
    filename = dataset.filename
    raw_analytics_json = analysis.analytics_json
    reader_json = analysis.reader_json
    file_path = dataset.file_path
    max_upload_mb = settings.MAX_UPLOAD_MB

    # Release all transactions and pooled DB connections before file loading and Ollama I/O.
    db.commit()
    db.close()

    snapshot_dataset = Dataset(
        id=dataset_id,
        filename=filename,
        file_path=file_path,
        file_sha256=digest,
        selected_sheet=target_sheet,
        sheet_name=target_sheet,
    )
    try:
        with _verified_copy(snapshot_dataset) as (path, verified_sha256):
            if verified_sha256 != digest:
                raise ollama_demo.OfflineDemoError(
                    409,
                    "stale_source",
                    "The saved file changed. Upload it again before continuing.",
                )
            df = load_dataset_for_scoring(
                path,
                selected_sheet=target_sheet,
                max_upload_mb=max_upload_mb,
                reader=reader,
            )
    except ollama_demo.OfflineDemoError:
        raise
    except HTTPException as exc:
        code = "stale_source" if exc.status_code == 409 else "source_unavailable"
        msg = (
            "The saved file changed. Upload it again before continuing."
            if exc.status_code == 409
            else "Uploaded file is missing, oversized, or unreadable. Upload it again."
        )
        raise ollama_demo.OfflineDemoError(exc.status_code, code, msg) from None
    except ProfileError:
        raise ollama_demo.OfflineDemoError(
            422,
            "invalid_profile",
            "Could not load the selected worksheet for Offline AI planning.",
        ) from None

    profile, ordered_columns, analytics_snap = ollama_demo.validate_profile_matches_frame(
        profile_json,
        df,
        filename=filename,
        expected_schema_hash=schema,
        expected_sheet=target_sheet,
        reader=reader,
        raw_analytics_json=raw_analytics_json,
    )
    # Check allowed metadata and questionnaire answers for sensitive patterns before any provider traffic.
    ollama_demo.check_no_sensitive_metadata(profile, questionnaire)
    source_binding = ollama_demo.compute_source_binding(
        dataset_id=dataset_id,
        file_sha256=digest,
        selected_sheet=target_sheet,
        reader=reader,
        profile_id=token,
        schema_hash=schema,
        profile=profile,
        analytics_snap=analytics_snap,
    )
    draft = ollama_demo.run_offline_planning(
        df,
        profile,
        questionnaire,
        analytics=analytics_snap,
    )

    # Reacquire fresh DB state with BEGIN IMMEDIATE and re-verify source bytes, sheet, reader and profile (guards races and A-B-A).
    try:
        fresh_dataset = _lock_profile(db, dataset_id, token, digest)
    except HTTPException as exc:
        code = "storage_busy" if exc.status_code == 503 else "stale_profile"
        msg = (
            "Storage is busy. Try again."
            if exc.status_code == 503
            else "The active profile changed during planning. Review the current dataset and try again."
        )
        raise ollama_demo.OfflineDemoError(exc.status_code, code, msg) from None

    fresh_analysis = db.get(DatasetAnalysis, dataset_id)
    fresh_sheet = fresh_dataset.selected_sheet or fresh_dataset.sheet_name
    if (
        fresh_analysis is None
        or fresh_analysis.profile_id != token
        or fresh_analysis.schema_hash != schema
        or fresh_analysis.reader_json != reader_json
        or fresh_analysis.analytics_json != raw_analytics_json
        or fresh_sheet != target_sheet
        or fresh_dataset.profile_json != profile_json
        or fresh_dataset.file_path != file_path
    ):
        db.rollback()
        raise ollama_demo.OfflineDemoError(
            409,
            "stale_profile",
            "The dataset profile changed during planning. Review the current worksheet and try again.",
        )

    try:
        with _verified_copy(fresh_dataset) as (_post_path, post_sha256):
            if post_sha256 != digest:
                raise ollama_demo.OfflineDemoError(
                    409,
                    "stale_source",
                    "The source file changed during planning. Upload it again before continuing.",
                )
    except ollama_demo.OfflineDemoError:
        db.rollback()
        raise
    except HTTPException as exc:
        db.rollback()
        raise ollama_demo.OfflineDemoError(
            exc.status_code,
            "stale_source" if exc.status_code == 409 else "source_unavailable",
            "The source file changed or became unreadable during planning.",
        ) from None

    blueprint_id = str(uuid.uuid4())
    origins = [
        RuleOrigin(id=rule.id, origin="planner", editable=False)
        for field in SuggestedRules.model_fields
        for rule in getattr(draft.suggested_rules, field)
    ]
    offline_meta, review = ollama_demo.build_meta_and_initial_review(
        df,
        profile,
        draft,
        dataset_id=dataset_id,
        file_sha256=digest,
        selected_sheet=target_sheet,
        reader=reader,
        profile_id=token,
        schema_hash=schema,
        source_binding=source_binding,
        ordered_columns=ordered_columns,
        blueprint_id=blueprint_id,
        origins=origins,
        questionnaire=questionnaire,
    )
    db_blueprint = Blueprint(
        id=blueprint_id,
        dataset_id=dataset_id,
        source_sheet=target_sheet,
        provider_used="ollama",
        model_used=draft.provenance.model_name,
        fallback_triggered=False,
        fallback_reason=None,
        questionnaire_json=questionnaire.model_dump_json(),
        weights_json=draft.weights.model_dump_json(),
        rules_json=draft.suggested_rules.model_dump_json(),
        rationale_json=json.dumps(
            {
                "overall_strategy": draft.overall_strategy,
                "dimension_rationales": draft.dimension_rationales.model_dump(),
                "offline_meta": offline_meta,
            }
        ),
    )
    try:
        db.add(db_blueprint)
        db.flush()
        db.add(
            BlueprintDetails(
                blueprint_id=blueprint_id,
                profile_id=token,
                schema_hash=schema,
                origins_json=json.dumps([origin.model_dump() for origin in origins]),
                revision_hash=canonical_hash(
                    "blueprint:1",
                    [
                        schema,
                        SCORING_VERSION,
                        questionnaire.model_dump(mode="json"),
                        draft.weights.model_dump(mode="json"),
                        draft.suggested_rules.model_dump(mode="json"),
                    ],
                ),
            )
        )
        db.commit()
    except OperationalError as exc:
        db.rollback()
        if any(word in str(exc.orig).lower() for word in ("locked", "busy")):
            raise ollama_demo.OfflineDemoError(503, "storage_busy", "Storage is busy. Try again.") from None
        raise ollama_demo.OfflineDemoError(
            500, "storage_error", "Could not save or read local storage. Try again."
        ) from None
    except Exception:
        db.rollback()
        raise ollama_demo.OfflineDemoError(
            500, "storage_error", "Could not save or read local storage. Try again."
        ) from None

    return BlueprintResponse(
        blueprint_id=blueprint_id,
        dataset_id=dataset_id,
        provider_used="ollama",
        model_used=draft.provenance.model_name,
        fallback_triggered=False,
        fallback_reason=None,
        weights=draft.weights,
        overall_strategy=draft.overall_strategy,
        dimension_rationales=draft.dimension_rationales,
        suggested_rules=draft.suggested_rules,
        profile_id=token,
        origins=origins,
        offline_review=review,
    )


def _create_blueprint_legacy(
    dataset_id: str,
    questionnaire: ContextQuestionnaire,
    use_cloud: bool,
    expected_profile_id: str | None,
    db: Session,
) -> BlueprintResponse:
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


def create_blueprint(
    dataset_id: str,
    questionnaire: ContextQuestionnaire,
    db: Session = Depends(get_db),
    use_cloud: bool = True,
    expected_profile_id: str | None = None,
) -> BlueprintResponse:
    """Synchronous legacy planning entry point preserved for direct Python callers."""
    return _create_blueprint_legacy(dataset_id, questionnaire, use_cloud, expected_profile_id, db)


@app.post(
    "/api/datasets/{dataset_id}/blueprint",
    response_model=BlueprintResponse,
    openapi_extra=ollama_demo.json_body_openapi(ContextQuestionnaire),
)
async def create_blueprint_endpoint(
    dataset_id: str,
    request: Request,
    use_cloud: bool = True,
    expected_profile_id: str | None = None,
    mode: Literal["offline"] | None = None,
    db: Session = Depends(get_db),
) -> BlueprintResponse:
    """Generate a scoring blueprint from metadata-only profile + questionnaire."""
    del use_cloud, expected_profile_id, mode
    parsed_mode, parsed_cloud, parsed_profile_id = ollama_demo.parse_blueprint_query(request)
    body_bytes = await request.body()
    questionnaire = ollama_demo.parse_context_questionnaire(body_bytes)
    if parsed_mode == "offline":
        assert parsed_profile_id is not None
        return await run_in_threadpool(
            _create_blueprint_offline,
            dataset_id,
            questionnaire,
            parsed_profile_id,
            db,
        )
    return await run_in_threadpool(
        _create_blueprint_legacy,
        dataset_id,
        questionnaire,
        parsed_cloud,
        parsed_profile_id,
        db,
    )


def _validate_rules_unchanged(approved: SuggestedRules, edited: SuggestedRules) -> None:
    """Review permits weight edits and rule switches, never rule replacement."""
    for field in SuggestedRules.model_fields:
        original = getattr(approved, field)
        candidate = getattr(edited, field)
        if len(original) != len(candidate) or any(
            a.model_copy(update={"enabled": b.enabled}) != b for a, b in zip(original, candidate)
        ):
            raise HTTPException(422, "The suggested rules changed. Only enable or disable existing rules.")


def _preview_offline_blueprint_sync(
    dataset_id: str,
    blueprint_id: str,
    payload: ScoreInput,
    raw_payload: dict,
    db: Session,
) -> OfflineReview:
    dataset = db.get(Dataset, dataset_id)
    if dataset is None:
        raise HTTPException(status_code=404, detail="Dataset not found.")
    blueprint = db.get(Blueprint, blueprint_id)
    if blueprint is None or blueprint.dataset_id != dataset_id:
        raise HTTPException(status_code=404, detail="Blueprint not found for this dataset.")
    if not ollama_demo.inspect_blueprint_offline_state(blueprint):
        raise ollama_demo.OfflineDemoError(
            409,
            "preview_unavailable",
            "Offline review preview is only available for Offline AI drafts.",
        )
    ollama_demo.require_explicit_bool_switches(raw_payload)
    if payload.blueprint_id != blueprint_id:
        raise ollama_demo.OfflineDemoError(
            422,
            "invalid_request",
            "Blueprint ID in request body does not match URL.",
        )
    target_sheet = dataset.selected_sheet or dataset.sheet_name
    if not dataset.file_sha256 or blueprint.source_sheet != target_sheet:
        raise ollama_demo.OfflineDemoError(
            409,
            "stale_profile",
            "This blueprint does not match the current sheet. Generate a new blueprint.",
        )
    if payload.questionnaire != ContextQuestionnaire.model_validate_json(blueprint.questionnaire_json):
        raise ollama_demo.OfflineDemoError(
            409,
            "stale_context",
            "Context changed. Generate a new blueprint before previewing.",
        )
    approved = SuggestedRules.model_validate_json(blueprint.rules_json)
    try:
        _validate_rules_unchanged(approved, payload.rules)
    except HTTPException:
        raise ollama_demo.OfflineDemoError(
            422,
            "rules_changed",
            "The suggested rules changed. Only enable or disable existing rules.",
        ) from None

    analysis = db.get(DatasetAnalysis, dataset_id)
    details = db.get(BlueprintDetails, blueprint.id)
    if (
        analysis is None
        or details is None
        or details.profile_id != analysis.profile_id
        or details.schema_hash != analysis.schema_hash
    ):
        raise ollama_demo.OfflineDemoError(
            409,
            "stale_profile",
            "This blueprint belongs to an earlier profile. Generate a new blueprint.",
        )
    if details.parent_blueprint_id:
        try:
            rules.unique_checks(payload.rules)
        except HTTPException:
            raise ollama_demo.OfflineDemoError(
                422,
                "duplicate_rules",
                "Duplicate enabled checks. Disable one before continuing.",
            ) from None
    try:
        reader = ReaderSpec.model_validate_json(analysis.reader_json)
    except ValidationError:
        raise ollama_demo.OfflineDemoError(
            409,
            "stale_profile",
            "The saved reader is unsupported. Reselect or upload the dataset again.",
        ) from None

    meta = ollama_demo.verify_offline_lineage(db, dataset_id, blueprint, details)
    token, schema, digest = analysis.profile_id, analysis.schema_hash, dataset.file_sha256
    parent_blueprint_id = details.parent_blueprint_id
    origins = [RuleOrigin.model_validate(item) for item in json.loads(details.origins_json)]
    filename = dataset.filename
    file_path = dataset.file_path
    profile_json = dataset.profile_json
    raw_analytics_json = analysis.analytics_json
    max_upload_mb = get_settings().MAX_UPLOAD_MB

    # Preview is strictly read-only: release DB session before reading source bytes.
    db.rollback()
    db.close()

    snapshot_dataset = Dataset(
        id=dataset_id,
        filename=filename,
        file_path=file_path,
        file_sha256=digest,
        selected_sheet=target_sheet,
        sheet_name=target_sheet,
    )
    try:
        with _verified_copy(snapshot_dataset) as (path, fingerprint):
            if fingerprint != digest:
                raise ollama_demo.OfflineDemoError(
                    409, "stale_source", "The saved file changed. Upload it again before continuing."
                )
            df = load_dataset_for_scoring(
                path,
                selected_sheet=target_sheet,
                max_upload_mb=max_upload_mb,
                reader=reader,
            )
    except ollama_demo.OfflineDemoError:
        raise
    except HTTPException as exc:
        raise ollama_demo.OfflineDemoError(
            exc.status_code,
            "stale_source" if exc.status_code == 409 else "source_unavailable",
            "The source file changed or is unavailable. Upload it again before continuing.",
        ) from None
    except ProfileError:
        raise ollama_demo.OfflineDemoError(
            422, "invalid_profile", "Could not read the current worksheet for preview."
        ) from None

    profile, ordered_columns, analytics_snap = ollama_demo.validate_profile_matches_frame(
        profile_json,
        df,
        filename=filename,
        expected_schema_hash=schema,
        expected_sheet=target_sheet,
        reader=reader,
        raw_analytics_json=raw_analytics_json,
    )
    try:
        _validate_columns(payload.questionnaire, profile)
    except HTTPException:
        raise ollama_demo.OfflineDemoError(
            422,
            "invalid_request",
            "Select a key and date column from the current worksheet.",
        ) from None
    source_binding = ollama_demo.compute_source_binding(
        dataset_id=dataset_id,
        file_sha256=fingerprint,
        selected_sheet=target_sheet,
        reader=reader,
        profile_id=token,
        schema_hash=schema,
        profile=profile,
        analytics_snap=analytics_snap,
    )
    review, _ver = ollama_demo.build_review_from_meta(
        df,
        profile,
        meta=meta,
        dataset_id=dataset_id,
        file_sha256=fingerprint,
        selected_sheet=target_sheet,
        reader=reader,
        profile_id=token,
        schema_hash=schema,
        source_binding=source_binding,
        ordered_columns=ordered_columns,
        blueprint_id=blueprint_id,
        parent_blueprint_id=parent_blueprint_id,
        origins=origins,
        questionnaire=payload.questionnaire,
        current_weights=payload.weights,
        current_rules=payload.rules,
    )
    return review


@app.post(
    "/api/datasets/{dataset_id}/blueprints/{blueprint_id}/preview",
    response_model=OfflineReview,
    openapi_extra=ollama_demo.json_body_openapi(ScoreInput),
)
async def preview_offline_blueprint(
    dataset_id: str,
    blueprint_id: str,
    request: Request,
    db: Session = Depends(get_db),
) -> OfflineReview:
    """Re-verify an offline draft against the current analyst selection without scoring or writes."""
    if request.query_params.multi_items():
        raise ollama_demo.OfflineDemoError(
            422, "invalid_request", "Unsupported query parameters on preview request."
        )
    payload, raw_payload = ollama_demo.parse_score_input_raw(await request.body())
    return await run_in_threadpool(
        _preview_offline_blueprint_sync, dataset_id, blueprint_id, payload, raw_payload, db
    )


def _score_dataset_sync(
    dataset_id: str,
    payload: ScoreInput,
    raw_payload: dict,
    review_header_values: list[str],
    db: Session,
) -> QualityReportResponse:
    """Run deterministic 6-dimension scoring using the user-confirmed blueprint."""
    dataset = db.get(Dataset, dataset_id)
    if dataset is None:
        raise HTTPException(status_code=404, detail="Dataset not found.")

    blueprint = db.get(Blueprint, payload.blueprint_id)
    if blueprint is None or blueprint.dataset_id != dataset_id:
        raise HTTPException(status_code=404, detail="Blueprint not found for this dataset.")

    is_offline = ollama_demo.inspect_blueprint_offline_state(blueprint)
    if is_offline:
        ollama_demo.require_explicit_bool_switches(raw_payload)
    target_sheet = dataset.selected_sheet or dataset.sheet_name
    if not dataset.file_sha256 or blueprint.source_sheet != target_sheet:
        raise HTTPException(409, "This blueprint does not match the current sheet. Generate a new blueprint.")
    if payload.questionnaire != ContextQuestionnaire.model_validate_json(blueprint.questionnaire_json):
        raise HTTPException(409, "Context changed. Generate a new blueprint before scoring.")
    approved = SuggestedRules.model_validate_json(blueprint.rules_json)
    _validate_rules_unchanged(approved, payload.rules)
    profile_json = dataset.profile_json
    if is_offline:
        profile = ollama_demo.validate_profile_shape(profile_json)
    else:
        try:
            profile = json.loads(profile_json)
        except (ValueError, TypeError) as exc:
            raise HTTPException(409, "The stored profile is unreadable. Upload or reselect the file.") from exc
    _validate_columns(payload.questionnaire, profile)
    analysis = db.get(DatasetAnalysis, dataset_id) if is_offline else _analysis_for(db, dataset)
    if analysis is None:
        raise ollama_demo.OfflineDemoError(
            409, "stale_profile", "This blueprint belongs to an earlier profile. Generate a new blueprint."
        )
    token, schema, digest = analysis.profile_id, analysis.schema_hash, dataset.file_sha256
    reader_json = analysis.reader_json
    raw_analytics_json = analysis.analytics_json
    details = db.get(BlueprintDetails, blueprint.id)
    if details and details.parent_blueprint_id:
        rules.unique_checks(payload.rules)
    if details and details.profile_id != token:
        raise HTTPException(409, "This blueprint belongs to an earlier profile. Generate a new blueprint.")
    try:
        reader = ReaderSpec.model_validate_json(reader_json)
    except ValidationError as exc:
        raise HTTPException(409, "The saved reader is unsupported. Reselect or upload the dataset again.") from exc

    offline_header: str | None = None
    offline_meta: dict | None = None
    origins: list[RuleOrigin] = [RuleOrigin.model_validate(item) for item in json.loads(details.origins_json)] if details else []
    if is_offline:
        offline_header = ollama_demo.parse_review_header_values(review_header_values)
        if details is None or details.schema_hash != schema:
            raise ollama_demo.OfflineDemoError(
                409,
                "stale_profile",
                "This blueprint belongs to an earlier profile. Generate a new blueprint.",
            )
        offline_meta = ollama_demo.verify_offline_lineage(db, dataset_id, blueprint, details)
    elif review_header_values:
        raise ollama_demo.OfflineDemoError(
            422,
            "invalid_request",
            "Offline review header is only valid for Offline AI drafts.",
        )

    settings = get_settings()
    try:
        with _verified_copy(dataset) as (path, fingerprint):
            df = load_dataset_for_scoring(path, selected_sheet=target_sheet,
                                          max_upload_mb=settings.MAX_UPLOAD_MB, reader=reader)
    except ProfileError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc

    offline_provenance = None
    if is_offline:
        assert offline_header is not None and offline_meta is not None and details is not None
        profile, ordered_columns, analytics_snap = ollama_demo.validate_profile_matches_frame(
            profile_json,
            df,
            filename=dataset.filename,
            expected_schema_hash=schema,
            expected_sheet=target_sheet,
            reader=reader,
            raw_analytics_json=raw_analytics_json,
        )
        source_binding = ollama_demo.compute_source_binding(
            dataset_id=dataset_id,
            file_sha256=fingerprint,
            selected_sheet=target_sheet,
            reader=reader,
            profile_id=token,
            schema_hash=schema,
            profile=profile,
            analytics_snap=analytics_snap,
        )
        review, ver = ollama_demo.build_review_from_meta(
            df,
            profile,
            meta=offline_meta,
            dataset_id=dataset_id,
            file_sha256=fingerprint,
            selected_sheet=target_sheet,
            reader=reader,
            profile_id=token,
            schema_hash=schema,
            source_binding=source_binding,
            ordered_columns=ordered_columns,
            blueprint_id=blueprint.id,
            parent_blueprint_id=details.parent_blueprint_id,
            origins=origins,
            questionnaire=payload.questionnaire,
            current_weights=payload.weights,
            current_rules=payload.rules,
        )
        if not ver.weight_report.is_usable:
            raise ollama_demo.OfflineDemoError(
                422,
                "no_usable_weight",
                "At least one applicable dimension must have positive weight before scoring.",
            )
        if not hmac.compare_digest(offline_header, review.review_fingerprint):
            raise ollama_demo.OfflineDemoError(
                409,
                "stale_review",
                "The offline review is stale or does not match the current configuration. Preview and confirm the current review before scoring.",
            )
        offline_provenance = ollama_demo.build_approval_provenance(review)
    else:
        ordered_columns = [(column["name"], column["inferred_type"]) for column in profile["columns"]]
        if list(df.columns) != [name for name, _ in ordered_columns]:
            raise HTTPException(409, "The source columns no longer match this profile. Upload or reselect the file.")

    raw = raw_analytics_json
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
                                  origins=[o.model_dump() for o in origins],
                                  resolved_validity_checks=resolve_validity_checks(profile, payload.rules),
                                  approval_hash="",
                                  offline_provenance=offline_provenance),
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

    fresh_dataset = _lock_profile(db, dataset_id, token, digest)
    if is_offline:
        fresh_analysis = db.get(DatasetAnalysis, dataset_id)
        fresh_bp = db.get(Blueprint, payload.blueprint_id)
        fresh_det = db.get(BlueprintDetails, payload.blueprint_id)
        if (
            fresh_analysis is None
            or fresh_analysis.schema_hash != schema
            or fresh_analysis.reader_json != reader_json
            or fresh_analysis.analytics_json != raw_analytics_json
            or (fresh_dataset.selected_sheet or fresh_dataset.sheet_name) != target_sheet
            or fresh_dataset.profile_json != profile_json
            or fresh_bp is None
            or fresh_det is None
        ):
            db.rollback()
            raise ollama_demo.OfflineDemoError(
                409,
                "stale_profile",
                "The dataset profile changed during scoring. Review the current worksheet and try again.",
            )
        try:
            fresh_meta = ollama_demo.verify_offline_lineage(db, dataset_id, fresh_bp, fresh_det)
            ollama_demo.verify_source_binding(fresh_meta, source_binding)
            with _verified_copy(fresh_dataset) as (_post_path, post_sha256):
                if post_sha256 != digest:
                    raise ollama_demo.OfflineDemoError(
                        409,
                        "stale_source",
                        "The source file changed during scoring. Upload it again before continuing.",
                    )
        except ollama_demo.OfflineDemoError:
            db.rollback()
            raise
    blueprint = db.get(Blueprint, payload.blueprint_id)
    db.get(DatasetAnalysis, dataset_id).analytics_json = raw
    return _save_run(db, dataset_id, blueprint, config, score_output, now, analytics_json=raw)


@app.post(
    "/api/datasets/{dataset_id}/score",
    response_model=QualityReportResponse,
    openapi_extra=ollama_demo.json_body_openapi(ScoreInput),
)
async def score_dataset(
    dataset_id: str,
    request: Request,
    db: Session = Depends(get_db),
) -> QualityReportResponse:
    """Run deterministic 6-dimension scoring using the user-confirmed blueprint."""
    payload, raw_payload = ollama_demo.parse_score_input_raw(await request.body())
    review_headers = request.headers.getlist(ollama_demo.REVIEW_HEADER)
    return await run_in_threadpool(_score_dataset_sync, dataset_id, payload, raw_payload, review_headers, db)


def _approval_hash(config: ApprovedConfiguration) -> str:
    value = config.model_dump(mode="json", exclude={"cleaning", "warnings"})
    value["evidence"].pop("approval_hash")
    if value["evidence"].get("offline_provenance") is None:
        value["evidence"].pop("offline_provenance", None)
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

    bp_is_offline = ollama_demo.inspect_blueprint_offline_state(blueprint) if blueprint else False
    cfg_op = config.evidence.offline_provenance if config and config.evidence else None
    if bp_is_offline or cfg_op is not None:
        if config is None or config.evidence is None or cfg_op is None:
            raise ollama_demo.OfflineDemoError(
                409,
                "invalid_approval",
                "Saved offline approval evidence is missing. Score the dataset again.",
            )
        if _approval_hash(config) != config.evidence.approval_hash:
            raise ollama_demo.OfflineDemoError(
                409,
                "invalid_approval",
                "Saved offline approval no longer matches its fingerprint. Score the dataset again.",
            )
        ollama_demo.verify_offline_approval_provenance(cfg_op)
        if config.cleaning is None:
            if schema_hash([col.model_dump() for col in column_diagnostics]) != config.evidence.schema_hash:
                raise ollama_demo.OfflineDemoError(
                    409,
                    "invalid_approval",
                    "Saved offline schema evidence does not match the approval. Score the dataset again.",
                )
        else:
            src_run = db.get(QualityRun, config.cleaning.source_run_id)
            if src_run is None or not src_run.approved_config_json:
                raise ollama_demo.OfflineDemoError(
                    409,
                    "invalid_approval",
                    "The original offline run evidence is missing. Score the dataset again.",
                )
            try:
                src_cfg = ApprovedConfiguration.model_validate_json(src_run.approved_config_json)
            except (ValueError, ValidationError):
                raise ollama_demo.OfflineDemoError(
                    409,
                    "invalid_approval",
                    "The original offline run evidence is unreadable. Score the dataset again.",
                ) from None
            src_op = src_cfg.evidence.offline_provenance if src_cfg.evidence else None
            if (
                src_cfg.evidence is None
                or src_op is None
                or _approval_hash(src_cfg) != src_cfg.evidence.approval_hash
                or src_op.model_dump(mode="json") != cfg_op.model_dump(mode="json")
            ):
                raise ollama_demo.OfflineDemoError(
                    409,
                    "invalid_approval",
                    "Cleaned offline run evidence does not match its verified original approval.",
                )
            ollama_demo.verify_offline_approval_provenance(src_op)
        if blueprint is not None:
            bp_meta = ollama_demo.load_verified_offline_meta(blueprint)
            bp_prov = bp_meta["provenance"]
            if (
                bp_prov.model_name != cfg_op.model_name
                or bp_prov.model_digest != cfg_op.model_digest
                or bp_prov.endpoint != cfg_op.endpoint
                or bp_prov.prompt_version != cfg_op.prompt_version
                or bp_prov.correction_prompt_version != cfg_op.correction_prompt_version
                or bp_prov.catalogue_version != cfg_op.catalogue_version
                or bp_prov.evidence_version != cfg_op.evidence_version
                or bp_prov.settings != cfg_op.settings
            ):
                raise ollama_demo.OfflineDemoError(
                    409,
                    "pin_mismatch",
                    "Saved offline blueprint provenance no longer matches the approved run.",
                )
        # Always expose the verified saved approval identity, never a mutated blueprint label.
        provider_used = "ollama"
        model_used = cfg_op.model_name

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


def _revise_blueprint_sync(
    dataset_id: str,
    blueprint_id: str,
    payload: rules.Revision,
    db: Session,
) -> BlueprintResponse:
    parent = db.get(Blueprint, blueprint_id)
    if parent is None or parent.dataset_id != dataset_id:
        raise HTTPException(404, "Blueprint not found.")
    is_offline = ollama_demo.inspect_blueprint_offline_state(parent)
    if not is_offline:
        return rules.revise(db, _current(db, dataset_id, payload.profile_id), blueprint_id, payload)

    parent_details = db.get(BlueprintDetails, blueprint_id)
    offline_meta = ollama_demo.verify_offline_lineage(db, dataset_id, parent, parent_details)
    dataset = db.get(Dataset, dataset_id)
    if not dataset:
        raise HTTPException(404, "Dataset not found.")
    analysis = db.get(DatasetAnalysis, dataset_id)
    if (
        not dataset.file_sha256
        or analysis is None
        or parent_details is None
        or analysis.profile_id != payload.profile_id
        or parent_details.profile_id != analysis.profile_id
        or parent_details.schema_hash != analysis.schema_hash
    ):
        raise ollama_demo.OfflineDemoError(
            409, "stale_profile", "Review the current profile and create a new blueprint."
        )
    try:
        reader = ReaderSpec.model_validate_json(analysis.reader_json)
    except ValidationError:
        raise ollama_demo.OfflineDemoError(
            409, "stale_profile", "The saved reader is unsupported. Reselect or upload the dataset again."
        ) from None
    target_sheet = dataset.selected_sheet or dataset.sheet_name
    filename = dataset.filename
    file_path = dataset.file_path
    expected_sha256 = dataset.file_sha256
    profile_json = dataset.profile_json
    reader_json = analysis.reader_json
    raw_analytics_json = analysis.analytics_json
    schema = analysis.schema_hash
    max_upload_mb = get_settings().MAX_UPLOAD_MB

    db.commit()
    db.close()

    snapshot_dataset = Dataset(
        id=dataset_id,
        filename=filename,
        file_path=file_path,
        file_sha256=expected_sha256,
        selected_sheet=target_sheet,
        sheet_name=target_sheet,
    )
    try:
        with _verified_copy(snapshot_dataset) as (path, digest):
            if digest != expected_sha256:
                raise ollama_demo.OfflineDemoError(
                    409, "stale_source", "The saved file changed. Upload it again before continuing."
                )
            df = load_dataset_for_scoring(
                path,
                selected_sheet=target_sheet,
                max_upload_mb=max_upload_mb,
                reader=reader,
            )
    except ollama_demo.OfflineDemoError:
        raise
    except HTTPException as exc:
        raise ollama_demo.OfflineDemoError(
            exc.status_code,
            "stale_source" if exc.status_code == 409 else "source_unavailable",
            "The source file changed or is unavailable. Upload it again before continuing.",
        ) from None
    except ProfileError:
        raise ollama_demo.OfflineDemoError(
            422, "invalid_profile", "Could not read the current worksheet for revision."
        ) from None

    profile, ordered_columns, analytics_snap = ollama_demo.validate_profile_matches_frame(
        profile_json,
        df,
        filename=filename,
        expected_schema_hash=schema,
        expected_sheet=target_sheet,
        reader=reader,
        raw_analytics_json=raw_analytics_json,
    )
    source_binding = ollama_demo.compute_source_binding(
        dataset_id=dataset_id,
        file_sha256=digest,
        selected_sheet=target_sheet,
        reader=reader,
        profile_id=payload.profile_id,
        schema_hash=schema,
        profile=profile,
        analytics_snap=analytics_snap,
    )
    ollama_demo.verify_source_binding(offline_meta, source_binding)

    # Atomic transaction: defer commit until offline_review, final response, and fresh source check succeed.
    try:
        fresh_dataset = _current(db, dataset_id, payload.profile_id)
    except HTTPException as exc:
        db.rollback()
        raise ollama_demo.OfflineDemoError(
            exc.status_code,
            "storage_busy" if exc.status_code == 503 else "stale_profile",
            "Storage is busy. Try again." if exc.status_code == 503 else "The active profile changed during revision.",
        ) from None

    fresh_analysis = db.get(DatasetAnalysis, dataset_id)
    fresh_parent = db.get(Blueprint, blueprint_id)
    fresh_parent_det = db.get(BlueprintDetails, blueprint_id)
    if (
        fresh_analysis is None
        or fresh_parent is None
        or fresh_parent_det is None
        or fresh_dataset.file_sha256 != digest
        or fresh_analysis.schema_hash != schema
        or fresh_analysis.reader_json != reader_json
        or fresh_analysis.analytics_json != raw_analytics_json
        or (fresh_dataset.selected_sheet or fresh_dataset.sheet_name) != target_sheet
        or fresh_dataset.profile_json != profile_json
        or fresh_dataset.file_path != file_path
    ):
        db.rollback()
        raise ollama_demo.OfflineDemoError(
            409,
            "stale_profile",
            "The dataset profile changed during revision. Review the current worksheet and try again.",
        )

    try:
        fresh_meta = ollama_demo.verify_offline_lineage(db, dataset_id, fresh_parent, fresh_parent_det)
        ollama_demo.verify_source_binding(fresh_meta, source_binding)
        result = rules.revise(db, fresh_dataset, blueprint_id, payload, commit=False)
        review, _ver = ollama_demo.build_review_from_meta(
            df,
            profile,
            meta=fresh_meta,
            dataset_id=dataset_id,
            file_sha256=digest,
            selected_sheet=target_sheet,
            reader=reader,
            profile_id=payload.profile_id,
            schema_hash=schema,
            source_binding=source_binding,
            ordered_columns=ordered_columns,
            blueprint_id=result.blueprint_id,
            parent_blueprint_id=result.parent_blueprint_id,
            origins=result.origins,
            questionnaire=payload.questionnaire,
            current_weights=result.weights,
            current_rules=result.suggested_rules,
        )
        result = result.model_copy(update={"offline_review": review})
        try:
            with _verified_copy(fresh_dataset) as (_post_path, post_sha256):
                if post_sha256 != digest:
                    raise ollama_demo.OfflineDemoError(
                        409,
                        "stale_source",
                        "The source file changed during revision. Upload it again before continuing.",
                    )
        except HTTPException as exc:
            raise ollama_demo.OfflineDemoError(
                exc.status_code,
                "stale_source" if exc.status_code == 409 else "source_unavailable",
                "The source file changed during revision. Upload it again before continuing.",
            ) from None
        db.commit()
        return result
    except ollama_demo.OfflineDemoError:
        db.rollback()
        raise
    except HTTPException as exc:
        db.rollback()
        code = "invalid_request" if exc.status_code == 422 else "stale_profile" if exc.status_code == 409 else "revision_error"
        detail = str(exc.detail) if exc.status_code in (404, 409, 422) else "Could not apply rule revision."
        raise ollama_demo.OfflineDemoError(exc.status_code, code, detail) from None
    except OperationalError as exc:
        db.rollback()
        if any(word in str(exc.orig).lower() for word in ("locked", "busy")):
            raise ollama_demo.OfflineDemoError(503, "storage_busy", "Storage is busy. Try again.") from None
        raise ollama_demo.OfflineDemoError(
            500, "storage_error", "Could not save or read local storage. Try again."
        ) from None
    except Exception:
        db.rollback()
        raise ollama_demo.OfflineDemoError(
            500, "storage_error", "Could not save rule revision. Try again."
        ) from None


@app.post(
    "/api/datasets/{dataset_id}/blueprints/{blueprint_id}/revisions",
    response_model=BlueprintResponse,
    openapi_extra=ollama_demo.json_body_openapi(rules.Revision),
)
async def revise_blueprint(
    dataset_id: str,
    blueprint_id: str,
    request: Request,
    db: Session = Depends(get_db),
) -> BlueprintResponse:
    if request.query_params.multi_items():
        raise ollama_demo.OfflineDemoError(
            422, "invalid_request", "Unsupported query parameters on revision request."
        )
    payload = ollama_demo.parse_revision_body(await request.body(), rules.Revision)
    return await run_in_threadpool(_revise_blueprint_sync, dataset_id, blueprint_id, payload, db)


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


ollama_demo.install_openapi_request_models(
    app, (ContextQuestionnaire, ScoreInput, rules.Revision)
)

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
