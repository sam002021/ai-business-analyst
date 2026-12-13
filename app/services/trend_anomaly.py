from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd

from ..db import get_meta_conn
from .ingestion import get_workspace_schema, load_table_dataframe


def _pick_time_and_metrics(schema: List[Dict[str, Any]], table_name: Optional[str] = None):
    target = next((t for t in schema if t["table_name"] == table_name), None)
    if not target:
        target = next(
            (t for t in schema if any(c["type"] == "date" for c in t["columns"]) and any(c["type"] == "numeric" for c in t["columns"])),
            schema[0] if schema else None,
        )
    if not target:
        return None, None, []
    cols = target["columns"]
    date_col = next((c["name"] for c in cols if c["type"] == "date"), None)
    num_cols = [c["name"] for c in cols if c["type"] == "numeric" and not c["is_primary_key"]]
    # Prioritize key business metrics
    priority_order = ["revenue", "net_revenue", "sales", "profit", "net_profit", "cost", "processing_time", "quantity"]
    num_cols.sort(key=lambda x: next((i for i, p in enumerate(priority_order) if p in x), 99))
    return target["table_name"], date_col, num_cols[:4]


def analyze_trends_and_anomalies(
    workspace_id: int,
    table_name: Optional[str] = None,
    z_threshold: Optional[float] = None,
    iqr_multiplier: Optional[float] = None,
) -> Dict[str, Any]:
    schema = get_workspace_schema(workspace_id)
    tbl, date_col, metrics = _pick_time_and_metrics(schema, table_name)
    if not tbl or not date_col or not metrics:
        return {
            "table_name": tbl,
            "trends": [],
            "anomalies": [],
            "seasonality": [],
            "limitation": "Requires a dataset with at least one date column and one numeric metric column.",
        }

    with get_meta_conn() as conn:
        st = conn.execute("SELECT z_score_threshold, iqr_multiplier FROM workspace_settings WHERE workspace_id = ?", (workspace_id,)).fetchone()
    z_thresh = z_threshold if z_threshold is not None else (float(st["z_score_threshold"]) if st else 2.5)
    iqr_mult = iqr_multiplier if iqr_multiplier is not None else (float(st["iqr_multiplier"]) if st else 1.5)

    df = load_table_dataframe(workspace_id, tbl)
    df = df.dropna(subset=[date_col]).copy()
    df["_dt"] = pd.to_datetime(df[date_col], errors="coerce")
    df = df.dropna(subset=["_dt"])
    if df.empty:
        return {"table_name": tbl, "trends": [], "anomalies": [], "seasonality": [], "limitation": "No valid date values found."}

    df["_ym"] = df["_dt"].dt.to_period("M")
    df["_yq"] = df["_dt"].dt.to_period("Q")
    df["_yy"] = df["_dt"].dt.to_period("Y")
    df["_month_num"] = df["_dt"].dt.month

    trends: List[Dict[str, Any]] = []
    anomalies: List[Dict[str, Any]] = []
    seasonality_findings: List[Dict[str, Any]] = []
    series_data: Dict[str, Any] = {}

    for metric in metrics:
        agg_fn = "mean" if any(k in metric for k in ("time", "duration", "rate", "price", "score")) else "sum"

        # Monthly aggregation
        m_df = df.groupby("_ym", as_index=False)[metric].agg(agg_fn).sort_values("_ym")
        m_df["period"] = m_df["_ym"].astype(str)
        vals = m_df[metric].astype(float).values
        periods = m_df["period"].tolist()

        if len(vals) < 2:
            continue

        series_data[metric] = {"periods": periods, "values": [round(float(v), 2) for v in vals], "agg": agg_fn}

        # MoM latest & notable shifts
        for idx in range(1, len(vals)):
            curr, prev = float(vals[idx]), float(vals[idx - 1])
            abs_chg = round(curr - prev, 2)
            pct_chg = round(((curr - prev) / abs(prev)) * 100.0, 2) if prev != 0 else 0.0
            if idx == len(vals) - 1 or abs(pct_chg) >= 10.0:
                direction = "increase" if abs_chg >= 0 else "decline"
                interp = (
                    f"Observed {abs(pct_chg):.1f}% {direction} in {metric.replace('_', ' ')} "
                    f"from {periods[idx-1]} to {periods[idx]}. "
                    f"(Potential drivers should be verified via Root Cause Analysis rather than assumed.)"
                )
                trends.append(
                    {
                        "metric": metric,
                        "granularity": "MoM",
                        "period": periods[idx],
                        "current_value": round(curr, 2),
                        "previous_value": round(prev, 2),
                        "absolute_change": abs_chg,
                        "pct_change": pct_chg,
                        "direction": direction,
                        "business_interpretation": interp,
                    }
                )

        # QoQ latest
        q_df = df.groupby("_yq", as_index=False)[metric].agg(agg_fn).sort_values("_yq")
        if len(q_df) >= 2:
            q_vals = q_df[metric].astype(float).values
            q_pers = q_df["_yq"].astype(str).tolist()
            curr_q, prev_q = float(q_vals[-1]), float(q_vals[-2])
            pct_q = round(((curr_q - prev_q) / abs(prev_q)) * 100.0, 2) if prev_q != 0 else 0.0
            trends.append(
                {
                    "metric": metric,
                    "granularity": "QoQ",
                    "period": q_pers[-1],
                    "current_value": round(curr_q, 2),
                    "previous_value": round(prev_q, 2),
                    "absolute_change": round(curr_q - prev_q, 2),
                    "pct_change": pct_q,
                    "direction": "increase" if curr_q >= prev_q else "decline",
                    "business_interpretation": f"Observed {abs(pct_q):.1f}% QoQ {'growth' if curr_q >= prev_q else 'contraction'} in {metric.replace('_', ' ')} ({q_pers[-2]} -> {q_pers[-1]}).",
                }
            )

        # YoY if >= 2 years
        y_df = df.groupby("_yy", as_index=False)[metric].agg(agg_fn).sort_values("_yy")
        if len(y_df) >= 2:
            y_vals = y_df[metric].astype(float).values
            y_pers = y_df["_yy"].astype(str).tolist()
            curr_y, prev_y = float(y_vals[-1]), float(y_vals[-2])
            pct_y = round(((curr_y - prev_y) / abs(prev_y)) * 100.0, 2) if prev_y != 0 else 0.0
            trends.append(
                {
                    "metric": metric,
                    "granularity": "YoY",
                    "period": y_pers[-1],
                    "current_value": round(curr_y, 2),
                    "previous_value": round(prev_y, 2),
                    "absolute_change": round(curr_y - prev_y, 2),
                    "pct_change": pct_y,
                    "direction": "increase" if curr_y >= prev_y else "decline",
                    "business_interpretation": f"Observed {abs(pct_y):.1f}% YoY change in {metric.replace('_', ' ')} ({y_pers[-2]} -> {y_pers[-1]}).",
                }
            )

        # Seasonality detection (month-of-year variation when >= 12 months)
        seasonal_index = {}
        if len(vals) >= 12:
            m_df["m_num"] = m_df["_ym"].dt.month
            overall_mean = float(np.mean(vals))
            if overall_mean != 0:
                month_means = m_df.groupby("m_num")[metric].mean()
                for m_num, m_val in month_means.items():
                    seasonal_index[int(m_num)] = float(m_val) / overall_mean
                peak_m = max(seasonal_index, key=seasonal_index.get)
                trough_m = min(seasonal_index, key=seasonal_index.get)
                amp = (seasonal_index[peak_m] - seasonal_index[trough_m]) * 100.0
                if amp >= 15.0:
                    seasonality_findings.append(
                        {
                            "metric": metric,
                            "peak_month": peak_m,
                            "trough_month": trough_m,
                            "seasonal_amplitude_pct": round(amp, 1),
                            "note": f"Strong seasonal pattern detected: Month {peak_m} averages {seasonal_index[peak_m]:.2f}x baseline while Month {trough_m} averages {seasonal_index[trough_m]:.2f}x.",
                        }
                    )

        # Anomaly Detection (Seasonal-adjusted Z-score, IQR, Moving Average, Robust MAD)
        if len(vals) >= 5:
            # Deseasonalize if seasonal index available so normal seasonal variation is NOT flagged
            working_vals = vals.copy()
            if seasonal_index:
                working_vals = np.array(
                    [vals[i] / max(seasonal_index.get(int(m_df["_ym"].iloc[i].month), 1.0), 0.1) for i in range(len(vals))]
                )

            mean_v = float(np.mean(working_vals))
            std_v = float(np.std(working_vals, ddof=0))
            med_v = float(np.median(working_vals))
            mad_v = float(np.median(np.abs(working_vals - med_v))) * 1.4826
            q1, q3 = float(np.percentile(working_vals, 25)), float(np.percentile(working_vals, 75))
            iqr = q3 - q1

            # 3-period trailing moving average baseline
            for idx in range(len(vals)):
                w_val = float(working_vals[idx])
                raw_val = float(vals[idx])
                expected = float(np.mean(vals[max(0, idx - 3) : idx])) if idx >= 2 else float(np.mean(vals))
                if seasonal_index:
                    m_num = int(m_df["_ym"].iloc[idx].month)
                    expected = expected * seasonal_index.get(m_num, 1.0) if idx >= 2 else mean_v * seasonal_index.get(m_num, 1.0)

                z_score = abs(w_val - mean_v) / std_v if std_v > 0 else 0.0
                mad_score = abs(w_val - med_v) / mad_v if mad_v > 0 else 0.0
                iqr_outlier = iqr > 0 and (w_val < (q1 - iqr_mult * iqr) or w_val > (q3 + iqr_mult * iqr))

                triggered_methods = []
                if z_score >= z_thresh:
                    triggered_methods.append(f"Z-score={z_score:.2f}")
                if mad_score >= z_thresh * 1.1:
                    triggered_methods.append(f"Robust-MAD={mad_score:.2f}")
                if iqr_outlier:
                    triggered_methods.append(f"IQR({iqr_mult}x)")

                if triggered_methods:
                    dev_pct = round(((raw_val - expected) / abs(expected)) * 100.0, 2) if expected != 0 else 0.0
                    sev = "Critical" if (z_score >= z_thresh + 1.0 or abs(dev_pct) >= 35) else ("High" if abs(dev_pct) >= 20 else "Medium")
                    anomalies.append(
                        {
                            "severity": sev,
                            "metric": metric,
                            "period": periods[idx],
                            "actual_value": round(raw_val, 2),
                            "expected_baseline": round(expected, 2),
                            "deviation_pct": dev_pct,
                            "methods": ", ".join(triggered_methods),
                            "supporting_evidence": f"Value {raw_val:,.2f} deviated {dev_pct:+.1f}% from expected baseline {expected:,.2f} ({', '.join(triggered_methods)}).",
                            "recommended_investigation": f"Run Root Cause Analysis on {metric} for {periods[idx]} across region, product, and customer segments.",
                        }
                    )

    # Sort anomalies newest/highest severity first
    sev_rank = {"Critical": 0, "High": 1, "Medium": 2, "Low": 3}
    anomalies.sort(key=lambda a: (sev_rank.get(a["severity"], 9), -abs(a["deviation_pct"])))

    return {
        "table_name": tbl,
        "date_column": date_col,
        "metrics_analyzed": metrics,
        "thresholds": {"z_score": z_thresh, "iqr_multiplier": iqr_mult},
        "series": series_data,
        "trends": trends[-24:],
        "anomalies": anomalies,
        "seasonality": seasonality_findings,
    }
