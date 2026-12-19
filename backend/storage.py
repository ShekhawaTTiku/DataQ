"""Additive snapshot storage and restartable run-summary migration."""
from __future__ import annotations

import hashlib
import json
import math
import uuid

from sqlalchemy import select
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.orm import Session

from backend.database import Dataset, DatasetAnalysis, QualityRun, RunDetails


def canonical_hash(version: str, value) -> str:
    def normalize(item):
        if isinstance(item, float) and item.is_integer():
            return int(item)
        if isinstance(item, dict):
            return {key: normalize(val) for key, val in item.items()}
        if isinstance(item, (tuple, list)):
            return [normalize(val) for val in item]
        return item

    payload = json.dumps(normalize(value), ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256((version + "\n" + payload).encode("utf-8")).hexdigest()


def schema_hash(columns) -> str:
    return canonical_hash("schema:1", sorted((c["name"], c["inferred_type"]) for c in columns))


def comparison_hash(config, dimensions, columns, source_columns=None) -> str | None:
    """Group runs by scoring coverage and semantic choices, independent of IDs."""
    if config.evidence is None:
        return None
    rules = {}
    for kind, active in (
        ("validity", config.evidence.resolved_validity_checks),
        ("consistency", config.rules.consistency_rules), ("accuracy", config.rules.accuracy_rules),
    ):
        for rule in active:
            if not rule.enabled:
                continue
            definition = rule.model_dump(mode="json", exclude={"id", "enabled", "description"})
            if kind == "consistency" and definition["left_col"] > definition["right_col"]:
                definition["left_col"], definition["right_col"] = definition["right_col"], definition["left_col"]
                definition["operator"] = {"<=": ">=", "<": ">", ">=": "<=", ">": "<", "==": "==", "!=": "!="}[definition["operator"]]
            if definition.get("allowed_values") is not None:
                definition["allowed_values"] = sorted({value.strip().lower() for value in definition["allowed_values"]})
            rules[f"{kind}:{rule.id}"] = {"kind": kind, **definition}
    context = config.questionnaire
    choices = []
    excluded = []
    if config.cleaning:
        if source_columns is None:
            return None
        for change in config.cleaning.changes:
            if change.id in rules:
                definition = rules[change.id]
            elif change.id.startswith("missing:"):
                definition = {"kind": "missing", "column": source_columns[int(change.id.split(":")[1])]["name"]}
            else:
                definition = {"kind": change.id, "column": context.primary_key_column if change.id == "duplicates" else context.date_column}
            choices.append([definition, change.action])
        removed = {change.column_removed for change in config.cleaning.changes if change.column_removed}
        excluded = [definition for definition in rules.values() if removed.intersection(
            definition.get(key) for key in ("column", "left_col", "right_col")
        )]
    template = config.evidence.template
    return canonical_hash("comparison:1", {
        "scoring_version": config.scoring_version,
        "schema_hash": schema_hash(columns),
        "context": [context.primary_key_column, context.date_column, context.freshness.value],
        "weights": config.weights.model_dump(),
        "coverage": [[d.dimension, d.status, d.effective_weight] for d in dimensions],
        "rules": sorted(rules.values(), key=lambda value: canonical_hash("rule:1", value)),
        "template": [template.version, template.content_hash] if template else None,
        "cleaning": choices,
        "excluded": sorted(excluded, key=lambda value: canonical_hash("rule:1", value)),
    })


def replace_analysis(db: Session, dataset_id: str, profile: dict) -> DatasetAnalysis:
    analysis = db.get(DatasetAnalysis, dataset_id)
    if analysis is None:
        analysis = DatasetAnalysis(dataset_id=dataset_id)
        db.add(analysis)
    analysis.profile_id = str(uuid.uuid4())
    analysis.schema_hash = schema_hash(profile["columns"])
    analysis.reader_json = profile["reader"].model_dump_json()
    analysis.analytics_json = profile.get("analytics_json", "null")
    return analysis


DIMENSIONS = ("completeness", "uniqueness", "validity", "timeliness", "consistency", "accuracy")


def _parse(raw, default):
    try:
        value = json.loads(raw) if raw else default
        return value if isinstance(value, type(default)) else default
    except (ValueError, TypeError):
        return default


def run_details(run: QualityRun, filename: str | None) -> dict:
    from backend.scoring import classify_health_status

    config = _parse(run.approved_config_json, {})
    verified = isinstance(config.get("file_sha256"), str) and bool(config["file_sha256"]) and isinstance(config.get("scoring_version"), str)
    cleaning = config.get("cleaning") if verified else None
    cleaning = cleaning if isinstance(cleaning, dict) else None
    dims = _parse(run.dimension_scores_json, [])
    columns = _parse(run.column_diagnostics_json, [])
    dims_by_name = {d["dimension"]: d for d in dims if isinstance(d, dict) and isinstance(d.get("dimension"), str)}
    summary = []
    def percentage(value):
        return value if type(value) in (int, float) and 0 <= value <= 100 and math.isfinite(value) else None

    def count_or_none(value):
        return value if type(value) is int and value >= 0 else None

    def text_or_none(value):
        return value if isinstance(value, str) else None

    for name in DIMENSIONS:
        d = dims_by_name.get(name, {})
        status = d.get("status")
        summary.append(dict(dimension=name, status=status if status in ("evaluated", "not_applicable") else "unknown",
                            score=percentage(d.get("score")), effective_weight=percentage(d.get("effective_weight"))))
    source = text_or_none(config.get("filename")) if verified else filename
    sheet = text_or_none(config.get("selected_sheet")) if verified else None
    evidence = config.get("evidence") if verified else None
    new_schema = schema_hash(columns) if evidence and columns and all(isinstance(c, dict) and isinstance(c.get("name"), str) and isinstance(c.get("inferred_type"), str) for c in columns) else None
    row_count = cleaning.get("remaining_rows") if cleaning else dims_by_name.get("uniqueness", {}).get("checked_count") if verified else None
    if evidence and not cleaning and columns:
        cells = count_or_none(dims_by_name.get("completeness", {}).get("checked_count"))
        row_count = cells // len(columns) if cells is not None else None
    return dict(
        run_id=run.id, created_at=run.created_at,
        kind="cleaned" if cleaning else "original" if verified else "legacy",
        filename=source, sheet=sheet,
        row_count=count_or_none(row_count),
        col_count=count_or_none(cleaning.get("remaining_columns")) if cleaning else len(columns) if verified else None,
        source_key=canonical_hash("source:1", [source, sheet]) if verified and isinstance(source, str) else None,
        schema_hash=new_schema,
        source_run_id=text_or_none(cleaning.get("source_run_id")) if cleaning else None,
        provisional=bool(config["warnings"]) if verified and isinstance(config.get("warnings"), list) else None,
        health_status=classify_health_status(run.overall_score), dimension_summary_json=json.dumps(summary),
    )


def backfill_runs(engine) -> None:
    while True:
        with Session(engine) as db, db.begin():
            rows = db.execute(select(QualityRun, Dataset.filename).outerjoin(Dataset, Dataset.id == QualityRun.dataset_id)
                              .outerjoin(RunDetails, RunDetails.run_id == QualityRun.id)
                              .where(RunDetails.run_id.is_(None)).order_by(QualityRun.id).limit(100)).all()
            if not rows:
                return
            for run, filename in rows:
                db.execute(insert(RunDetails).values(**run_details(run, filename)).on_conflict_do_nothing(index_elements=["run_id"]))
