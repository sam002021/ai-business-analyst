import json
import re
import sqlite3
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import openpyxl
import pandas as pd

from ..config import UPLOADS_DIR
from ..db import get_meta_conn, utc_now
from ..security import sanitize_identifier


def _is_date_series(series: pd.Series) -> Tuple[bool, Optional[pd.Series]]:
    if pd.api.types.is_datetime64_any_dtype(series):
        return True, pd.to_datetime(series, errors="coerce")
    if series.dtype == object or str(series.dtype) == "string":
        non_null = series.dropna().astype(str).str.strip()
        if len(non_null) == 0:
            return False, None
        sample = non_null.head(200)
        # Reject pure numbers
        numeric_like = sample.str.match(r"^-?\d+(\.\d+)?$").mean()
        if numeric_like > 0.5:
            return False, None
        parsed = pd.to_datetime(sample, errors="coerce", format="mixed")
        if parsed.notna().mean() >= 0.80:
            full_parsed = pd.to_datetime(series, errors="coerce", format="mixed")
            return True, full_parsed
    return False, None


def _detect_inconsistent_formatting(series: pd.Series, col_type: str) -> List[str]:
    warnings = []
    non_null = series.dropna()
    if len(non_null) == 0:
        return warnings
    if col_type in ("categorical", "text"):
        s_str = non_null.astype(str)
        # Check leading/trailing whitespace
        ws_count = int((s_str != s_str.str.strip()).sum())
        if ws_count > 0:
            warnings.append(f"{ws_count} values have leading/trailing whitespace")
        # Check case inconsistency (e.g. 'North' vs 'north')
        stripped = s_str.str.strip()
        unique_exact = stripped.nunique()
        unique_lower = stripped.str.lower().nunique()
        if unique_exact > unique_lower:
            warnings.append(f"Case inconsistency detected ({unique_exact} variants vs {unique_lower} normalized)")
        # Check numeric strings with currency/commas
        if stripped.str.match(r"^[$€£₹]?\s*-?\d{1,3}(,\d{3})*(\.\d+)?$").mean() > 0.7:
            warnings.append("Numeric values stored as formatted text (currency/commas)")
    elif col_type == "date":
        s_str = non_null.astype(str).str.strip()
        patterns = set()
        for val in s_str.head(100):
            if re.match(r"^\d{4}-\d{2}-\d{2}", val):
                patterns.add("ISO-YYYY-MM-DD")
            elif re.match(r"^\d{2}/\d{2}/\d{4}", val):
                patterns.add("MM/DD/YYYY")
            elif re.match(r"^\d{2}-\d{2}-\d{4}", val):
                patterns.add("DD-MM-YYYY")
        if len(patterns) > 1:
            warnings.append(f"Mixed date formats detected: {', '.join(sorted(patterns))}")
    return warnings


def _detect_outliers(series: pd.Series) -> int:
    num = pd.to_numeric(series, errors="coerce").dropna()
    if len(num) < 8:
        return 0
    q1 = float(num.quantile(0.25))
    q3 = float(num.quantile(0.75))
    iqr = q3 - q1
    if iqr == 0:
        return 0
    lower = q1 - 1.5 * iqr
    upper = q3 + 1.5 * iqr
    return int(((num < lower) | (num > upper)).sum())


def profile_dataframe(df: pd.DataFrame, sheet_name: str, table_name: str) -> Dict[str, Any]:
    total_rows = int(len(df))
    total_cols = int(len(df.columns))
    duplicate_rows = int(df.duplicated().sum()) if total_rows > 0 else 0

    columns_info: List[Dict[str, Any]] = []
    type_dist: Dict[str, int] = {"numeric": 0, "date": 0, "categorical": 0, "identifier": 0, "boolean": 0, "text": 0}
    warnings: List[str] = []
    total_cells = max(total_rows * max(total_cols, 1), 1)
    total_nulls = 0
    inconsistent_cols = 0
    total_outliers = 0
    pk_candidates: List[str] = []

    used_names: Dict[str, int] = {}
    cleaned_df = pd.DataFrame()

    for orig_col in df.columns:
        base_clean = sanitize_identifier(orig_col)
        if base_clean in used_names:
            used_names[base_clean] += 1
            clean_col = f"{base_clean}_{used_names[base_clean]}"
        else:
            used_names[base_clean] = 0
            clean_col = base_clean

        series = df[orig_col]
        null_count = int(series.isna().sum())
        total_nulls += null_count
        null_pct = round((null_count / total_rows) * 100, 2) if total_rows > 0 else 0.0
        unique_count = int(series.nunique(dropna=True))

        # Infer semantic type
        col_type = "text"
        is_date, parsed_dates = _is_date_series(series)
        if pd.api.types.is_bool_dtype(series):
            col_type = "boolean"
        elif is_date and parsed_dates is not None:
            col_type = "date"
        elif pd.api.types.is_numeric_dtype(series):
            # Check if integer ID-like
            name_lower = clean_col.lower()
            is_id_name = (
                name_lower == "id"
                or name_lower.endswith("_id")
                or name_lower.endswith("_key")
                or name_lower.endswith("_code")
                or name_lower.startswith("id_")
            )
            if is_id_name and unique_count == total_rows and total_rows > 5:
                col_type = "identifier"
            else:
                col_type = "numeric"
        else:
            name_lower = clean_col.lower()
            is_id_name = (
                name_lower == "id"
                or name_lower.endswith("_id")
                or name_lower.endswith("_key")
                or name_lower.endswith("_code")
            )
            if is_id_name or (total_rows > 10 and unique_count == total_rows and series.astype(str).str.len().mean() < 40):
                col_type = "identifier"
            elif total_rows > 0 and (unique_count <= 50 or (unique_count / max(total_rows, 1)) <= 0.35):
                col_type = "categorical"
            else:
                col_type = "text"

        type_dist[col_type] = type_dist.get(col_type, 0) + 1

        # Primary key candidate detection
        is_pk = False
        if total_rows > 0 and null_count == 0 and unique_count == total_rows:
            if col_type == "identifier" or clean_col.endswith("id") or clean_col.endswith("code"):
                is_pk = True
                pk_candidates.append(clean_col)

        col_warnings = _detect_inconsistent_formatting(series, col_type)
        if col_warnings:
            inconsistent_cols += 1
            for w in col_warnings:
                warnings.append(f"Column '{orig_col}': {w}")

        if null_pct > 15:
            warnings.append(f"Column '{orig_col}' has {null_pct}% missing values")

        outlier_count = 0
        stats: Dict[str, Any] = {}
        if col_type == "numeric":
            num = pd.to_numeric(series, errors="coerce").dropna()
            outlier_count = _detect_outliers(series)
            total_outliers += outlier_count
            if len(num) > 0:
                stats = {
                    "min": round(float(num.min()), 4),
                    "max": round(float(num.max()), 4),
                    "mean": round(float(num.mean()), 4),
                    "median": round(float(num.median()), 4),
                    "std": round(float(num.std(ddof=0)), 4) if len(num) > 1 else 0.0,
                }
        elif col_type == "date" and parsed_dates is not None:
            valid_d = parsed_dates.dropna()
            if len(valid_d) > 0:
                stats = {
                    "min_date": valid_d.min().strftime("%Y-%m-%d"),
                    "max_date": valid_d.max().strftime("%Y-%m-%d"),
                }
        elif col_type == "categorical":
            top_vals = series.dropna().astype(str).value_counts().head(5).to_dict()
            stats = {"top_values": {str(k): int(v) for k, v in top_vals.items()}}

        # Prepare analytical SQLite column values (preserving original dataset untouched on disk)
        if col_type == "date" and parsed_dates is not None:
            cleaned_df[clean_col] = parsed_dates.dt.strftime("%Y-%m-%d")
        elif col_type == "numeric":
            cleaned_df[clean_col] = pd.to_numeric(series, errors="coerce")
        else:
            cleaned_df[clean_col] = series.where(series.notna(), None)

        columns_info.append(
            {
                "name": clean_col,
                "original_name": str(orig_col),
                "type": col_type,
                "null_count": null_count,
                "null_pct": null_pct,
                "unique_count": unique_count,
                "is_primary_key": is_pk,
                "outlier_count": outlier_count,
                "warnings": col_warnings,
                "stats": stats,
            }
        )

    if duplicate_rows > 0:
        dup_pct = round((duplicate_rows / max(total_rows, 1)) * 100, 2)
        warnings.append(f"{duplicate_rows} duplicate rows detected ({dup_pct}% of records)")

    # Quality Score (0-100)
    completeness_score = max(0.0, 100.0 - (total_nulls / total_cells) * 100.0)
    uniqueness_score = max(0.0, 100.0 - (duplicate_rows / max(total_rows, 1)) * 100.0)
    consistency_score = max(0.0, 100.0 - (inconsistent_cols / max(total_cols, 1)) * 40.0)
    outlier_rate = total_outliers / max(total_rows * max(type_dist["numeric"], 1), 1)
    outlier_score = max(0.0, 100.0 - min(outlier_rate * 100.0, 25.0))
    quality_score = round(
        0.40 * completeness_score + 0.25 * uniqueness_score + 0.20 * consistency_score + 0.15 * outlier_score,
        1,
    )

    return {
        "sheet_name": sheet_name,
        "table_name": table_name,
        "total_records": total_rows,
        "total_columns": total_cols,
        "missing_values": total_nulls,
        "null_percentage": round((total_nulls / total_cells) * 100, 2),
        "duplicate_records": duplicate_rows,
        "data_type_distribution": type_dist,
        "primary_key_candidate": pk_candidates[0] if pk_candidates else None,
        "outlier_count": total_outliers,
        "quality_score": quality_score,
        "warnings": warnings[:25],
        "columns": columns_info,
        "_cleaned_df": cleaned_df,
    }


def detect_table_relationships(workspace_id: int) -> List[Dict[str, Any]]:
    with get_meta_conn() as conn:
        rows = conn.execute(
            "SELECT id, table_name, sheet_name, columns_json FROM dataset_tables WHERE workspace_id = ?",
            (workspace_id,),
        ).fetchall()

    tables = []
    for r in rows:
        tables.append(
            {
                "table_name": r["table_name"],
                "sheet_name": r["sheet_name"],
                "columns": json.loads(r["columns_json"]),
            }
        )

    relationships: List[Dict[str, Any]] = []
    for i in range(len(tables)):
        for j in range(i + 1, len(tables)):
            t1, t2 = tables[i], tables[j]
            cols1 = {c["name"]: c for c in t1["columns"]}
            cols2 = {c["name"]: c for c in t2["columns"]}
            common = set(cols1.keys()) & set(cols2.keys())
            for col in sorted(common):
                c1, c2 = cols1[col], cols2[col]
                if (
                    c1["type"] == "identifier"
                    or c2["type"] == "identifier"
                    or col.endswith("_id")
                    or col.endswith("_code")
                    or col == "id"
                ):
                    relationships.append(
                        {
                            "from_table": t1["table_name"],
                            "to_table": t2["table_name"],
                            "join_column": col,
                            "relationship_type": "key_match",
                        }
                    )
    return relationships


def _read_uploaded_sheets(file_path: Path, ext: str) -> Dict[str, pd.DataFrame]:
    sheets: Dict[str, pd.DataFrame] = {}
    if ext == ".csv":
        for enc in ("utf-8-sig", "utf-8", "latin-1"):
            try:
                df = pd.read_csv(file_path, encoding=enc)
                sheets["data"] = df
                break
            except UnicodeDecodeError:
                continue
        if "data" not in sheets:
            sheets["data"] = pd.read_csv(file_path, encoding="utf-8", errors="replace")
    elif ext in (".xlsx", ".xls"):
        engine = "openpyxl" if ext == ".xlsx" else "xlrd"
        xl = pd.ExcelFile(file_path, engine=engine)
        for sheet_name in xl.sheet_names:
            df = xl.parse(sheet_name)
            if not df.empty or len(df.columns) > 0:
                sheets[str(sheet_name)] = df
    return sheets


def ingest_file(workspace_id: int, original_filename: str, content_bytes: bytes) -> Dict[str, Any]:
    ext = Path(original_filename).suffix.lower()
    safe_stem = sanitize_identifier(Path(original_filename).stem)
    unique_prefix = uuid.uuid4().hex[:8]
    stored_filename = f"ws{workspace_id}_{unique_prefix}_{safe_stem}{ext}"
    stored_path = UPLOADS_DIR / stored_filename
    # Save original file untouched
    stored_path.write_bytes(content_bytes)

    sheets = _read_uploaded_sheets(stored_path, ext)
    if not sheets:
        raise ValueError("No readable worksheets or tables found in uploaded file.")

    with get_meta_conn() as conn:
        ws_row = conn.execute("SELECT db_path FROM workspaces WHERE id = ?", (workspace_id,)).fetchone()
        if not ws_row:
            raise ValueError("Workspace not found.")
        ws_db_path = ws_row["db_path"]

    # Check existing table names in workspace to avoid collisions
    with get_meta_conn() as conn:
        existing_tables = {
            r["table_name"]
            for r in conn.execute("SELECT table_name FROM dataset_tables WHERE workspace_id = ?", (workspace_id,)).fetchall()
        }

    profiles: List[Dict[str, Any]] = []
    ana_conn = sqlite3.connect(ws_db_path)
    try:
        for sheet_name, df in sheets.items():
            base_tbl = sanitize_identifier(f"{safe_stem}_{sheet_name}" if len(sheets) > 1 else safe_stem)
            tbl_name = base_tbl
            suffix = 2
            while tbl_name in existing_tables:
                tbl_name = f"{base_tbl}_{suffix}"
                suffix += 1
            existing_tables.add(tbl_name)

            prof = profile_dataframe(df, sheet_name, tbl_name)
            cleaned_df: pd.DataFrame = prof.pop("_cleaned_df")
            cleaned_df.to_sql(tbl_name, ana_conn, if_exists="replace", index=False)
            profiles.append(prof)
        ana_conn.commit()
    finally:
        ana_conn.close()

    avg_quality = round(sum(p["quality_score"] for p in profiles) / max(len(profiles), 1), 1)
    aggregate_profiling = {
        "sheets": profiles,
        "total_records": sum(p["total_records"] for p in profiles),
        "total_columns": sum(p["total_columns"] for p in profiles),
        "missing_values": sum(p["missing_values"] for p in profiles),
        "duplicate_records": sum(p["duplicate_records"] for p in profiles),
        "quality_score": avg_quality,
    }

    with get_meta_conn() as conn:
        cur = conn.execute(
            """
            INSERT INTO datasets (workspace_id, original_filename, stored_path, file_type, file_size_bytes, quality_score, profiling_json, relationships_json, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, '[]', ?)
            """,
            (
                workspace_id,
                original_filename,
                str(stored_path),
                ext.lstrip("."),
                len(content_bytes),
                avg_quality,
                json.dumps(aggregate_profiling),
                utc_now(),
            ),
        )
        dataset_id = cur.lastrowid

        for p in profiles:
            conn.execute(
                """
                INSERT INTO dataset_tables (dataset_id, workspace_id, sheet_name, table_name, row_count, col_count, columns_json, primary_key_candidate, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    dataset_id,
                    workspace_id,
                    p["sheet_name"],
                    p["table_name"],
                    p["total_records"],
                    p["total_columns"],
                    json.dumps(p["columns"]),
                    p["primary_key_candidate"],
                    utc_now(),
                ),
            )

    relationships = detect_table_relationships(workspace_id)
    with get_meta_conn() as conn:
        conn.execute(
            "UPDATE datasets SET relationships_json = ? WHERE id = ?",
            (json.dumps(relationships), dataset_id),
        )

    return {
        "dataset_id": dataset_id,
        "original_filename": original_filename,
        "quality_score": avg_quality,
        "sheets": profiles,
        "relationships": relationships,
    }


def get_workspace_schema(workspace_id: int) -> List[Dict[str, Any]]:
    with get_meta_conn() as conn:
        rows = conn.execute(
            """
            SELECT dt.*, d.original_filename, d.quality_score
            FROM dataset_tables dt
            JOIN datasets d ON d.id = dt.dataset_id
            WHERE dt.workspace_id = ?
            ORDER BY dt.id ASC
            """,
            (workspace_id,),
        ).fetchall()
    result = []
    for r in rows:
        result.append(
            {
                "table_id": r["id"],
                "dataset_id": r["dataset_id"],
                "original_filename": r["original_filename"],
                "sheet_name": r["sheet_name"],
                "table_name": r["table_name"],
                "row_count": r["row_count"],
                "col_count": r["col_count"],
                "primary_key_candidate": r["primary_key_candidate"],
                "quality_score": r["quality_score"],
                "columns": json.loads(r["columns_json"]),
            }
        )
    return result


def load_table_dataframe(
    workspace_id: int,
    table_name: str,
    filters: Optional[Dict[str, Any]] = None,
) -> pd.DataFrame:
    schema = get_workspace_schema(workspace_id)
    table_meta = next((t for t in schema if t["table_name"] == table_name), None)
    if not table_meta:
        raise ValueError(f"Table '{table_name}' not found in workspace.")

    with get_meta_conn() as conn:
        ws = conn.execute("SELECT db_path FROM workspaces WHERE id = ?", (workspace_id,)).fetchone()
        if not ws:
            raise ValueError("Workspace not found.")

    conn = sqlite3.connect(ws["db_path"])
    try:
        df = pd.read_sql_query(f'SELECT * FROM "{table_name}"', conn)
    finally:
        conn.close()

    if filters:
        date_col = next((c["name"] for c in table_meta["columns"] if c["type"] == "date"), None)
        if date_col and date_col in df.columns:
            if filters.get("date_from"):
                df = df[df[date_col].astype(str) >= str(filters["date_from"])]
            if filters.get("date_to"):
                df = df[df[date_col].astype(str) <= str(filters["date_to"])]

        col_names = {c["name"] for c in table_meta["columns"]}
        for k, v in filters.items():
            if k in ("date_from", "date_to") or v is None or v == "" or v == "All":
                continue
            if k in col_names:
                df = df[df[k].astype(str) == str(v)]
    return df


def drop_workspace_table(workspace_id: int, table_name: str) -> Dict[str, Any]:
    with get_meta_conn() as conn:
        row = conn.execute(
            """
            SELECT dt.id, dt.dataset_id, dt.table_name, w.db_path
            FROM dataset_tables dt
            JOIN datasets d ON d.id = dt.dataset_id
            JOIN workspaces w ON w.id = d.workspace_id
            WHERE d.workspace_id = ? AND dt.table_name = ?
            """,
            (workspace_id, table_name),
        ).fetchone()
        if not row:
            raise ValueError(f"Table '{table_name}' not found in workspace.")

        ws_conn = sqlite3.connect(row["db_path"])
        try:
            ws_conn.execute(f'DROP TABLE IF EXISTS "{table_name}"')
            ws_conn.commit()
        finally:
            ws_conn.close()

        conn.execute("DELETE FROM dataset_tables WHERE id = ?", (row["id"],))
        remaining = conn.execute(
            "SELECT COUNT(*) AS c FROM dataset_tables WHERE dataset_id = ?", (row["dataset_id"],)
        ).fetchone()["c"]
        if remaining == 0:
            conn.execute("DELETE FROM datasets WHERE id = ?", (row["dataset_id"],))

    return {"dropped": table_name, "dataset_removed": remaining == 0}
