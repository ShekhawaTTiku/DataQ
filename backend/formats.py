"""Local format registry and bounded readers for flat tables."""
from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
import csv
import io
import json
import math
import re

import pandas as pd

from backend.schemas import ReaderSpec


@dataclass(frozen=True)
class Format:
    name: str
    workbook: bool
    cleaned_format: str


FORMATS = {
    "." + name: Format(name, name in {"xls", "xlsx"}, "xlsx" if name in {"xls", "xlsx"} else "csv")
    for name in ("csv", "xlsx", "xls", "txt", "json", "xml", "parquet")
}


class ProfileError(Exception):
    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


def cleaned_filename(filename: str, format_name: str) -> str:
    source = Path(filename)
    spec = FORMATS["." + format_name]
    suffix = source.suffix if format_name == spec.cleaned_format else "." + spec.cleaned_format
    return f"{source.stem}_cleaned{suffix}"


MAX_ROWS = 2_000_000
MAX_COLUMNS = 4096
MAX_CELLS = 12_000_000
MAX_FIELD = 1024 * 1024
MAX_DECODED = 512 * 1024 * 1024
MAX_SOURCE_RECORD = 50 * 1024 * 1024
csv.field_size_limit(max(csv.field_size_limit(), MAX_FIELD))
UNICODE_WS_RE = re.compile(r"[\u00a0\u200b\ufeff\u3000\u2000-\u200a\u202f\u205f]")


def header_base(raw, index: int) -> str:
    name = "" if raw is None else UNICODE_WS_RE.sub(" ", str(raw)).strip()
    return f"Unnamed_{index + 1}" if not name or name.lower().startswith("unnamed:") else name


def check_dimensions(rows: int, columns: int) -> None:
    if rows > MAX_ROWS or columns > MAX_COLUMNS or rows * columns > MAX_CELLS:
        raise ProfileError(413, "Table exceeds the record, column or cell limit. Split it into smaller tables.")


class Budget:
    def __init__(self):
        self.size = 0

    def field(self, value):
        if value is None:
            return
        try:
            size = len(str(value).encode("utf-8"))
        except UnicodeError as exc:
            raise ProfileError(400, "Invalid Unicode text. Save the file as valid UTF-8.") from exc
        if size > MAX_FIELD:
            raise ProfileError(413, "A field exceeds 1 MiB. Shorten the field and upload again.")
        self.size += size
        if self.size > MAX_DECODED:
            raise ProfileError(413, "Decoded table exceeds 512 MiB. Split the file.")


def make_reader(name: str, sheet=None, encoding=None, delimiter=None) -> ReaderSpec:
    spec = FORMATS["." + name]
    return ReaderSpec(format=name, reader_version="1", cleaned_format=spec.cleaned_format, selected_sheet=sheet,
                      encoding=encoding, delimiter=delimiter)


def validate_reader(reader: ReaderSpec, name: str, sheet: str | None) -> None:
    if (reader.format != name or reader.cleaned_format != FORMATS["." + name].cleaned_format
            or reader.selected_sheet != sheet or (FORMATS["." + name].workbook != (sheet is not None))):
        raise ProfileError(409, "Saved reader settings do not match the source. Score the dataset again.")
    if name in {"txt", "csv"}:
        allowed = {"\t", "|", ";", ","} if name == "txt" else {","}
        if reader.encoding not in {"utf-8-sig", "utf-8", "latin-1"} or reader.delimiter not in allowed:
            raise ProfileError(409, "Saved text reader settings are unsupported. Score the dataset again.")
    elif name == "json":
        if reader.encoding != "utf-8-sig" or reader.delimiter is not None:
            raise ProfileError(409, "Saved JSON reader settings are unsupported.")
    elif reader.encoding is not None or reader.delimiter is not None:
        raise ProfileError(409, "Saved reader settings are unsupported.")


def _validated_lines(stream, delimiter: str):
    """Keep CSV's quoted logical records while rejecting stray unescaped quotes."""
    state = "start"
    for line in stream:
        for char in line:
            if char == "\x00":
                raise ProfileError(400, "TXT contains NUL characters. Supply a delimited text file.")
            if state == "quoted":
                if char == '"':
                    state = "closed"
            elif state == "closed":
                if char == '"':
                    state = "quoted"
                elif char == delimiter or char in "\r\n":
                    state = "start"
                else:
                    raise csv.Error("Unexpected character after closing quote")
            elif char == delimiter or char in "\r\n":
                state = "start"
            elif char == '"':
                if state != "start":
                    raise csv.Error("Unexpected quote in unquoted field")
                state = "quoted"
            else:
                state = "plain"
        yield line
    if state == "quoted":
        raise csv.Error("Unterminated quoted field")


def _text_rows(path: Path, encoding: str, delimiter: str, *, collect: bool):
    budget = Budget()
    rows = []
    width = count = 0
    with path.open(encoding=encoding, newline="") as stream:
        for record in csv.reader(_validated_lines(stream, delimiter), delimiter=delimiter, strict=True):
            if not record:
                continue
            if count == 0:
                width = len(record)
                if width < 2:
                    return None
            if len(record) != width:
                return None
            check_dimensions(max(count, 1), width)
            for value in record:
                budget.field(value)
            if collect:
                rows.append(record)
            count += 1
    if count < 2:
        return None
    return rows if collect else True


def read_txt(path: Path, reader: ReaderSpec | None):
    if reader:
        encoding, delimiter = reader.encoding, reader.delimiter
    else:
        # Validate encoding over the full stream before dialect detection.
        encoding = "utf-8-sig"
        try:
            with path.open(encoding=encoding) as stream:
                while stream.read(65536):
                    pass
        except UnicodeDecodeError:
            encoding = "latin-1"
        candidates = []
        over_budget = None
        for candidate in ("\t", "|", ";", ","):
            try:
                if _text_rows(path, encoding, candidate, collect=False):
                    candidates.append(candidate)
            except csv.Error as exc:
                if "field larger" in str(exc):
                    over_budget = ProfileError(413, "A TXT field exceeds the text limit.")
            except ProfileError as exc:
                if exc.status_code == 413:
                    over_budget = exc
                else:
                    raise
        if len(candidates) != 1:
            if not candidates and over_budget:
                raise over_budget
            raise ProfileError(400, "TXT must have a header, data and one consistent tab, pipe, semicolon or comma delimiter.")
        delimiter = candidates[0]
    rows = _text_rows(path, encoding, delimiter, collect=True)
    if rows is None:
        raise ProfileError(400, "TXT has inconsistent records. Supply a consistently delimited table.")
    return pd.DataFrame(rows[1:], columns=rows[0], dtype=object), make_reader("txt", encoding=encoding, delimiter=delimiter)


def _pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result


def _nonfinite(value):
    raise ValueError("nonfinite value")


def json_records(path: Path):
    """Scan a flat array incrementally, bounding each record before decoding."""
    decoder = json.JSONDecoder(object_pairs_hook=_pairs, parse_int=str, parse_float=str, parse_constant=_nonfinite)
    with path.open(encoding="utf-8-sig") as stream:
        def characters():
            while chunk := stream.read(65536):
                yield from chunk

        chars = iter(characters())

        def next_token():
            return next((c for c in chars if c not in " \t\r\n"), None)

        if next_token() != "[":
            raise ProfileError(400, "JSON must be one array of flat objects.")
        token = next_token()
        ordinal = 0
        while token != "]":
            ordinal += 1
            if token != "{":
                raise ProfileError(400, f"JSON record {ordinal} must be a flat object.")
            record_text = io.StringIO(token)
            record_text.seek(0, io.SEEK_END)
            quoted = escaped = False
            field_length = 0
            field_count = 0
            for char in chars:
                record_text.write(char)
                if quoted:
                    field_length += 1
                    if field_length > MAX_FIELD * 6 + 1:
                        raise ProfileError(413, "A JSON field exceeds the text limit.")
                    if escaped:
                        escaped = False
                    elif char == "\\":
                        escaped = True
                    elif char == '"':
                        quoted = False
                elif char == '"':
                    quoted = True
                    field_length = 0
                elif char in "[{":
                    raise ProfileError(400, f"JSON record {ordinal} contains nested data. Supply flat scalar fields.")
                elif char == ":":
                    field_count += 1
                    check_dimensions(ordinal, field_count)
                elif char == "}":
                    break
                if record_text.tell() > MAX_SOURCE_RECORD:
                    raise ProfileError(413, "JSON record exceeds the source limit.")
            try:
                record = decoder.decode(record_text.getvalue())
            except (ValueError, UnicodeError) as exc:
                raise ProfileError(400, f"JSON record {ordinal} has invalid syntax, duplicate keys or nonfinite values.") from exc
            yield record
            token = next_token()
            if token == "]":
                break
            if token != ",":
                raise ProfileError(400, f"JSON record {ordinal} must be followed by a comma or array end.")
            token = next_token()
            if token == "]":
                raise ProfileError(400, "JSON has a trailing comma.")
        if next_token() is not None:
            raise ProfileError(400, "JSON has trailing content. Supply just one array.")


def xml_records(stream):
    from defusedxml.ElementTree import iterparse

    stack = []
    record = {}
    record_tag = None
    ordinal = 0
    budget = Budget()
    previous = None
    # Namespace declarations are rejected even when unused.
    for event, element in iterparse(stream, events=("start", "end", "start-ns"),
                                    forbid_dtd=True, forbid_entities=True, forbid_external=True):
        if previous is not None:
            ended, parent, depth = previous
            if depth > 1 and (ended.tail or "").strip():
                raise ProfileError(400, f"XML record {ordinal or 1} contains mixed content.")
            if depth == 2:
                parent.remove(ended)
            previous = None
        if event == "start-ns":
            raise ProfileError(400, "XML namespaces are unsupported. Supply simple record elements.")
        if event == "start":
            stack.append(element)
            if len(stack) == 2:
                ordinal += 1
                check_dimensions(ordinal, 0)
                record = {}
                record_tag = record_tag or element.tag
                if element.tag != record_tag:
                    raise ProfileError(400, f"XML record {ordinal} has a different record element.")
            if element.attrib or len(stack) > 3:
                raise ProfileError(400, f"XML record {ordinal or 1} must contain simple scalar fields without attributes.")
        else:
            depth = len(stack)
            if depth < 3 and (element.text or "").strip():
                raise ProfileError(400, f"XML record {ordinal or 1} contains mixed content.")
            if depth == 3:
                if element.tag in record:
                    raise ProfileError(400, f"XML record {ordinal} contains a repeated field.")
                budget.field(element.tag)
                budget.field(element.text)
                record[element.tag] = element.text
                check_dimensions(ordinal, len(record))
            if depth == 2:
                yield record
            previous = (element, stack[-2] if depth > 1 else None, depth)
            stack.pop()


def _records_dataframe(records):
    budget = Budget()
    keys = {}
    cleaned_keys = set()
    rows = []
    for ordinal, record in enumerate(records, 1):
        for key, value in record.items():
            if not UNICODE_WS_RE.sub(" ", key).strip():
                raise ProfileError(400, f"Record {ordinal} contains a blank field name.")
            if key not in keys:
                budget.field(key)
                cleaned = header_base(key, len(keys))
                if cleaned in cleaned_keys:
                    raise ProfileError(400, f"Record {ordinal} contains field names that collide after header cleanup.")
                cleaned_keys.add(cleaned)
                keys[key] = None
                check_dimensions(ordinal, len(keys))
            budget.field(value)
        check_dimensions(ordinal, len(keys))
        rows.append(record)
    if not rows or not keys:
        raise ProfileError(400, "The table has no populated schema or records. Supply at least one field and row.")
    return pd.DataFrame({key: [row.get(key) for row in rows] for key in keys}, dtype=object)


def read_parquet(path: Path):
    import pyarrow as pa
    import pyarrow.parquet as pq

    budget = Budget()
    with path.open("rb") as stream:
        with pq.ParquetFile(stream, arrow_extensions_enabled=False, page_checksum_verification=True,
                            thrift_string_size_limit=16 * 1024 * 1024, thrift_container_size_limit=100_000,
                            schema_depth_limit=8, pre_buffer=False) as file:
            schema, metadata = file.schema_arrow, file.metadata
            check_dimensions(metadata.num_rows, len(schema))
            if not schema.names or len(set(schema.names)) != len(schema.names):
                raise ProfileError(400, "Parquet must have unique field names.")
            if len({header_base(name, index) for index, name in enumerate(schema.names)}) != len(schema.names):
                raise ProfileError(400, "Parquet field names collide after header cleanup. Supply unique names.")
            allowed_logical = {"NONE", "STRING", "INT", "DECIMAL", "DATE", "TIMESTAMP", "UNKNOWN", "FLOAT16"}
            if any(file.schema.column(index).logical_type.type not in allowed_logical for index in range(len(file.schema))):
                raise ProfileError(400, "Parquet contains unsupported logical types. Export flat scalar columns.")
            for field in schema:
                if field.metadata and b"ARROW:extension:name" in field.metadata:
                    raise ProfileError(400, "Parquet extension types are unsupported. Export flat scalar columns.")
                kind = field.type
                if pa.types.is_dictionary(kind):
                    kind = kind.value_type
                if not any(test(kind) for test in (pa.types.is_null, pa.types.is_boolean, pa.types.is_integer,
                           pa.types.is_floating, pa.types.is_decimal, pa.types.is_string, pa.types.is_large_string,
                           pa.types.is_date, pa.types.is_timestamp)):
                    raise ProfileError(400, "Parquet contains an unsupported field type. Export flat scalar columns.")
                budget.field(field.name)
            total_size = 0
            for index in range(metadata.num_row_groups):
                group = metadata.row_group(index)
                for col_index in range(group.num_columns):
                    column = group.column(col_index)
                    if column.file_path:
                        raise ProfileError(400, "External Parquet column files are unsupported. Supply one self-contained file.")
                    total_size += column.total_uncompressed_size
            if total_size > MAX_DECODED:
                raise ProfileError(413, "Expanded Parquet data exceeds 512 MiB. Split the table.")
            data = {name: [] for name in schema.names}
            row_count = 0
            decoded_bytes = 0
            for batch in file.iter_batches(batch_size=16384, use_threads=False):
                decoded_bytes += batch.nbytes
                if decoded_bytes > MAX_DECODED:
                    raise ProfileError(413, "Decoded Parquet data exceeds 512 MiB. Split the table.")
                row_count += batch.num_rows
                check_dimensions(row_count, len(schema))
                for index, key in enumerate(schema.names):
                    for value in batch.column(index).to_pylist():
                        if isinstance(value, float):
                            if math.isinf(value):
                                raise ProfileError(400, "Parquet contains infinite values. Supply finite numbers.")
                            if math.isnan(value):
                                value = None
                        elif value is not None and not isinstance(value, (bool, str)):
                            value = value.isoformat() if hasattr(value, "isoformat") else str(value)
                        budget.field(value)
                        data[key].append(value)
    return pd.DataFrame(data, dtype=object)


def open_xls(path: Path):
    import xlrd
    book = xlrd.open_workbook(path, on_demand=True, ragged_rows=True)
    try:
        for index in range(book.nsheets):
            sheet = book.sheet_by_index(index)
            check_dimensions(max(0, sheet.nrows - 1), sheet.ncols)
            budget = Budget()
            for row in sheet.get_rows():
                for cell in row:
                    budget.field(cell.value)
            book.unload_sheet(index)
        book.release_resources()
        # Pandas needs rectangular rows so a blank trailing header is preserved.
        return pd.ExcelFile(xlrd.open_workbook(path, on_demand=True), engine="xlrd")
    except Exception:
        book.release_resources()
        raise


def read_new(path: Path, name: str, reader: ReaderSpec | None):
    try:
        if name == "txt":
            return read_txt(path, reader)
        if name == "json":
            # A schema or size error can interrupt iteration at a yield. Release
            # the handle before Windows tries to unlink the staged upload.
            with closing(json_records(path)) as records:
                return _records_dataframe(records), make_reader(name, encoding="utf-8-sig")
        if name == "xml":
            with path.open("rb") as stream, closing(xml_records(stream)) as records:
                return _records_dataframe(records), make_reader(name)
        return read_parquet(path), make_reader(name)
    except ProfileError:
        raise
    except Exception as exc:
        raise ProfileError(400, f"Could not read {name.upper()}. Supply a valid flat table in this format.") from exc
