import json
import re
from typing import Any, Dict, List, Optional

import httpx
import pandas as pd

from ..config import GEMINI_API_KEY, GEMINI_MODEL
from .forecasting import generate_forecast
from .ingestion import get_workspace_schema, load_table_dataframe
from .recommendations import generate_evidence_based_recommendations
from .root_cause import perform_root_cause_analysis
from .sql_engine import execute_readonly_sql, nl_to_sql


def _try_gemini_interpret(question: str, sql: str, rows: List[Dict[str, Any]], extra_context: str = "") -> Optional[str]:
    if not GEMINI_API_KEY:
        return None
    sample_rows = rows[:20]
    prompt = (
        "You are a Principal AI Business Analyst. Answer the user's question strictly using ONLY the verified SQL/Pandas results and context below. "
        "Do NOT invent any numbers, causes, or facts not present in the data. "
        "Format your response cleanly using:\n"
        "### Concise Section Heading\n"
        "- **Key Finding:** ...\n"
        "- **Supporting Breakdown:** ...\n\n"
        f"Question: {question}\n"
        f"Executed Logic:\n{sql}\n"
        f"Verified Results ({len(rows)} rows, showing up to 20):\n{json.dumps(sample_rows, default=str)}\n"
        + (f"Additional Verified Context:\n{extra_context}\n" if extra_context else "")
    )
    try:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{GEMINI_MODEL}:generateContent?key={GEMINI_API_KEY}"
        resp = httpx.post(url, json={"contents": [{"parts": [{"text": prompt}]}]}, timeout=15.0)
        if resp.status_code == 200:
            return resp.json()["candidates"][0]["content"]["parts"][0]["text"].strip()
    except Exception:
        pass
    return None


def _pick_best_table(workspace_id: int, question: str, schema: List[Dict[str, Any]]) -> tuple[Dict[str, Any], pd.DataFrame]:
    tokens = {t for t in re.findall(r"[a-z0-9_]+", question.lower()) if len(t) >= 3}
    best_score = -1
    best_meta = schema[0]
    best_df = load_table_dataframe(workspace_id, best_meta["table_name"])

    for t in schema:
        df = load_table_dataframe(workspace_id, t["table_name"])
        score = 0
        tbl_words = set(t["table_name"].lower().split("_"))
        score += len(tokens & tbl_words) * 4

        for c in t["columns"]:
            col_words = set(c["name"].lower().split("_"))
            score += len(tokens & col_words) * 3
            if c["type"] not in ("numeric", "date", "datetime") and c["name"] in df.columns:
                vals = df[c["name"]].dropna().astype(str).str.lower().unique()[:50]
                for v in vals:
                    if any(tok in v for tok in tokens if len(tok) >= 4):
                        score += 2
                        break

        if score > best_score:
            best_score = score
            best_meta = t
            best_df = df

    return best_meta, best_df


def _universal_dataset_qa(workspace_id: int, question: str, schema: List[Dict[str, Any]]) -> Dict[str, Any]:
    meta, df = _pick_best_table(workspace_id, question, schema)
    tbl_name = meta["table_name"]
    q_lower = question.lower()
    tokens = [t for t in re.findall(r"[a-z0-9_]+", q_lower) if len(t) >= 3]

    if df.empty:
        return {
            "ok": True,
            "answer": f"### Dataset Empty\n- Table `{tbl_name}` currently has **0 rows**.",
            "sql": f"SELECT * FROM {tbl_name} LIMIT 25;",
            "sql_explanation": f"Inspected `{tbl_name}`.",
            "table": {"columns": [], "rows": []},
            "chart": None,
            "recommendations": [],
        }

    # Check if the question filters on a specific categorical value (e.g., "Alice", "Marketing", "North")
    filtered_df = df
    applied_filter = None
    text_cols = [c["name"] for c in meta["columns"] if c["type"] not in ("numeric", "date", "datetime") and c["name"] in df.columns]
    for col in text_cols:
        unique_vals = df[col].dropna().astype(str).unique()[:100]
        for val in unique_vals:
            v_low = val.strip().lower()
            if len(v_low) >= 3 and re.search(rf"\b{re.escape(v_low)}\b", q_lower):
                sub = df[df[col].astype(str).str.lower() == v_low]
                if 0 < len(sub) < len(df):
                    filtered_df = sub
                    applied_filter = f"{col} = '{val}'"
                    break
        if applied_filter:
            break

    num_cols = [c["name"] for c in meta["columns"] if c["type"] == "numeric" and c["name"] in filtered_df.columns]
    # Pick best numeric metric matching question, or first meaningful numeric column
    target_num = next(
        (c for c in num_cols if any(tok in c.lower() for tok in tokens)),
        num_cols[0] if num_cols else None,
    )
    # Pick best grouping text column matching question, or first low-cardinality text column
    target_dim = next(
        (c for c in text_cols if any(tok in c.lower() for tok in tokens)),
        next((c for c in text_cols if 1 < filtered_df[c].nunique() <= 25), text_cols[0] if text_cols else None),
    )

    summary_context: Dict[str, Any] = {
        "table": tbl_name,
        "total_rows": int(len(df)),
        "matching_rows": int(len(filtered_df)),
        "applied_filter": applied_filter,
        "columns": [c["name"] for c in meta["columns"]],
    }

    numeric_stats = {}
    for nc in num_cols[:6]:
        s = pd.to_numeric(filtered_df[nc], errors="coerce").dropna()
        if not s.empty:
            numeric_stats[nc] = {
                "sum": round(float(s.sum()), 2),
                "avg": round(float(s.mean()), 2),
                "min": round(float(s.min()), 2),
                "max": round(float(s.max()), 2),
            }
    summary_context["numeric_summary"] = numeric_stats

    grouped_rows: List[Dict[str, Any]] = []
    if target_dim:
        if target_num:
            grp = (
                filtered_df.groupby(target_dim, dropna=True)[target_num]
                .agg(["count", "sum", "mean"])
                .reset_index()
                .sort_values("sum" if any(w in q_lower for w in ("total", "sum", "highest", "top", "most", "revenue")) else "count", ascending=False)
                .head(10)
            )
            grp["sum"] = grp["sum"].round(2)
            grp["mean"] = grp["mean"].round(2)
            grouped_rows = grp.to_dict(orient="records")
        else:
            grp = filtered_df[target_dim].value_counts().reset_index().head(10)
            grp.columns = [target_dim, "count"]
            grouped_rows = grp.to_dict(orient="records")
        summary_context["grouped_breakdown"] = grouped_rows

    sample_records = filtered_df.head(15).fillna("").to_dict(orient="records")
    gem_ans = _try_gemini_interpret(
        question,
        f"-- Universal Pandas/SQL analysis on {tbl_name}" + (f" WHERE {applied_filter}" if applied_filter else ""),
        grouped_rows or sample_records,
        json.dumps(summary_context, default=str),
    )

    if gem_ans:
        answer = gem_ans
    else:
        title_tbl = tbl_name.replace("_", " ").title()
        lines = [f"### {title_tbl} Analysis"]
        if applied_filter:
            lines.append(f"- **Filtered Scope:** `{applied_filter}` (**{len(filtered_df)}** of {len(df)} records)")
        else:
            lines.append(f"- **Dataset Scope:** **{len(filtered_df)}** records across **{len(meta['columns'])}** columns in `{tbl_name}`")

        if target_num and target_num in numeric_stats:
            st = numeric_stats[target_num]
            lbl = target_num.replace("_", " ").title()
            lines.append(
                f"- **{lbl} Summary:** Total **{st['sum']:,.2f}** | Average **{st['avg']:,.2f}** | Range **{st['min']:,.2f}** to **{st['max']:,.2f}**"
            )

        if grouped_rows and target_dim:
            dim_lbl = target_dim.replace("_", " ").title()
            lines.append(f"- **Breakdown by {dim_lbl}:**")
            for r in grouped_rows[:5]:
                if target_num and "sum" in r:
                    lines.append(
                        f"  - **{r[target_dim]}**: {r['count']} records | Total **{r['sum']:,.2f}** (Avg: {r['mean']:,.2f})"
                    )
                else:
                    lines.append(f"  - **{r[target_dim]}**: **{r['count']}** records")

        answer = "\n".join(lines)

    chart = None
    if grouped_rows and target_dim and len(grouped_rows) >= 2:
        val_key = "sum" if (target_num and "sum" in grouped_rows[0]) else "count"
        chart = {
            "type": "bar",
            "title": f"{val_key.title()} by {target_dim.replace('_', ' ').title()}",
            "labels": [str(r[target_dim]) for r in grouped_rows[:10]],
            "values": [float(r[val_key] or 0) for r in grouped_rows[:10]],
        }

    out_rows = grouped_rows if grouped_rows else sample_records
    out_cols = list(out_rows[0].keys()) if out_rows else [c["name"] for c in meta["columns"]]
    return {
        "ok": True,
        "answer": answer,
        "sql": f'SELECT * FROM "{tbl_name}"' + (f" WHERE {applied_filter}" if applied_filter else "") + " LIMIT 25;",
        "sql_explanation": f"Dynamic Pandas/SQL inspection on `{tbl_name}`" + (f" filtered by {applied_filter}" if applied_filter else "") + ".",
        "table": {"columns": out_cols, "rows": out_rows[:25]},
        "chart": chart,
        "recommendations": generate_evidence_based_recommendations(workspace_id)[:2],
        "traceability": {"table": tbl_name},
    }


def answer_business_question(workspace_id: int, question: str) -> Dict[str, Any]:
    schema = get_workspace_schema(workspace_id)
    if not schema:
        return {
            "ok": False,
            "answer": "### No Datasets Loaded\n- Please upload an Excel or CSV file in **Data Sources** first.",
            "sql": "",
            "table": {"columns": [], "rows": []},
            "chart": None,
            "recommendations": [],
        }

    q = question.lower()

    # Route 1: Forecasting questions
    if any(k in q for k in ("next month", "next quarter", "forecast", "predict", "likely to happen", "projection")):
        fc = generate_forecast(workspace_id, horizon=3)
        if not fc.get("ok"):
            return _universal_dataset_qa(workspace_id, question, schema)
        nm = fc["next_month_summary"]
        nq = fc["next_quarter_summary"]
        hist_last = fc["historical"][-1]
        answer = (
            f"### Predictive Forecast ({fc['metric'].replace('_', ' ').title()})\n"
            f"- **Selected Model:** {fc['selected_model']} (backtest MAPE: **{fc['model_comparison'][0]['mape']}%**)\n"
            f"- **Next Period ({nm['period']}):** Projected **{nm['expected']:,.2f}** (80% range: {nm['worst_case']:,.2f} to {nm['best_case']:,.2f} vs. {hist_last['value']:,.2f} in {hist_last['period']})\n"
            f"- **Next Quarter ({', '.join(nq['periods'])}):** Expected **{nq['expected']:,.2f}** (worst-case: {nq['worst_case']:,.2f}, best-case: {nq['best_case']:,.2f})"
        )
        chart = {
            "type": "line",
            "title": f"Historical & Forecast: {fc['metric'].replace('_', ' ').title()}",
            "labels": [h["period"] for h in fc["historical"]] + [f["period"] for f in fc["forecast"]],
            "values": [h["value"] for h in fc["historical"]] + [f["expected"] for f in fc["forecast"]],
        }
        return {
            "ok": True,
            "answer": answer,
            "sql": f"-- Forecast generated via {fc['selected_model']} on table {fc['table_name']} ({fc['metric']})",
            "sql_explanation": f"Aggregated monthly {fc['metric']} from {fc['table_name']} and ran rolling backtest across {len(fc['model_comparison'])} models.",
            "table": {"columns": ["period", "expected", "worst_case", "best_case"], "rows": fc["forecast"]},
            "chart": chart,
            "recommendations": generate_evidence_based_recommendations(workspace_id)[:3],
            "traceability": {"table": fc["table_name"], "columns": [fc["metric"]]},
        }

    # Route 2: Root-cause / Why questions
    if any(k in q for k in ("why ", "why did", "caused", "cause of", "reason", "top five reasons", "decline", "drop")):
        pref_tbl = None
        if any(k in q for k in ("backlog", "ticket", "workload", "operational", "processing")):
            pref_tbl = next((t["table_name"] for t in schema if any("status" in c["name"] or "processing" in c["name"] for c in t["columns"])), None)
        rca = perform_root_cause_analysis(workspace_id, table_name=pref_tbl)
        nl_res = nl_to_sql(workspace_id, question, preferred_table=pref_tbl)
        sql_res = execute_readonly_sql(workspace_id, nl_res["sql"], natural_language=question) if nl_res.get("ok") else {"ok": False, "rows": [], "columns": []}

        if rca.get("ok"):
            contribs = rca.get("observed_contributors", [])
            top_bullets = "\n".join(f"- {c['statement']}" for c in contribs[:5])
            vol = rca.get("volume_aov_decomposition")
            vol_text = ""
            if vol:
                vol_text = (
                    f"\n- **Volume vs. Average Value:** Volume shifted from {vol['prev_volume']} to {vol['curr_volume']} "
                    f"({vol['volume_share_pct']:.1f}% of change); average value shifted from {vol['prev_avg_value']:,.2f} to {vol['curr_avg_value']:,.2f} ({vol['avg_value_share_pct']:.1f}%)."
                )
            hyp_text = "\n".join(f"- **Hypothesis:** {h}" for h in rca.get("hypotheses_to_validate", []))
            answer = (
                f"### Root-Cause Analysis ({rca['previous_period']} → {rca['current_period']})\n"
                f"- **Observed Change:** **{rca['metric'].replace('_', ' ')}** in `{rca['table_name']}` changed by "
                f"**{rca['total_delta']:+,.2f} ({rca['pct_delta']:+.1f}%)** ({rca['previous_total']:,.2f} → {rca['current_total']:,.2f})\n"
                f"{top_bullets}{vol_text}\n{hyp_text}"
            )
            gem_ans = _try_gemini_interpret(question, nl_res.get("sql", ""), sql_res.get("rows", []), answer)
            if gem_ans:
                answer = gem_ans
            chart = None
            if rca.get("dimension_breakdowns"):
                first_dim = rca["dimension_breakdowns"][0]
                chart = {
                    "type": "bar",
                    "title": f"{rca['metric'].replace('_', ' ').title()} Change by {first_dim['dimension'].title()}",
                    "labels": [s["segment"] for s in first_dim["segments"][:8]],
                    "values": [s["delta"] for s in first_dim["segments"][:8]],
                }
            return {
                "ok": True,
                "answer": answer,
                "sql": nl_res.get("sql", ""),
                "sql_explanation": nl_res.get("explanation", ""),
                "table": {"columns": sql_res.get("columns", []), "rows": sql_res.get("rows", [])[:15]},
                "chart": chart,
                "recommendations": generate_evidence_based_recommendations(workspace_id)[:3],
                "traceability": {"table": rca["table_name"], "columns": [rca["metric"]]},
            }

    # Route 3: Management action questions
    if any(k in q for k in ("what actions", "should management", "recommend", "action plan")):
        recs = generate_evidence_based_recommendations(workspace_id)
        if not recs:
            return {
                "ok": True,
                "answer": "### Management Priorities\n- No critical performance gaps or anomalies were detected in the current datasets.",
                "sql": "",
                "table": {"columns": [], "rows": []},
                "chart": None,
                "recommendations": [],
            }
        bullets = "\n".join(
            f"- **[{r['priority']}] {r['title']}:** {r['recommended_action']} *(Evidence: {r['evidence']})*"
            for r in recs[:5]
        )
        return {
            "ok": True,
            "answer": f"### Recommended Management Priorities\n{bullets}",
            "sql": "-- Synthesized from KPI, Anomaly, Root Cause, and Forecast engines",
            "sql_explanation": "Cross-module synthesis grounded in verified SQL aggregations.",
            "table": {
                "columns": ["priority", "title", "owner", "expected_outcome"],
                "rows": [{k: r[k] for k in ("priority", "title", "owner", "expected_outcome")} for r in recs[:5]],
            },
            "chart": None,
            "recommendations": recs[:5],
        }

    # Route 4: Universal NL-to-SQL + Dynamic Pandas Fallback for ANY question on ANY dataset
    # Prefer universal Pandas/SQL QA if question filters on a specific entity/value or asks about arbitrary columns
    uni_res = _universal_dataset_qa(workspace_id, question, schema)
    if "filtered by " in uni_res.get("sql_explanation", ""):
        return uni_res

    nl_res = nl_to_sql(workspace_id, question)
    if nl_res.get("ok"):
        sql = nl_res["sql"]
        exec_res = execute_readonly_sql(workspace_id, sql, natural_language=question)
        if exec_res["ok"] and exec_res["rows"]:
            rows = exec_res["rows"]
            cols = exec_res["columns"]
            gem_ans = _try_gemini_interpret(question, sql, rows)
            if gem_ans:
                answer = gem_ans
            else:
                tbl_title = nl_res.get("target_table", "dataset").replace("_", " ").title()
                lines = [f"### {tbl_title} Insights ({len(rows)} rows)"]
                for r in rows[:5]:
                    summary = " | ".join(f"**{k}:** {v}" for k, v in r.items())
                    lines.append(f"- {summary}")
                answer = "\n".join(lines)

            chart = None
            if len(rows) >= 2 and len(cols) >= 2:
                label_col = cols[0]
                num_col = next((c for c in cols[1:] if isinstance(rows[0].get(c), (int, float))), None)
                if num_col:
                    chart_type = "line" if label_col in ("period", "month", "date") else "bar"
                    chart = {
                        "type": chart_type,
                        "title": f"{num_col.replace('_', ' ').title()} by {label_col.replace('_', ' ').title()}",
                        "labels": [str(r.get(label_col, "")) for r in rows[:12]],
                        "values": [float(r.get(num_col) or 0) for r in rows[:12]],
                    }

            return {
                "ok": True,
                "answer": answer,
                "sql": sql,
                "sql_explanation": nl_res.get("explanation", ""),
                "table": {"columns": cols, "rows": rows[:25]},
                "chart": chart,
                "recommendations": generate_evidence_based_recommendations(workspace_id)[:2],
                "traceability": {"table": nl_res.get("target_table", ""), "execution_ms": exec_res["execution_ms"]},
            }

    # Universal fallback handles ANY arbitrary dataset/question (e.g., Project Management, custom spreadsheets)
    return _universal_dataset_qa(workspace_id, question, schema)
