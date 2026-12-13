import json
import re
import sqlite3
import time
from typing import Any, Dict, List, Optional, Tuple

import httpx

from ..config import DEFAULT_SQL_ROW_LIMIT, GEMINI_API_KEY, GEMINI_MODEL
from ..db import get_meta_conn, utc_now
from ..security import sqlite_readonly_authorizer, validate_readonly_sql
from .ingestion import detect_table_relationships, get_workspace_schema


def execute_readonly_sql(
    workspace_id: int,
    sql: str,
    natural_language: Optional[str] = None,
    row_limit: int = DEFAULT_SQL_ROW_LIMIT,
    log_history: bool = True,
) -> Dict[str, Any]:
    is_valid, err = validate_readonly_sql(sql)
    if not is_valid:
        if log_history:
            _record_query_history(workspace_id, natural_language, sql, 0.0, 0, "error", err)
        return {"ok": False, "error": err, "columns": [], "rows": [], "row_count": 0, "execution_ms": 0.0}

    with get_meta_conn() as conn:
        ws = conn.execute("SELECT db_path FROM workspaces WHERE id = ?", (workspace_id,)).fetchone()
        if not ws:
            return {"ok": False, "error": "Workspace not found.", "columns": [], "rows": [], "row_count": 0, "execution_ms": 0.0}
        db_path = ws["db_path"]

    cleaned_sql = sql.strip().rstrip(";")
    start = time.perf_counter()
    try:
        # Open in read-only URI mode when file exists
        ana_conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        ana_conn.row_factory = sqlite3.Row
        ana_conn.execute("PRAGMA query_only = ON;")
        ana_conn.set_authorizer(sqlite_readonly_authorizer)
        deadline = time.perf_counter() + 2.0
        ana_conn.set_progress_handler(lambda: 1 if time.perf_counter() > deadline else 0, 10000)
        try:
            cur = ana_conn.execute(cleaned_sql)
            cols = [desc[0] for desc in cur.description] if cur.description else []
            fetched = cur.fetchmany(row_limit + 1)
            truncated = len(fetched) > row_limit
            rows = [dict(r) for r in fetched[:row_limit]]
        finally:
            ana_conn.close()
        elapsed_ms = round((time.perf_counter() - start) * 1000.0, 2)
        if log_history:
            _record_query_history(workspace_id, natural_language, cleaned_sql, elapsed_ms, len(rows), "success", None)
        return {
            "ok": True,
            "columns": cols,
            "rows": rows,
            "row_count": len(rows),
            "truncated": truncated,
            "execution_ms": elapsed_ms,
            "sql": cleaned_sql,
        }
    except Exception as exc:
        elapsed_ms = round((time.perf_counter() - start) * 1000.0, 2)
        err_msg = str(exc)
        if log_history:
            _record_query_history(workspace_id, natural_language, cleaned_sql, elapsed_ms, 0, "error", err_msg)
        return {
            "ok": False,
            "error": err_msg,
            "columns": [],
            "rows": [],
            "row_count": 0,
            "execution_ms": elapsed_ms,
            "sql": cleaned_sql,
        }


def _record_query_history(
    workspace_id: int,
    natural_language: Optional[str],
    sql_text: str,
    execution_ms: float,
    row_count: int,
    status: str,
    error_message: Optional[str],
):
    with get_meta_conn() as conn:
        conn.execute(
            """
            INSERT INTO query_history (workspace_id, natural_language, sql_text, execution_ms, row_count, status, error_message, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (workspace_id, natural_language, sql_text, execution_ms, row_count, status, error_message, utc_now()),
        )


def explain_sql(sql: str) -> str:
    s = " ".join(sql.strip().split())
    upper = s.upper()
    parts = []
    if upper.startswith("WITH "):
        parts.append("Uses a Common Table Expression (CTE) to pre-aggregate intermediate metrics.")
    # Tables
    tables = re.findall(r'(?:FROM|JOIN)\s+"?([a-zA-Z0-9_]+)"?', s, flags=re.IGNORECASE)
    if tables:
        parts.append(f"Reads data from table(s): {', '.join(dict.fromkeys(tables))}.")
    if " JOIN " in upper:
        parts.append("Combines related tables using a relational JOIN on matching keys.")
    if "WHERE " in upper:
        parts.append("Applies row-level filtering conditions before aggregation.")
    if any(fn in upper for fn in ("SUM(", "AVG(", "COUNT(", "MIN(", "MAX(")):
        parts.append("Computes summary aggregations across the selected records.")
    if "OVER (" in upper or "LAG(" in upper or "LEAD(" in upper or "ROW_NUMBER(" in upper:
        parts.append("Uses SQL window functions for period-over-period or ranking calculations.")
    if "GROUP BY " in upper:
        gb = re.search(r"GROUP BY\s+(.+?)(?:HAVING|ORDER BY|LIMIT|$)", s, flags=re.IGNORECASE)
        if gb:
            parts.append(f"Groups results by {gb.group(1).strip()}.")
    if "ORDER BY " in upper:
        ob = re.search(r"ORDER BY\s+(.+?)(?:LIMIT|$)", s, flags=re.IGNORECASE)
        if ob:
            parts.append(f"Sorts output by {ob.group(1).strip()}.")
    if "LIMIT " in upper:
        lm = re.search(r"LIMIT\s+(\d+)", s, flags=re.IGNORECASE)
        if lm:
            parts.append(f"Limits the result set to {lm.group(1)} rows.")
    return " ".join(parts) if parts else "Executes a read-only SELECT query against the analytical database."


def _pick_column(columns: List[Dict[str, Any]], candidates: List[str], req_type: Optional[str] = None) -> Optional[str]:
    for cand in candidates:
        for c in columns:
            if c["name"] == cand and (req_type is None or c["type"] == req_type):
                return c["name"]
    for cand in candidates:
        for c in columns:
            if cand in c["name"] and (req_type is None or c["type"] == req_type):
                return c["name"]
    return None


def _try_gemini_nl_to_sql(question: str, schema: List[Dict[str, Any]], relationships: List[Dict[str, Any]]) -> Optional[str]:
    if not GEMINI_API_KEY:
        return None
    schema_summary = []
    for t in schema:
        cols = ", ".join(f"{c['name']} ({c['type']})" for c in t["columns"])
        schema_summary.append(f"Table {t['table_name']} ({t['row_count']} rows): {cols}")
    rel_summary = ", ".join(
        f"{r['from_table']}.{r['join_column']} = {r['to_table']}.{r['join_column']}" for r in relationships
    )
    prompt = (
        "You are a SQLite SQL expert. Generate ONLY a single valid read-only SQLite SELECT or WITH query "
        "(no markdown, no explanation, no semicolon) for the user's question.\n"
        f"Schema:\n" + "\n".join(schema_summary) + "\n"
        + (f"Relationships: {rel_summary}\n" if rel_summary else "")
        + f"Question: {question}"
    )
    try:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{GEMINI_MODEL}:generateContent?key={GEMINI_API_KEY}"
        resp = httpx.post(
            url,
            json={"contents": [{"parts": [{"text": prompt}]}]},
            timeout=15.0,
        )
        if resp.status_code == 200:
            data = resp.json()
            text = data["candidates"][0]["content"]["parts"][0]["text"].strip()
            text = re.sub(r"^```sql\s*|\s*```$", "", text, flags=re.IGNORECASE | re.MULTILINE).strip()
            ok, _ = validate_readonly_sql(text)
            if ok:
                return text
    except Exception:
        pass
    return None


def nl_to_sql(workspace_id: int, question: str, preferred_table: Optional[str] = None) -> Dict[str, Any]:
    schema = get_workspace_schema(workspace_id)
    if not schema:
        return {"ok": False, "error": "No datasets uploaded in this workspace.", "sql": "", "explanation": ""}

    relationships = detect_table_relationships(workspace_id)

    # Try Gemini API if configured
    gemini_sql = _try_gemini_nl_to_sql(question, schema, relationships)
    if gemini_sql:
        return {"ok": True, "sql": gemini_sql, "explanation": explain_sql(gemini_sql), "engine": "gemini"}

    # Deterministic grounded NL-to-SQL engine
    q = question.lower()

    # Select best matching table
    target = None
    if preferred_table:
        target = next((t for t in schema if t["table_name"] == preferred_table), None)
    if not target:
        best_score = -1
        for t in schema:
            score = 0
            t_words = set(t["table_name"].split("_"))
            for w in t_words:
                if w in q:
                    score += 5
            for c in t["columns"]:
                if c["name"].replace("_", " ") in q or c["name"] in q:
                    score += 3
            if any(k in q for k in ("revenue", "sales", "order", "product", "region", "profit")) and any(
                "revenue" in c["name"] or "sales" in c["name"] or "amount" in c["name"] for c in t["columns"]
            ):
                score += 4
            if any(k in q for k in ("backlog", "ticket", "workload", "processing", "resolution")) and any(
                "backlog" in c["name"] or "processing" in c["name"] or "status" in c["name"] or "ticket" in c["name"]
                for c in t["columns"]
            ):
                score += 4
            if any(k in q for k in ("churn", "customer", "retention", "ltv", "segment")) and any(
                "customer" in c["name"] or "churn" in c["name"] for c in t["columns"]
            ):
                score += 4
            if score > best_score:
                best_score = score
                target = t
    if not target:
        target = schema[0]

    cols = target["columns"]
    tbl = target["table_name"]

    date_col = _pick_column(cols, ["order_date", "date", "created_at", "transaction_date", "month"], "date")
    if not date_col:
        date_col = next((c["name"] for c in cols if c["type"] == "date"), None)

    rev_col = _pick_column(cols, ["revenue", "net_revenue", "sales", "total_amount", "amount", "price"], "numeric")
    profit_col = _pick_column(cols, ["profit", "net_profit", "gross_profit", "margin"], "numeric")
    cost_col = _pick_column(cols, ["cost", "expense", "cogs", "spend"], "numeric")
    qty_col = _pick_column(cols, ["quantity", "qty", "units", "orders", "workload"], "numeric")
    proc_col = _pick_column(cols, ["processing_time", "resolution_hours", "duration", "cycle_time", "handle_time"], "numeric")
    order_id_col = _pick_column(cols, ["order_id", "transaction_id", "ticket_id", "id"])
    cust_id_col = _pick_column(cols, ["customer_id", "client_id", "account_id"])
    region_col = _pick_column(cols, ["region", "country", "state", "territory", "area", "market"])
    prod_col = _pick_column(cols, ["product", "product_name", "sku", "item"])
    cat_col = _pick_column(cols, ["category", "department", "business_unit", "segment", "channel"])
    status_col = _pick_column(cols, ["status", "state", "resolution_status"])
    churn_col = _pick_column(cols, ["churn", "is_churned", "churn_risk", "at_risk"])

    # Determine primary metric expression
    metric_col = rev_col
    metric_label = "total_revenue"
    metric_expr = f"ROUND(SUM(COALESCE({rev_col}, 0)), 2)" if rev_col else "COUNT(*)"

    if "profit" in q and profit_col:
        metric_col = profit_col
        metric_label = "total_profit"
        metric_expr = f"ROUND(SUM(COALESCE({profit_col}, 0)), 2)"
    elif "cost" in q or "expense" in q:
        if cost_col:
            metric_col = cost_col
            metric_label = "total_cost"
            metric_expr = f"ROUND(SUM(COALESCE({cost_col}, 0)), 2)"
    elif any(k in q for k in ("backlog", "pending", "ticket", "workload")) and status_col:
        metric_label = "ticket_count"
        metric_expr = "COUNT(*)"
    elif any(k in q for k in ("processing", "resolution time", "handle time", "duration")) and proc_col:
        metric_col = proc_col
        metric_label = "avg_processing_time"
        metric_expr = f"ROUND(AVG(COALESCE({proc_col}, 0)), 2)"
    elif any(k in q for k in ("order", "volume", "count")) and not rev_col:
        metric_label = "total_records"
        metric_expr = "COUNT(*)"
    elif not rev_col:
        first_num = next((c["name"] for c in cols if c["type"] == "numeric"), None)
        if first_num:
            metric_col = first_num
            metric_label = f"total_{first_num}"
            metric_expr = f"ROUND(SUM(COALESCE({first_num}, 0)), 2)"
        else:
            metric_label = "record_count"
            metric_expr = "COUNT(*)"

    # Determine limit
    limit_match = re.search(r"top\s+(\d+)|bottom\s+(\d+)", q)
    limit_n = int(limit_match.group(1) or limit_match.group(2)) if limit_match else 10
    if "five" in q or "5" in q:
        limit_n = 5

    # Check specific analytical patterns
    if any(k in q for k in ("churn", "at risk", "retention")) and churn_col:
        dim = cust_id_col or cat_col or region_col or cols[0]["name"]
        sql = (
            f"SELECT {dim}, COUNT(*) AS total_records, "
            f"SUM(CASE WHEN LOWER(CAST({churn_col} AS TEXT)) IN ('1', 'true', 'yes', 'churned', 'high') THEN 1 ELSE 0 END) AS churned_or_at_risk "
            f"FROM {tbl} GROUP BY {dim} ORDER BY churned_or_at_risk DESC LIMIT {limit_n}"
        )
    elif any(k in q for k in ("month", "monthly", "trend", "over time", "decline", "growth", "next month", "mom")) and date_col:
        sql = (
            f"WITH monthly AS (\n"
            f"  SELECT strftime('%Y-%m', {date_col}) AS period,\n"
            f"         {metric_expr} AS {metric_label},\n"
            f"         COUNT(*) AS record_count\n"
            f"  FROM {tbl}\n"
            f"  WHERE {date_col} IS NOT NULL\n"
            f"  GROUP BY strftime('%Y-%m', {date_col})\n"
            f")\n"
            f"SELECT period, {metric_label}, record_count,\n"
            f"       LAG({metric_label}) OVER (ORDER BY period) AS prev_period,\n"
            f"       ROUND(({metric_label} - LAG({metric_label}) OVER (ORDER BY period)) * 100.0 / "
            f"NULLIF(LAG({metric_label}) OVER (ORDER BY period), 0), 2) AS pct_change\n"
            f"FROM monthly\n"
            f"ORDER BY period ASC"
        )
    elif "region" in q and region_col:
        order_dir = "ASC" if any(k in q for k in ("underperform", "lowest", "worst", "bottom")) else "DESC"
        sql = (
            f"SELECT {region_col} AS region, {metric_expr} AS {metric_label}, COUNT(*) AS record_count\n"
            f"FROM {tbl}\n"
            f"GROUP BY {region_col}\n"
            f"ORDER BY {metric_label} {order_dir}\n"
            f"LIMIT {limit_n}"
        )
    elif any(k in q for k in ("product", "sku", "item")) and prod_col:
        order_dir = "ASC" if any(k in q for k in ("underperform", "lowest", "worst", "bottom")) else "DESC"
        sql = (
            f"SELECT {prod_col} AS product, {metric_expr} AS {metric_label}, COUNT(*) AS record_count\n"
            f"FROM {tbl}\n"
            f"GROUP BY {prod_col}\n"
            f"ORDER BY {metric_label} {order_dir}\n"
            f"LIMIT {limit_n}"
        )
    elif any(k in q for k in ("categor", "segment", "business unit", "channel", "department")) and cat_col:
        sql = (
            f"SELECT {cat_col} AS category, {metric_expr} AS {metric_label}, COUNT(*) AS record_count\n"
            f"FROM {tbl}\n"
            f"GROUP BY {cat_col}\n"
            f"ORDER BY {metric_label} DESC\n"
            f"LIMIT {limit_n}"
        )
    elif any(k in q for k in ("backlog", "status", "pending", "open")) and status_col:
        sql = (
            f"SELECT {status_col} AS status, COUNT(*) AS record_count"
            + (f", ROUND(AVG(COALESCE({proc_col}, 0)), 2) AS avg_processing_time" if proc_col else "")
            + f"\nFROM {tbl}\nGROUP BY {status_col}\nORDER BY record_count DESC"
        )
    else:
        # General summary query on primary dimension or overall KPIs
        first_cat = region_col or cat_col or prod_col or status_col
        if first_cat:
            sql = (
                f"SELECT {first_cat}, {metric_expr} AS {metric_label}, COUNT(*) AS record_count\n"
                f"FROM {tbl}\n"
                f"GROUP BY {first_cat}\n"
                f"ORDER BY {metric_label} DESC\n"
                f"LIMIT {limit_n}"
            )
        else:
            sql = f"SELECT {metric_expr} AS {metric_label}, COUNT(*) AS record_count FROM {tbl}"

    return {
        "ok": True,
        "sql": sql,
        "explanation": explain_sql(sql),
        "target_table": tbl,
        "engine": "deterministic_sql",
    }
