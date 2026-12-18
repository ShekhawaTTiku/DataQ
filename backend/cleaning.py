"""Local, repeatable filters for one approved score. Never modify the source."""
from __future__ import annotations

from datetime import datetime
from hashlib import sha256
from io import BytesIO
from pathlib import Path

import pandas as pd
from openpyxl import Workbook
from openpyxl.cell import WriteOnlyCell

from backend.profiler import is_missing_series
from backend.formats import cleaned_filename
from backend.schemas import (
    ApprovedConfiguration, CleaningAction, CleaningChange, CleaningSuggestion, CleaningSummary,
)
from backend.scoring import duplicate_rows, resolve_validity_checks, run_deterministic_scoring


class CleaningError(ValueError):
    """A selection cannot produce a usable copy of this dataset."""


def _skipped_checks(config: ApprovedConfiguration, profile: dict, removed: set[str]) -> list[str]:
    rules = config.rules
    return [
        f"{r.column} ({r.expected_format.value})"
        for r in resolve_validity_checks(profile, rules) if r.column in removed
    ] + [
        f"{r.left_col} {r.operator.value} {r.right_col}"
        for r in rules.consistency_rules if r.enabled and removed.intersection((r.left_col, r.right_col))
    ] + [
        f"{r.column} ({r.rule_type.value})"
        for r in rules.accuracy_rules if r.enabled and r.column in removed
    ]


def clean_dataframe(
    df: pd.DataFrame,
    profile: dict,
    config: ApprovedConfiguration,
    source_run_id: str,
    original_score: float,
    actions: list[CleaningAction],
) -> tuple[pd.DataFrame, CleaningSummary]:
    """Apply only current findings. Count overlapping failures once in scoring order."""
    pending = {item.id: item.action for item in actions}
    removed = pd.Series(False, index=df.index)
    drop_columns: set[str] = set()
    changes: list[CleaningChange] = []
    deduplicate: CleaningSuggestion | None = None

    def apply(fix: CleaningSuggestion, mask: pd.Series) -> None:
        nonlocal deduplicate
        action = pending.pop(fix.id, None)
        if action is None:
            return
        change = CleaningChange(id=fix.id, action=action, label=fix.label, rows_removed=0)
        if action == "remove_column":
            if not fix.can_remove_column:
                raise CleaningError("Only incomplete columns outside the selected key and date can be removed.")
            change.column_removed = fix.columns[0]
            drop_columns.add(change.column_removed)
        elif drop_columns.intersection(fix.columns):
            raise CleaningError("Remove the row filter for the column you are dropping.")
        elif fix.id == "duplicates":
            # The first copy may fail another selected check. Keep the first surviving one.
            deduplicate = fix
            return
        else:
            failed = mask.index[mask]
            change.rows_removed = int((~removed.loc[failed]).sum())
            removed.loc[failed] = True
        changes.append(change)

    result = run_deterministic_scoring(
        df, profile, config.weights, config.rules, config.questionnaire,
        datetime.fromisoformat(config.reference_utc), on_failure=apply,
    )
    if pending or not actions:
        raise CleaningError("Choose fixes from this score's current findings.")
    if result["overall_score"] != original_score:
        raise CleaningError("The original score could not be reproduced. Score the dataset again.")
    if len(drop_columns) == len(df.columns):
        raise CleaningError("This selection removes every column. Keep at least one populated column.")
    cleaned = df.loc[~removed, [c for c in df.columns if c not in drop_columns]]
    if cleaned.empty or not any((~is_missing_series(cleaned[c])).any() for c in cleaned.columns):
        raise CleaningError(
            "These fixes leave no populated data. Select fewer row filters or remove an incomplete column instead."
        )
    if deduplicate is not None:
        duplicates = duplicate_rows(cleaned, config.questionnaire.primary_key_column)
        cleaned = cleaned.loc[~duplicates]
        changes.append(CleaningChange(
            id=deduplicate.id, action="remove_rows", label=deduplicate.label, rows_removed=int(duplicates.sum()),
        ))

    format_name = config.evidence.reader.format if config.evidence else Path(config.filename).suffix.lower()[1:]
    return cleaned.reset_index(drop=True), CleaningSummary(
        source_run_id=source_run_id, original_score=original_score,
        original_rows=len(df), original_columns=len(df.columns),
        remaining_rows=len(cleaned), remaining_columns=len(cleaned.columns),
        retained_rows_sha256=sha256(cleaned.index.to_numpy(dtype="<i8").tobytes()).hexdigest(),
        filename=cleaned_filename(config.filename, format_name), changes=changes,
        skipped_checks=_skipped_checks(config, profile, drop_columns),
    )


def export_cleaned(df: pd.DataFrame, sheet: str | None, *, cleaned_format: str | None = None) -> tuple[bytes, str]:
    """Write the scored table only, with no Pandas index or executable Excel formulas."""
    output = BytesIO()
    if (cleaned_format or ("csv" if sheet is None else "xlsx")) == "csv":
        df.to_csv(output, index=False, encoding="utf-8-sig", lineterminator="\r\n")
        return output.getvalue(), "text/csv"

    book = Workbook(write_only=True)
    worksheet = book.create_sheet(title=sheet)

    def cell(value):
        if pd.isna(value):
            return None
        if isinstance(value, str):
            # Even a header or literal string starting with '=' must remain text.
            item = WriteOnlyCell(worksheet, value=value)
            item.data_type = "s"
            return item
        return value

    worksheet.append([cell(name) for name in df.columns])
    for row in df.itertuples(index=False, name=None):
        worksheet.append([cell(value) for value in row])
    book.save(output)
    return output.getvalue(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
