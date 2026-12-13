from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd
from scipy import stats

from .ingestion import get_workspace_schema, load_table_dataframe


def perform_root_cause_analysis(
    workspace_id: int,
    table_name: Optional[str] = None,
    metric: Optional[str] = None,
    target_period: Optional[str] = None,
) -> Dict[str, Any]:
    schema = get_workspace_schema(workspace_id)
    if not schema:
        return {"ok": False, "error": "No datasets uploaded."}

    target = next((t for t in schema if t["table_name"] == table_name), None)
    if not target:
        target = next(
            (t for t in schema if any(c["type"] == "date" for c in t["columns"]) and any(c["type"] == "numeric" for c in t["columns"])),
            schema[0],
        )

    tbl = target["table_name"]
    cols = target["columns"]
    date_col = next((c["name"] for c in cols if c["type"] == "date"), None)
    if not date_col:
        return {"ok": False, "error": f"Table '{tbl}' has no date column for period comparison."}

    num_cols = [c["name"] for c in cols if c["type"] == "numeric" and not c["is_primary_key"]]
    if not num_cols:
        return {"ok": False, "error": f"Table '{tbl}' has no numeric metric columns."}

    if not metric or metric not in num_cols:
        metric = next((c for c in num_cols if any(k in c for k in ("revenue", "sales", "profit", "processing_time"))), num_cols[0])

    df = load_table_dataframe(workspace_id, tbl)
    df = df.dropna(subset=[date_col]).copy()
    df["_dt"] = pd.to_datetime(df[date_col], errors="coerce")
    df = df.dropna(subset=["_dt"])
    df["_ym"] = df["_dt"].dt.to_period("M").astype(str)
    periods = sorted(df["_ym"].unique())
    if len(periods) < 2:
        return {"ok": False, "error": "At least 2 monthly periods are required for root cause variance decomposition."}

    if target_period and target_period in periods and periods.index(target_period) > 0:
        curr_p = target_period
        prev_p = periods[periods.index(target_period) - 1]
    else:
        curr_p = periods[-1]
        prev_p = periods[-2]

    curr_df = df[df["_ym"] == curr_p]
    prev_df = df[df["_ym"] == prev_p]

    agg_mode = "mean" if any(k in metric for k in ("time", "duration", "rate", "price")) else "sum"
    curr_total = float(curr_df[metric].mean() if agg_mode == "mean" else curr_df[metric].sum())
    prev_total = float(prev_df[metric].mean() if agg_mode == "mean" else prev_df[metric].sum())
    total_delta = curr_total - prev_total
    pct_delta = round(((total_delta) / abs(prev_total)) * 100.0, 2) if prev_total != 0 else 0.0

    # Dimension contribution analysis
    cat_cols = [c["name"] for c in cols if c["type"] == "categorical" and c["unique_count"] <= 40]
    dimension_breakdowns: List[Dict[str, Any]] = []
    observed_contributors: List[Dict[str, Any]] = []

    for dim in cat_cols[:6]:
        if agg_mode == "sum":
            c_grp = curr_df.groupby(dim)[metric].sum()
            p_grp = prev_df.groupby(dim)[metric].sum()
        else:
            c_grp = curr_df.groupby(dim)[metric].mean()
            p_grp = prev_df.groupby(dim)[metric].mean()

        all_keys = sorted(set(c_grp.index.astype(str)) | set(p_grp.index.astype(str)))
        rows = []
        for k in all_keys:
            cv = float(c_grp.get(k, 0.0))
            pv = float(p_grp.get(k, 0.0))
            diff = cv - pv
            contrib_pct = round((diff / total_delta) * 100.0, 1) if total_delta != 0 else 0.0
            seg_pct = round((diff / abs(pv)) * 100.0, 1) if pv != 0 else 0.0
            rows.append(
                {
                    "segment": str(k),
                    "previous_value": round(pv, 2),
                    "current_value": round(cv, 2),
                    "delta": round(diff, 2),
                    "seg_pct_change": seg_pct,
                    "contribution_to_total_pct": contrib_pct,
                }
            )
        # Sort by alignment with total_delta
        if total_delta < 0:
            rows.sort(key=lambda r: r["delta"])
        else:
            rows.sort(key=lambda r: -r["delta"])

        dimension_breakdowns.append({"dimension": dim, "segments": rows[:10]})
        if rows:
            top = rows[0]
            observed_contributors.append(
                {
                    "dimension": dim,
                    "segment": top["segment"],
                    "delta": top["delta"],
                    "contribution_pct": top["contribution_to_total_pct"],
                    "statement": f"{dim.replace('_', ' ').title()} '{top['segment']}' changed by {top['delta']:+,.2f} ({top['seg_pct_change']:+.1f}%), accounting for {top['contribution_to_total_pct']:.1f}% of the overall {metric.replace('_', ' ')} movement.",
                }
            )

    # Volume vs Average Value decomposition (when sum metric)
    volume_aov_decomp = None
    if agg_mode == "sum":
        v0 = len(prev_df)
        v1 = len(curr_df)
        if v0 > 0 and v1 > 0:
            aov0 = prev_total / v0
            aov1 = curr_total / v1
            # Shapley midpoint exact decomposition
            vol_effect = (v1 - v0) * (aov0 + aov1) / 2.0
            aov_effect = (aov1 - aov0) * (v0 + v1) / 2.0
            volume_aov_decomp = {
                "prev_volume": v0,
                "curr_volume": v1,
                "prev_avg_value": round(aov0, 2),
                "curr_avg_value": round(aov1, 2),
                "volume_effect": round(vol_effect, 2),
                "avg_value_effect": round(aov_effect, 2),
                "volume_share_pct": round((vol_effect / total_delta) * 100.0, 1) if total_delta != 0 else 0.0,
                "avg_value_share_pct": round((aov_effect / total_delta) * 100.0, 1) if total_delta != 0 else 0.0,
            }

    # Statistical Associations (Pearson correlation with other numeric columns)
    associations: List[Dict[str, Any]] = []
    for other_col in num_cols:
        if other_col == metric:
            continue
        pair = df[[metric, other_col]].dropna()
        if len(pair) >= 10 and pair[metric].std() > 0 and pair[other_col].std() > 0:
            r_val, p_val = stats.pearsonr(pair[metric], pair[other_col])
            if abs(r_val) >= 0.25 and p_val < 0.05:
                associations.append(
                    {
                        "variable": other_col,
                        "pearson_r": round(float(r_val), 3),
                        "p_value": round(float(p_val), 5),
                        "direction": "positive" if r_val > 0 else "negative",
                        "note": f"Statistically significant {('positive' if r_val > 0 else 'negative')} correlation (r={r_val:.2f}, p={p_val:.4f}) between {metric} and {other_col}. Correlation alone does not prove causation.",
                    }
                )

    # Hypotheses requiring validation
    hypotheses: List[str] = []
    if volume_aov_decomp:
        if abs(volume_aov_decomp["volume_effect"]) > abs(volume_aov_decomp["avg_value_effect"]):
            hypotheses.append(
                f"Transaction volume shift ({volume_aov_decomp['prev_volume']} -> {volume_aov_decomp['curr_volume']}) appears to be the primary driver rather than ticket size; validate marketing/lead-flow or operational capacity changes."
            )
        else:
            hypotheses.append(
                f"Average value per record ({volume_aov_decomp['prev_avg_value']:,.2f} -> {volume_aov_decomp['curr_avg_value']:,.2f}) shifted more than volume; validate pricing, discounting, or product-mix changes."
            )
    if observed_contributors:
        top_c = observed_contributors[0]
        hypotheses.append(
            f"Investigate operational, competitive, or inventory events in {top_c['dimension']}='{top_c['segment']}' during {curr_p}."
        )

    return {
        "ok": True,
        "table_name": tbl,
        "metric": metric,
        "aggregation": agg_mode,
        "previous_period": prev_p,
        "current_period": curr_p,
        "previous_total": round(prev_total, 2),
        "current_total": round(curr_total, 2),
        "total_delta": round(total_delta, 2),
        "pct_delta": pct_delta,
        "available_periods": periods,
        "available_metrics": num_cols,
        "observed_contributors": observed_contributors,
        "dimension_breakdowns": dimension_breakdowns,
        "volume_aov_decomposition": volume_aov_decomp,
        "statistical_associations": associations,
        "hypotheses_to_validate": hypotheses,
    }
