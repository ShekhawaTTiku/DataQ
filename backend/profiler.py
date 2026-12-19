from __future__ import annotations

import math
import re
from datetime import date, datetime, time
from pathlib import Path
from typing import Any
from zipfile import BadZipFile, ZipFile

import numpy as np
import pandas as pd
from backend.formats import FORMATS, UNICODE_WS_RE, ProfileError, header_base, make_reader, open_xls, read_new, validate_reader
from backend.schemas import ReaderSpec

MISSING_TOKENS = {"", "n/a", "na", "null", "none", "nan", "-"}
BOOLEAN_TOKENS = {"true", "false", "yes", "no", "y", "n", "1", "0"}
TEXT_BOOLEAN_TOKENS = {"true", "false", "yes", "no", "y", "n"}
CURRENCY_COMMA_RE = re.compile(r"[\s,$€£₹]")
DATE_HINT_RE = re.compile(
    r"\d{1,4}[-/.]\d{1,2}[-/.]\d{1,4}|\d{1,2}[-/.][a-z]{3,9}[-/.]\d{2,4}|"
    r"\d{1,2}\s+[a-z]{3,9}\s+\d{2,4}|[a-z]{3,9}\s+\d{1,2},?\s+\d{2,4}",
    re.IGNORECASE,
)
INDEX_HEADER_ALLOWLIST = {
    "slno",
    "sno",
    "srno",
    "rowno",
    "rownum",
    "row",
    "index",
    "idx",
    "serialno",
    "serialnumber",
}


def strip_unicode_ws_series(series: pd.Series) -> pd.Series:
    """Normalize Unicode non-breaking/zero-width spaces and strip strings."""
    return series.astype(str).str.replace(UNICODE_WS_RE, " ", regex=True).str.strip()


def is_missing_series(series: pd.Series) -> pd.Series:
    """Return a boolean mask marking missing values using global normalization rules."""
    mask = series.isna()
    if pd.api.types.is_object_dtype(series) or pd.api.types.is_string_dtype(series):
        non_na = ~mask
        if non_na.any():
            lowered = strip_unicode_ws_series(series[non_na]).str.lower()
            mask.loc[non_na] = lowered.isin(MISSING_TOKENS)
    return mask


def parse_numeric_series(series: pd.Series) -> pd.Series:
    """Parse values into finite floats after stripping whitespace, commas, and currency symbols."""
    if pd.api.types.is_bool_dtype(series):
        return pd.Series(np.nan, index=series.index, dtype="float64")
    if pd.api.types.is_numeric_dtype(series):
        numeric = pd.to_numeric(series, errors="coerce").astype("float64")
    else:
        cleaned = strip_unicode_ws_series(series).str.replace(CURRENCY_COMMA_RE, "", regex=True)
        numeric = pd.to_numeric(cleaned, errors="coerce").astype("float64")
    return numeric.where(np.isfinite(numeric), np.nan)


def parse_datetime_series(series: pd.Series) -> pd.Series:
    """Parse complete dates and timestamps, never implicit epochs or date-less times."""
    if pd.api.types.is_datetime64_any_dtype(series):
        parsed = pd.to_datetime(series, errors="coerce", utc=True)
    else:
        if pd.api.types.is_numeric_dtype(series) or pd.api.types.is_bool_dtype(series):
            return pd.Series(pd.NaT, index=series.index, dtype="datetime64[ns]")
        as_str = strip_unicode_ws_series(series)
        has_hint = as_str.str.contains(DATE_HINT_RE, na=False)
        if not has_hint.any():
            return pd.Series(pd.NaT, index=series.index, dtype="datetime64[ns]")
        parsed = pd.to_datetime(as_str.where(has_hint), errors="coerce", utc=True, format="mixed")
    # Pandas 3 can return microseconds far outside the nanosecond range.
    # Use a common safe range before casting, including when all entries fail.
    naive = parsed.dt.tz_localize(None)
    return naive.where(naive.dt.year.between(1678, 2261)).astype("datetime64[ns]")


def clean_column_names(columns: list[Any], *, reject_collisions: bool = False) -> list[str]:
    """Strip whitespace, replace unnamed headers, and deduplicate column names."""
    seen: dict[str, int] = {}
    cleaned: list[str] = []
    for idx, raw_col in enumerate(columns):
        name = header_base(raw_col, idx)
        if name in seen:
            if reject_collisions:
                raise ProfileError(400, "Field names collide after header cleanup. Supply distinct names.")
            seen[name] += 1
            unique_name = f"{name}_{seen[name]}"
            while unique_name in seen:
                seen[name] += 1
                unique_name = f"{name}_{seen[name]}"
            seen[unique_name] = 1
            cleaned.append(unique_name)
        else:
            seen[name] = 1
            cleaned.append(name)
    return cleaned


def _check_workbook_size(file_path: Path) -> None:
    """Bound expansion before OpenPyXL allocates objects for a compressed workbook."""
    try:
        with ZipFile(file_path) as archive:
            if sum(item.file_size for item in archive.infolist()) > 512 * 1024 * 1024:
                raise ProfileError(413, "Expanded workbook exceeds 512 MB. Export one sheet as CSV.")
    except BadZipFile as exc:
        raise ProfileError(400, "Invalid Excel workbook. Please upload an .xlsx file.") from exc


def inspect_excel_sheets(file_path: Path) -> list[dict[str, Any]]:
    """Inspect all workbook worksheets and return dimensions and empty flags."""
    try:
        with _open_workbook(file_path) as excel_file:
            sheets: list[dict[str, Any]] = []
            for name in excel_file.sheet_names:
                sheet_df = excel_file.parse(sheet_name=name, dtype=object, keep_default_na=False)
                row_count = int(len(sheet_df))
                col_count = int(len(sheet_df.columns))
                sheets.append(
                    {
                        "name": name,
                        "row_count": row_count,
                        "col_count": col_count,
                        "is_empty": row_count == 0 or col_count == 0,
                    }
                )
            return sheets
    except ProfileError:
        raise
    except Exception as exc:
        raise ProfileError(400, "Could not inspect this workbook. Check that it is readable and unencrypted.") from exc


def detect_profile_warnings(df: pd.DataFrame) -> list[str]:
    """Detect non-blocking structural warnings such as 1-column shifted headers."""
    warnings: list[str] = []
    if len(df.columns) < 2 or len(df) < 2:
        return warnings

    has_trailing_unnamed = str(df.columns[-1]).startswith("Unnamed_")
    if not has_trailing_unnamed:
        return warnings

    first_header = str(df.columns[0])
    normalized_header = re.sub(r"[^a-z0-9]", "", first_header.lower())
    if normalized_header in INDEX_HEADER_ALLOWLIST:
        return warnings

    first_col = df.iloc[:, 0]
    if is_missing_series(first_col).any():
        return warnings

    nums = parse_numeric_series(first_col)
    if nums.isna().any():
        return warnings
    if not (nums == np.floor(nums)).all():
        return warnings

    expected_seq = np.arange(1, len(df) + 1, dtype="float64")
    if np.array_equal(nums.to_numpy(dtype="float64"), expected_seq):
        warnings.append(
            f"Possible 1-column header shift detected: first column '{first_header}' contains sequential "
            f"row numbers (1..{len(df)}) while trailing column '{df.columns[-1]}' is unnamed. "
            "Column headers may be shifted by 1 column from the source export."
        )

    return warnings


def load_dataframe(
    file_path: Path,
    max_upload_mb: int = 50,
    sheet_name: str | None = None,
    *, reader: ReaderSpec | None = None, legacy_index: bool = False,
) -> tuple[pd.DataFrame, str | None]:
    """Load a supported local table into a DataFrame and normalize headers."""
    df, spec = _load_table(file_path, max_upload_mb, sheet_name, reader, legacy_index=legacy_index)
    return df, spec.selected_sheet


def _open_workbook(file_path: Path):
    if file_path.suffix.lower() == ".xls":
        return open_xls(file_path)
    _check_workbook_size(file_path)
    return pd.ExcelFile(file_path, engine="openpyxl")


def _load_table(file_path: Path, max_upload_mb: int, sheet_name: str | None, reader: ReaderSpec | None, *, legacy_index: bool = False):
    if not file_path.exists():
        raise ProfileError(404, "Uploaded dataset file not found on disk.")

    ext = file_path.suffix.lower()
    if ext not in FORMATS:
        raise ProfileError(400, "Unsupported file format. Choose CSV, XLSX, XLS, TXT, JSON, XML or Parquet.")
    name = FORMATS[ext].name
    if reader is not None:
        validate_reader(reader, name, sheet_name)

    size_bytes = file_path.stat().st_size
    if size_bytes == 0:
        raise ProfileError(400, "Uploaded file is empty.")
    if size_bytes > max_upload_mb * 1024 * 1024:
        raise ProfileError(413, f"File exceeds the {max_upload_mb} MB upload limit.")

    selected_sheet: str | None = None
    df: pd.DataFrame | None = None

    if ext == ".csv":
        for encoding in ((reader.encoding,) if reader else ("utf-8-sig", "utf-8", "latin-1")):
            try:
                # Text keys such as 001 and 1 must stay distinct. Use the same
                # explicit missing-value vocabulary as the scoring engine.
                df = pd.read_csv(file_path, encoding=encoding, dtype=str, keep_default_na=False)
                break
            except UnicodeDecodeError:
                continue
            except pd.errors.EmptyDataError as exc:
                raise ProfileError(400, "The uploaded CSV file contains no columns or rows.") from exc
            except Exception as exc:
                raise ProfileError(400, "Could not parse CSV. Check delimiters, quoting and column counts.") from exc
        if df is None:
            raise ProfileError(400, "Could not decode CSV. Save the file using a supported text encoding.")
        spec = make_reader(name, encoding=encoding, delimiter=",")
    elif FORMATS[ext].workbook:
        try:
            with _open_workbook(file_path) as excel_file:
                sheet_names = list(excel_file.sheet_names)
                if sheet_name is not None:
                    if sheet_name not in sheet_names:
                        raise ProfileError(404, "Worksheet not found in workbook. Choose an available sheet.")
                    candidate_df = excel_file.parse(sheet_name=sheet_name, dtype=object, keep_default_na=False)
                    if candidate_df.empty or len(candidate_df.columns) == 0:
                        raise ProfileError(400, f"Worksheet '{sheet_name}' is empty.")
                    df = candidate_df
                    selected_sheet = sheet_name
                else:
                    for candidate_sheet in sheet_names:
                        candidate_df = excel_file.parse(sheet_name=candidate_sheet, dtype=object, keep_default_na=False)
                        if not candidate_df.empty and len(candidate_df.columns) > 0:
                            df = candidate_df
                            selected_sheet = candidate_sheet
                            break
        except ProfileError:
            raise
        except Exception as exc:
            raise ProfileError(400, "Could not read this workbook. Check that it is readable and unencrypted.") from exc

        if df is None:
            raise ProfileError(400, "The uploaded Excel workbook contains no non-empty worksheets.")
        spec = make_reader(name, selected_sheet)
    else:
        df, spec = read_new(file_path, name, reader)

    if len(df.columns) == 0:
        raise ProfileError(400, "The uploaded dataset has no columns.")
    if df.empty:
        raise ProfileError(400, "The uploaded dataset has headers but no data rows.")

    df.columns = clean_column_names(list(df.columns), reject_collisions=name in {"json", "xml", "parquet"})
    return (df if legacy_index else df.reset_index(drop=True)), spec


def to_json_safe(val: Any) -> Any:
    """Convert any scalar value into a JSON-serializable Python primitive."""
    if val is None:
        return None
    if isinstance(val, (pd.Timestamp, datetime, date, time)):
        if pd.isna(val):
            return None
        return val.isoformat()
    if isinstance(val, (np.generic,)):
        val = val.item()
    if isinstance(val, float):
        if math.isnan(val) or math.isinf(val):
            return None
        return val
    if isinstance(val, bytes):
        return val.decode("utf-8", errors="replace")
    if isinstance(val, str):
        if UNICODE_WS_RE.sub(" ", val).strip() == "":
            return None
        return val
    try:
        if pd.isna(val):
            return None
    except (TypeError, ValueError):
        pass
    return val


def _format_numeric_bound(value: float) -> int | float:
    if math.isnan(value) or math.isinf(value):
        return 0
    if float(value).is_integer():
        return int(value)
    return round(float(value), 4)


def _infer_column_profile(series: pd.Series, row_count: int) -> dict[str, Any]:
    missing_mask = is_missing_series(series)
    null_count = int(missing_mask.sum())
    null_percentage = round((null_count / row_count) * 100, 2) if row_count > 0 else 0.0

    non_missing = series[~missing_mask]
    non_null_count = int(len(non_missing))
    unique_count = int(non_missing.nunique()) if non_null_count > 0 else 0
    unique_percentage = round((unique_count / non_null_count) * 100, 2) if non_null_count > 0 else 0.0

    inferred_type = "text"
    min_value: int | float | str | None = None
    max_value: int | float | str | None = None

    if non_null_count > 0:
        if pd.api.types.is_bool_dtype(non_missing):
            inferred_type = "boolean"
        elif (
            pd.api.types.is_object_dtype(non_missing) or pd.api.types.is_string_dtype(non_missing)
        ) and non_missing.astype(str).str.strip().str.lower().isin(TEXT_BOOLEAN_TOKENS).all():
            inferred_type = "boolean"
        elif pd.api.types.is_datetime64_any_dtype(non_missing):
            inferred_type = "datetime"
            parsed_dt = parse_datetime_series(non_missing).dropna()
            if not parsed_dt.empty:
                min_value = parsed_dt.min().isoformat()
                max_value = parsed_dt.max().isoformat()
        elif pd.api.types.is_numeric_dtype(non_missing):
            inferred_type = "numeric"
            parsed_num = parse_numeric_series(non_missing).dropna()
            if not parsed_num.empty:
                min_value = _format_numeric_bound(float(parsed_num.min()))
                max_value = _format_numeric_bound(float(parsed_num.max()))
        else:
            parsed_num = parse_numeric_series(non_missing)
            num_ratio = float(parsed_num.notna().sum()) / non_null_count
            if num_ratio >= 0.8:
                inferred_type = "numeric"
                valid_nums = parsed_num.dropna()
                if not valid_nums.empty:
                    min_value = _format_numeric_bound(float(valid_nums.min()))
                    max_value = _format_numeric_bound(float(valid_nums.max()))
            else:
                parsed_dt = parse_datetime_series(non_missing)
                dt_ratio = float(parsed_dt.notna().sum()) / non_null_count
                if dt_ratio >= 0.8:
                    inferred_type = "datetime"
                    valid_dts = parsed_dt.dropna()
                    if not valid_dts.empty:
                        min_value = valid_dts.min().isoformat()
                        max_value = valid_dts.max().isoformat()
                elif unique_count <= 20 and (unique_percentage <= 50.0 or row_count >= 10):
                    inferred_type = "categorical"
                else:
                    inferred_type = "text"

    return {
        "name": str(series.name),
        "inferred_type": inferred_type,
        "null_count": null_count,
        "null_percentage": null_percentage,
        "unique_count": unique_count,
        "unique_percentage": unique_percentage,
        "min_value": min_value,
        "max_value": max_value,
    }


def profile_dataframe(
    df: pd.DataFrame,
    filename: str,
    sheet_name: str | None,
    available_sheets: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Compute privacy-safe column profiles, warnings, and a 10-row JSON-safe preview."""
    row_count = int(len(df))
    col_count = int(len(df.columns))
    total_cells = row_count * col_count

    columns_profile: list[dict[str, Any]] = []
    total_missing = 0
    for col_name in df.columns:
        col_prof = _infer_column_profile(df[col_name], row_count)
        total_missing += col_prof["null_count"]
        columns_profile.append(col_prof)

    overall_null_percentage = round((total_missing / total_cells) * 100, 2) if total_cells > 0 else 0.0
    warnings = detect_profile_warnings(df)

    preview_df = df.head(10)
    preview_rows: list[dict[str, Any]] = []
    for _, row in preview_df.iterrows():
        preview_rows.append({str(col): to_json_safe(row[col]) for col in df.columns})

    return {
        "filename": filename,
        "sheet_name": sheet_name,
        "selected_sheet": sheet_name,
        "available_sheets": available_sheets or [],
        "warnings": warnings,
        "row_count": row_count,
        "col_count": col_count,
        "overall_null_percentage": overall_null_percentage,
        "columns": columns_profile,
        "preview_rows": preview_rows,
    }


def profile_file(
    file_path: Path,
    filename: str,
    max_upload_mb: int = 50,
    sheet_name: str | None = None,
    available_sheets: list[dict[str, Any]] | None = None,
    *, reader: ReaderSpec | None = None,
) -> dict[str, Any]:
    """Load and profile a dataset file, optionally targeting a workbook sheet."""
    df, spec = _load_table(file_path, max_upload_mb, sheet_name, reader)
    if not available_sheets and FORMATS[file_path.suffix.lower()].workbook:
        available_sheets = inspect_excel_sheets(file_path)
    profile = profile_dataframe(
        df,
        filename=filename,
        sheet_name=spec.selected_sheet,
        available_sheets=available_sheets,
    )
    from backend.analytics import snapshot
    profile["analytics_json"] = snapshot(df, profile["columns"]).model_dump_json()
    profile["reader"] = spec
    if spec.format == "xls":
        for row in profile["preview_rows"]:
            for key, value in row.items():
                if type(value) is int and abs(value) > 2**53 - 1:
                    row[key] = str(value)
    return profile
