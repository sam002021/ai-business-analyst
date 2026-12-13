import json
import re
from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd

from ..db import get_meta_conn, utc_now
from .ingestion import get_workspace_schema, load_table_dataframe
from .sql_engine import execute_readonly_sql


def _find_col(cols: List[Dict[str, Any]], keywords: List[str], col_types: Optional[List[str]] = None) -> Optional[str]:
    names = [c for c in cols if col_types is None or c["type"] in col_types]
    for kw in keywords:
        for c in names:
            if c["name"] == kw:
                return c["name"]
    for kw in keywords:
        for c in names:
            if kw in c["name"]:
                return c["name"]
    return None


def _split_periods(df: pd.DataFrame, date_col: Optional[str]):
    if not date_col or date_col not in df.columns or df[date_col].dropna().empty:
        return df, pd.DataFrame(), None, None
    valid = df.dropna(subset=[date_col]).copy()
    valid["_dt"] = pd.to_datetime(valid[date_col], errors="coerce")
    valid = valid.dropna(subset=["_dt"])
    if valid.empty:
        return df, pd.DataFrame(), None, None
    valid["_ym"] = valid["_dt"].dt.to_period("M")
    periods = sorted(valid["_ym"].unique())
    if len(periods) >= 2:
        curr_p = periods[-1]
        prev_p = periods[-2]
        return valid[valid["_ym"] == curr_p], valid[valid["_ym"] == prev_p], str(curr_p), str(prev_p)
    return valid, pd.DataFrame(), str(periods[0]), None


def _calc_change(curr: Optional[float], prev: Optional[float]) -> Optional[float]:
    if curr is None or prev is None or prev == 0:
        return None
    return round(((curr - prev) / abs(prev)) * 100.0, 2)


def _status_from_change(pct_change: Optional[float], higher_is_better: bool = True) -> str:
    if pct_change is None:
        return "neutral"
    effective = pct_change if higher_is_better else -pct_change
    if effective >= 2.0:
        return "on_track"
    if effective <= -5.0:
        return "critical"
    if effective < 0:
        return "warning"
    return "on_track"


def discover_kpis(workspace_id: int, filters: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    schema = get_workspace_schema(workspace_id)
    if not schema:
        return {"kpis": [], "filter_options": {}, "tables": []}

    kpis: List[Dict[str, Any]] = []
    all_filter_options: Dict[str, List[str]] = {}

    for t in schema:
        tbl = t["table_name"]
        cols = t["columns"]
        df = load_table_dataframe(workspace_id, tbl, filters=filters)
        if df.empty:
            continue

        date_col = _find_col(cols, ["order_date", "date", "created_at", "transaction_date"], ["date"])
        if not date_col:
            date_col = next((c["name"] for c in cols if c["type"] == "date"), None)

        curr_df, prev_df, curr_label, prev_label = _split_periods(df, date_col)

        # Collect categorical filter options from unfiltered data
        raw_df = load_table_dataframe(workspace_id, tbl, filters=None)
        for c in cols:
            if c["type"] == "categorical" and c["unique_count"] <= 40:
                vals = sorted(raw_df[c["name"]].dropna().astype(str).unique().tolist())
                if vals and c["name"] not in all_filter_options:
                    all_filter_options[c["name"]] = vals

        if date_col and date_col in raw_df.columns:
            d_vals = pd.to_datetime(raw_df[date_col], errors="coerce").dropna()
            if not d_vals.empty and "date_range" not in all_filter_options:
                all_filter_options["date_min"] = d_vals.min().strftime("%Y-%m-%d")
                all_filter_options["date_max"] = d_vals.max().strftime("%Y-%m-%d")

        # Identify domain columns
        rev_col = _find_col(cols, ["revenue", "sales", "total_amount", "amount"], ["numeric"])
        net_rev_col = _find_col(cols, ["net_revenue", "net_sales"], ["numeric"])
        cost_col = _find_col(cols, ["cost", "cogs", "expense", "spend"], ["numeric"])
        profit_col = _find_col(cols, ["profit", "net_profit", "gross_profit"], ["numeric"])
        order_col = _find_col(cols, ["order_id", "transaction_id", "invoice_id"])
        cust_col = _find_col(cols, ["customer_id", "client_id", "account_id"])
        proc_col = _find_col(cols, ["processing_time", "resolution_hours", "handle_time", "duration", "cycle_time"], ["numeric"])
        status_col = _find_col(cols, ["status", "resolution_status", "ticket_status", "state"])
        churn_col = _find_col(cols, ["churn", "is_churned", "churned"])

        # --- SALES & FINANCIAL KPIs ---
        if rev_col:
            total_rev = round(float(df[rev_col].fillna(0).sum()), 2)
            curr_rev = round(float(curr_df[rev_col].fillna(0).sum()), 2) if not curr_df.empty else total_rev
            prev_rev = round(float(prev_df[rev_col].fillna(0).sum()), 2) if not prev_df.empty else None
            pct = _calc_change(curr_rev, prev_rev)
            kpis.append(
                {
                    "id": f"{tbl}_total_revenue",
                    "name": "Total Revenue",
                    "category": "Sales Analytics",
                    "definition": f"Sum of {rev_col} across all filtered records (latest period {curr_label or 'all'}).",
                    "formula": f"SUM({rev_col})",
                    "actual_value": total_rev,
                    "latest_period_value": curr_rev,
                    "previous_value": prev_rev,
                    "pct_change": pct,
                    "status": _status_from_change(pct, True),
                    "unit": "currency",
                    "source_table": tbl,
                    "source_columns": [rev_col],
                    "period_label": f"{curr_label} vs {prev_label}" if curr_label and prev_label else "All Data",
                }
            )

        if net_rev_col:
            tot_nrev = round(float(df[net_rev_col].fillna(0).sum()), 2)
            curr_nr = round(float(curr_df[net_rev_col].fillna(0).sum()), 2) if not curr_df.empty else tot_nrev
            prev_nr = round(float(prev_df[net_rev_col].fillna(0).sum()), 2) if not prev_df.empty else None
            pct = _calc_change(curr_nr, prev_nr)
            kpis.append(
                {
                    "id": f"{tbl}_net_revenue",
                    "name": "Net Revenue",
                    "category": "Sales Analytics",
                    "definition": f"Total {net_rev_col} after discounts and returns.",
                    "formula": f"SUM({net_rev_col})",
                    "actual_value": tot_nrev,
                    "latest_period_value": curr_nr,
                    "previous_value": prev_nr,
                    "pct_change": pct,
                    "status": _status_from_change(pct, True),
                    "unit": "currency",
                    "source_table": tbl,
                    "source_columns": [net_rev_col],
                    "period_label": f"{curr_label} vs {prev_label}" if curr_label and prev_label else "All Data",
                }
            )

        if order_col or rev_col:
            if order_col:
                tot_orders = int(df[order_col].nunique())
                curr_orders = int(curr_df[order_col].nunique()) if not curr_df.empty else tot_orders
                prev_orders = int(prev_df[order_col].nunique()) if not prev_df.empty else None
                ord_formula = f"COUNT(DISTINCT {order_col})"
            else:
                tot_orders = int(len(df))
                curr_orders = int(len(curr_df)) if not curr_df.empty else tot_orders
                prev_orders = int(len(prev_df)) if not prev_df.empty else None
                ord_formula = "COUNT(*)"
            pct_ord = _calc_change(float(curr_orders), float(prev_orders) if prev_orders is not None else None)
            kpis.append(
                {
                    "id": f"{tbl}_total_orders",
                    "name": "Total Orders",
                    "category": "Sales Analytics",
                    "definition": "Total distinct order transactions in the selected scope.",
                    "formula": ord_formula,
                    "actual_value": tot_orders,
                    "latest_period_value": curr_orders,
                    "previous_value": prev_orders,
                    "pct_change": pct_ord,
                    "status": _status_from_change(pct_ord, True),
                    "unit": "number",
                    "source_table": tbl,
                    "source_columns": [order_col] if order_col else [],
                    "period_label": f"{curr_label} vs {prev_label}" if curr_label and prev_label else "All Data",
                }
            )

            if rev_col and tot_orders > 0:
                aov = round(float(df[rev_col].fillna(0).sum()) / tot_orders, 2)
                curr_aov = round(float(curr_df[rev_col].fillna(0).sum()) / max(curr_orders, 1), 2) if not curr_df.empty else aov
                prev_aov = (
                    round(float(prev_df[rev_col].fillna(0).sum()) / max(prev_orders, 1), 2)
                    if (not prev_df.empty and prev_orders)
                    else None
                )
                pct_aov = _calc_change(curr_aov, prev_aov)
                kpis.append(
                    {
                        "id": f"{tbl}_aov",
                        "name": "Average Order Value",
                        "category": "Sales Analytics",
                        "definition": "Average revenue generated per order.",
                        "formula": f"SUM({rev_col}) / {ord_formula}",
                        "actual_value": aov,
                        "latest_period_value": curr_aov,
                        "previous_value": prev_aov,
                        "pct_change": pct_aov,
                        "status": _status_from_change(pct_aov, True),
                        "unit": "currency",
                        "source_table": tbl,
                        "source_columns": [rev_col] + ([order_col] if order_col else []),
                        "period_label": f"{curr_label} vs {prev_label}" if curr_label and prev_label else "All Data",
                    }
                )

        if cost_col:
            tot_cost = round(float(df[cost_col].fillna(0).sum()), 2)
            curr_cost = round(float(curr_df[cost_col].fillna(0).sum()), 2) if not curr_df.empty else tot_cost
            prev_cost = round(float(prev_df[cost_col].fillna(0).sum()), 2) if not prev_df.empty else None
            pct_cost = _calc_change(curr_cost, prev_cost)
            kpis.append(
                {
                    "id": f"{tbl}_total_cost",
                    "name": "Total Cost",
                    "category": "Financial Analytics",
                    "definition": f"Total {cost_col} incurred across the selected period.",
                    "formula": f"SUM({cost_col})",
                    "actual_value": tot_cost,
                    "latest_period_value": curr_cost,
                    "previous_value": prev_cost,
                    "pct_change": pct_cost,
                    "status": _status_from_change(pct_cost, False),
                    "unit": "currency",
                    "source_table": tbl,
                    "source_columns": [cost_col],
                    "period_label": f"{curr_label} vs {prev_label}" if curr_label and prev_label else "All Data",
                }
            )

        if profit_col or (rev_col and cost_col):
            if profit_col:
                tot_prof = round(float(df[profit_col].fillna(0).sum()), 2)
                curr_prof = round(float(curr_df[profit_col].fillna(0).sum()), 2) if not curr_df.empty else tot_prof
                prev_prof = round(float(prev_df[profit_col].fillna(0).sum()), 2) if not prev_df.empty else None
                prof_formula = f"SUM({profit_col})"
                prof_cols = [profit_col]
            else:
                tot_prof = round(float((df[rev_col].fillna(0) - df[cost_col].fillna(0)).sum()), 2)
                curr_prof = round(float((curr_df[rev_col].fillna(0) - curr_df[cost_col].fillna(0)).sum()), 2) if not curr_df.empty else tot_prof
                prev_prof = round(float((prev_df[rev_col].fillna(0) - prev_df[cost_col].fillna(0)).sum()), 2) if not prev_df.empty else None
                prof_formula = f"SUM({rev_col} - {cost_col})"
                prof_cols = [rev_col, cost_col]

            pct_prof = _calc_change(curr_prof, prev_prof)
            kpis.append(
                {
                    "id": f"{tbl}_gross_profit",
                    "name": "Net / Gross Profit",
                    "category": "Financial Analytics",
                    "definition": "Total profit earned after subtracting associated costs.",
                    "formula": prof_formula,
                    "actual_value": tot_prof,
                    "latest_period_value": curr_prof,
                    "previous_value": prev_prof,
                    "pct_change": pct_prof,
                    "status": _status_from_change(pct_prof, True),
                    "unit": "currency",
                    "source_table": tbl,
                    "source_columns": prof_cols,
                    "period_label": f"{curr_label} vs {prev_label}" if curr_label and prev_label else "All Data",
                }
            )

            if rev_col and float(df[rev_col].fillna(0).sum()) != 0:
                margin = round((tot_prof / float(df[rev_col].fillna(0).sum())) * 100.0, 2)
                curr_margin = (
                    round((curr_prof / float(curr_df[rev_col].fillna(0).sum())) * 100.0, 2)
                    if (not curr_df.empty and float(curr_df[rev_col].fillna(0).sum()) != 0)
                    else margin
                )
                prev_margin = (
                    round((prev_prof / float(prev_df[rev_col].fillna(0).sum())) * 100.0, 2)
                    if (not prev_df.empty and prev_prof is not None and float(prev_df[rev_col].fillna(0).sum()) != 0)
                    else None
                )
                pct_m = _calc_change(curr_margin, prev_margin)
                kpis.append(
                    {
                        "id": f"{tbl}_profit_margin",
                        "name": "Profit Margin",
                        "category": "Financial Analytics",
                        "definition": "Percentage of revenue retained as profit.",
                        "formula": f"({prof_formula} / SUM({rev_col})) * 100",
                        "actual_value": margin,
                        "latest_period_value": curr_margin,
                        "previous_value": prev_margin,
                        "pct_change": pct_m,
                        "status": _status_from_change(pct_m, True),
                        "unit": "percent",
                        "source_table": tbl,
                        "source_columns": prof_cols + [rev_col],
                        "period_label": f"{curr_label} vs {prev_label}" if curr_label and prev_label else "All Data",
                    }
                )

        # --- CUSTOMER ANALYTICS ---
        if cust_col:
            tot_cust = int(df[cust_col].nunique())
            curr_cust = int(curr_df[cust_col].nunique()) if not curr_df.empty else tot_cust
            prev_cust = int(prev_df[cust_col].nunique()) if not prev_df.empty else None
            pct_c = _calc_change(float(curr_cust), float(prev_cust) if prev_cust is not None else None)
            kpis.append(
                {
                    "id": f"{tbl}_total_customers",
                    "name": "Total Customers",
                    "category": "Customer Analytics",
                    "definition": f"Distinct {cust_col} count in the selected scope.",
                    "formula": f"COUNT(DISTINCT {cust_col})",
                    "actual_value": tot_cust,
                    "latest_period_value": curr_cust,
                    "previous_value": prev_cust,
                    "pct_change": pct_c,
                    "status": _status_from_change(pct_c, True),
                    "unit": "number",
                    "source_table": tbl,
                    "source_columns": [cust_col],
                    "period_label": f"{curr_label} vs {prev_label}" if curr_label and prev_label else "All Data",
                }
            )

            # Repeat Customers
            cust_counts = df[cust_col].value_counts()
            repeat_count = int((cust_counts > 1).sum())
            repeat_rate = round((repeat_count / max(tot_cust, 1)) * 100.0, 2)
            kpis.append(
                {
                    "id": f"{tbl}_repeat_rate",
                    "name": "Repeat Customer Rate",
                    "category": "Customer Analytics",
                    "definition": "Share of customers with more than one recorded transaction.",
                    "formula": f"COUNT(customers with >1 record) / COUNT(DISTINCT {cust_col}) * 100",
                    "actual_value": repeat_rate,
                    "latest_period_value": repeat_rate,
                    "previous_value": None,
                    "pct_change": None,
                    "status": "on_track" if repeat_rate >= 30 else "warning",
                    "unit": "percent",
                    "source_table": tbl,
                    "source_columns": [cust_col],
                    "period_label": "Cumulative",
                }
            )

        if churn_col:
            churn_mask = df[churn_col].astype(str).str.lower().isin({"1", "true", "yes", "churned", "high"})
            churn_rate = round(float(churn_mask.mean()) * 100.0, 2)
            kpis.append(
                {
                    "id": f"{tbl}_churn_rate",
                    "name": "Churn Rate",
                    "category": "Customer Analytics",
                    "definition": f"Percentage of records flagged as churned in {churn_col}.",
                    "formula": f"AVG(CASE WHEN {churn_col} IN (1, true, yes) THEN 1 ELSE 0 END) * 100",
                    "actual_value": churn_rate,
                    "latest_period_value": churn_rate,
                    "previous_value": None,
                    "pct_change": None,
                    "status": "critical" if churn_rate >= 15 else ("warning" if churn_rate >= 8 else "on_track"),
                    "unit": "percent",
                    "source_table": tbl,
                    "source_columns": [churn_col],
                    "period_label": "All Data",
                }
            )

        # --- OPERATIONAL ANALYTICS ---
        if status_col or proc_col:
            if status_col:
                tot_wl = int(len(df))
                pending_mask = df[status_col].astype(str).str.lower().isin({"open", "pending", "in progress", "backlog", "escalated"})
                resolved_mask = df[status_col].astype(str).str.lower().isin({"resolved", "closed", "completed", "done"})
                backlog_cnt = int(pending_mask.sum())
                res_rate = round(float(resolved_mask.mean()) * 100.0, 2)
                kpis.append(
                    {
                        "id": f"{tbl}_total_workload",
                        "name": "Total Workload",
                        "category": "Operational Analytics",
                        "definition": f"Total operational items tracked in {tbl}.",
                        "formula": "COUNT(*)",
                        "actual_value": tot_wl,
                        "latest_period_value": int(len(curr_df)) if not curr_df.empty else tot_wl,
                        "previous_value": int(len(prev_df)) if not prev_df.empty else None,
                        "pct_change": _calc_change(float(len(curr_df)), float(len(prev_df)) if not prev_df.empty else None),
                        "status": "neutral",
                        "unit": "number",
                        "source_table": tbl,
                        "source_columns": [status_col],
                        "period_label": f"{curr_label} vs {prev_label}" if curr_label and prev_label else "All Data",
                    }
                )
                kpis.append(
                    {
                        "id": f"{tbl}_backlog",
                        "name": "Pending Backlog",
                        "category": "Operational Analytics",
                        "definition": "Items currently in Open, Pending, In Progress, or Backlog status.",
                        "formula": f"COUNT(*) WHERE {status_col} IN ('Open','Pending','Backlog')",
                        "actual_value": backlog_cnt,
                        "latest_period_value": backlog_cnt,
                        "previous_value": None,
                        "pct_change": None,
                        "status": "warning" if backlog_cnt > tot_wl * 0.25 else "on_track",
                        "unit": "number",
                        "source_table": tbl,
                        "source_columns": [status_col],
                        "period_label": "Current",
                    }
                )
                kpis.append(
                    {
                        "id": f"{tbl}_resolution_rate",
                        "name": "Resolution Rate",
                        "category": "Operational Analytics",
                        "definition": "Percentage of operational items marked Resolved, Closed, or Completed.",
                        "formula": f"COUNT(resolved) / COUNT(*) * 100",
                        "actual_value": res_rate,
                        "latest_period_value": res_rate,
                        "previous_value": None,
                        "pct_change": None,
                        "status": "on_track" if res_rate >= 75 else ("warning" if res_rate >= 55 else "critical"),
                        "unit": "percent",
                        "source_table": tbl,
                        "source_columns": [status_col],
                        "period_label": "All Data",
                    }
                )
            if proc_col:
                avg_proc = round(float(df[proc_col].dropna().mean()), 2)
                curr_proc = round(float(curr_df[proc_col].dropna().mean()), 2) if (not curr_df.empty and not curr_df[proc_col].dropna().empty) else avg_proc
                prev_proc = round(float(prev_df[proc_col].dropna().mean()), 2) if (not prev_df.empty and not prev_df[proc_col].dropna().empty) else None
                pct_p = _calc_change(curr_proc, prev_proc)
                kpis.append(
                    {
                        "id": f"{tbl}_avg_processing_time",
                        "name": "Avg Processing Time",
                        "category": "Operational Analytics",
                        "definition": f"Mean {proc_col} across recorded operational tasks.",
                        "formula": f"AVG({proc_col})",
                        "actual_value": avg_proc,
                        "latest_period_value": curr_proc,
                        "previous_value": prev_proc,
                        "pct_change": pct_p,
                        "status": _status_from_change(pct_p, False),
                        "unit": "hours",
                        "source_table": tbl,
                        "source_columns": [proc_col],
                        "period_label": f"{curr_label} vs {prev_label}" if curr_label and prev_label else "All Data",
                    }
                )

    # Evaluate Custom KPIs saved in workspace
    with get_meta_conn() as conn:
        custom_rows = conn.execute("SELECT * FROM custom_kpis WHERE workspace_id = ?", (workspace_id,)).fetchall()
    for ck in custom_rows:
        res = execute_readonly_sql(workspace_id, ck["sql_expression"], log_history=False)
        val = None
        if res["ok"] and res["rows"]:
            first_row = res["rows"][0]
            first_val = next(iter(first_row.values()), None)
            if first_val is not None:
                val = round(float(first_val), 2)
        kpis.append(
            {
                "id": f"custom_{ck['id']}",
                "custom_kpi_id": ck["id"],
                "name": ck["name"],
                "category": "Custom KPI",
                "definition": ck["definition"],
                "formula": ck["formula"],
                "actual_value": val if val is not None else 0.0,
                "latest_period_value": val if val is not None else 0.0,
                "previous_value": None,
                "pct_change": None,
                "status": "neutral",
                "unit": ck["unit"],
                "source_table": "custom_sql",
                "source_columns": [],
                "period_label": "Custom",
            }
        )

    return {
        "kpis": kpis,
        "filter_options": all_filter_options,
        "tables": [t["table_name"] for t in schema],
    }


def create_custom_kpi(
    workspace_id: int,
    name: str,
    definition: str,
    table_name: str,
    formula_expression: str,
    unit: str = "number",
) -> Dict[str, Any]:
    # Build safe SELECT expression on the chosen table
    if not re.match(r"^[a-zA-Z0-9_+\-*/().\s,]+$", formula_expression):
        raise ValueError("Formula contains invalid characters. Use SQL arithmetic like SUM(revenue) / COUNT(*).")
    sql_expr = f"SELECT ROUND({formula_expression}, 2) AS value FROM {table_name}"
    test_res = execute_readonly_sql(workspace_id, sql_expr, log_history=False)
    if not test_res["ok"]:
        raise ValueError(f"Formula validation failed: {test_res['error']}")

    with get_meta_conn() as conn:
        cur = conn.execute(
            """
            INSERT INTO custom_kpis (workspace_id, name, definition, formula, sql_expression, unit, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (workspace_id, name, definition, formula_expression, sql_expr, unit, utc_now()),
        )
        kpi_id = cur.lastrowid

    val = None
    if test_res["rows"]:
        val = next(iter(test_res["rows"][0].values()), None)
    return {"id": kpi_id, "name": name, "formula": formula_expression, "actual_value": val, "unit": unit}


def build_dashboard_charts(
    workspace_id: int,
    table_name: Optional[str] = None,
    filters: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    schema = get_workspace_schema(workspace_id)
    if not schema:
        return {"charts": {}, "preview_rows": [], "columns": []}

    target = next((t for t in schema if t["table_name"] == table_name), None)
    if not target:
        # Prefer table with revenue/date
        target = next(
            (t for t in schema if any("revenue" in c["name"] or "sales" in c["name"] for c in t["columns"])),
            schema[0],
        )

    tbl = target["table_name"]
    cols = target["columns"]
    df = load_table_dataframe(workspace_id, tbl, filters=filters)

    date_col = _find_col(cols, ["order_date", "date", "created_at"], ["date"]) or next(
        (c["name"] for c in cols if c["type"] == "date"), None
    )
    metric_col = _find_col(cols, ["revenue", "sales", "amount", "profit", "processing_time"], ["numeric"]) or next(
        (c["name"] for c in cols if c["type"] == "numeric"), None
    )
    region_col = _find_col(cols, ["region", "country", "state", "territory"])
    cat_col = _find_col(cols, ["category", "segment", "business_unit", "department", "channel"])
    prod_col = _find_col(cols, ["product", "product_name", "sku", "item"])
    status_col = _find_col(cols, ["status", "resolution_status"])

    charts: Dict[str, Any] = {}

    # 1. Time series chart
    if date_col and metric_col and not df.empty:
        ts = df.dropna(subset=[date_col]).copy()
        ts["_ym"] = pd.to_datetime(ts[date_col], errors="coerce").dt.to_period("M").astype(str)
        ts = ts[ts["_ym"] != "NaT"]
        grouped = ts.groupby("_ym", as_index=False)[metric_col].sum().sort_values("_ym")
        charts["time_series"] = {
            "title": f"Monthly {metric_col.replace('_', ' ').title()} Trend",
            "labels": grouped["_ym"].tolist(),
            "values": [round(float(v), 2) for v in grouped[metric_col].tolist()],
            "metric": metric_col,
        }

    # 2. Region Bar Chart
    dim1 = region_col or status_col or cat_col
    if dim1 and not df.empty:
        if metric_col:
            g1 = df.groupby(dim1, as_index=False)[metric_col].sum().sort_values(metric_col, ascending=False).head(10)
            vals1 = [round(float(v), 2) for v in g1[metric_col].tolist()]
        else:
            g1 = df[dim1].value_counts().reset_index()
            g1.columns = [dim1, "count"]
            vals1 = [int(v) for v in g1["count"].tolist()]
        charts["by_region"] = {
            "title": f"{(metric_col or 'Count').replace('_', ' ').title()} by {dim1.replace('_', ' ').title()}",
            "labels": g1[dim1].astype(str).tolist(),
            "values": vals1,
        }

    # 3. Category Donut Chart
    dim2 = cat_col or status_col or region_col
    if dim2 and not df.empty:
        if metric_col:
            g2 = df.groupby(dim2, as_index=False)[metric_col].sum().sort_values(metric_col, ascending=False).head(8)
            vals2 = [round(float(v), 2) for v in g2[metric_col].tolist()]
        else:
            g2 = df[dim2].value_counts().reset_index().head(8)
            g2.columns = [dim2, "count"]
            vals2 = [int(v) for v in g2["count"].tolist()]
        charts["by_category"] = {
            "title": f"Share by {dim2.replace('_', ' ').title()}",
            "labels": g2[dim2].astype(str).tolist(),
            "values": vals2,
        }

    # 4. Product Performance Bar Chart
    if prod_col and metric_col and not df.empty:
        g3 = df.groupby(prod_col, as_index=False)[metric_col].sum().sort_values(metric_col, ascending=False).head(10)
        charts["by_product"] = {
            "title": f"Top Products by {metric_col.replace('_', ' ').title()}",
            "labels": g3[prod_col].astype(str).tolist(),
            "values": [round(float(v), 2) for v in g3[metric_col].tolist()],
        }

    # 5. Heatmap (Region x Category)
    if region_col and cat_col and metric_col and not df.empty:
        piv = df.pivot_table(index=region_col, columns=cat_col, values=metric_col, aggfunc="sum", fill_value=0)
        charts["heatmap"] = {
            "title": f"{metric_col.replace('_', ' ').title()} Heatmap ({region_col.title()} × {cat_col.title()})",
            "rows": [str(r) for r in piv.index.tolist()],
            "cols": [str(c) for c in piv.columns.tolist()],
            "matrix": [[round(float(x), 2) for x in row] for row in piv.values.tolist()],
        }

    preview_rows = df.head(50).replace({np.nan: None}).to_dict(orient="records")
    return {
        "table_name": tbl,
        "charts": charts,
        "columns": [c["name"] for c in cols],
        "preview_rows": preview_rows,
        "total_filtered_rows": int(len(df)),
    }
