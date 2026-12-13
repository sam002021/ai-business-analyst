import json
from typing import Any, Dict, List, Optional

from ..db import get_meta_conn, utc_now
from .forecasting import generate_forecast
from .kpi_engine import discover_kpis
from .root_cause import perform_root_cause_analysis
from .trend_anomaly import analyze_trends_and_anomalies


def generate_evidence_based_recommendations(workspace_id: int) -> List[Dict[str, Any]]:
    recs: List[Dict[str, Any]] = []

    kpi_data = discover_kpis(workspace_id)
    kpis = kpi_data.get("kpis", [])
    ta_data = analyze_trends_and_anomalies(workspace_id)
    rca_data = perform_root_cause_analysis(workspace_id)
    fc_data = generate_forecast(workspace_id, horizon=3)

    # 1. KPI-driven recommendations
    for k in kpis:
        if k["status"] == "critical" and k.get("pct_change") is not None:
            recs.append(
                {
                    "title": f"Reverse {k['name']} Decline ({k['pct_change']:+.1f}%)",
                    "problem": f"{k['name']} dropped {k['pct_change']:+.1f}% in the latest period (from {k['previous_value']} to {k['latest_period_value']}).",
                    "evidence": f"Source: {k['source_table']} ({k['formula']}). Period: {k['period_label']}.",
                    "business_impact": "Direct negative impact on top-line/bottom-line performance if trajectory continues.",
                    "recommended_action": f"Conduct targeted segment review on {k['source_table']} and launch corrective pricing, retention, or capacity intervention.",
                    "priority": "Critical",
                    "expected_outcome": f"Stabilize {k['name']} and recover at least 50% of the {abs(k['pct_change']):.1f}% period drop within 1–2 cycles.",
                    "owner": "VP Commercial / Operations" if "Sales" in k["category"] or "Financial" in k["category"] else "Operations Lead",
                }
            )
        elif k["name"] == "Pending Backlog" and k["status"] in ("warning", "critical"):
            recs.append(
                {
                    "title": "Reduce Operational Pending Backlog",
                    "problem": f"Pending backlog stands at {int(k['actual_value'])} items.",
                    "evidence": f"Source: {k['source_table']} ({k['formula']}).",
                    "business_impact": "Elevated backlog increases SLA breach risk and customer dissatisfaction.",
                    "recommended_action": "Reallocate cross-trained capacity to oldest open queue items and triage root-cause bottlenecks.",
                    "priority": "High",
                    "expected_outcome": "Reduce pending backlog by 20–30% over the next 30 days.",
                    "owner": "Head of Operations",
                }
            )
        elif k["name"] == "Churn Rate" and k["actual_value"] >= 10:
            recs.append(
                {
                    "title": f"Mitigate Elevated Churn Rate ({k['actual_value']:.1f}%)",
                    "problem": f"Observed churn rate is {k['actual_value']:.1f}%, above healthy retention benchmarks.",
                    "evidence": f"Source: {k['source_table']} ({k['formula']}).",
                    "business_impact": "Erodes recurring revenue base and increases customer acquisition cost pressure.",
                    "recommended_action": "Trigger proactive outreach and tailored retention offers for high-value at-risk accounts.",
                    "priority": "High",
                    "expected_outcome": "Lower churn rate by 2–4 percentage points over the next quarter.",
                    "owner": "Customer Success Lead",
                }
            )

    # 2. Root-Cause Contributor recommendations
    if rca_data.get("ok") and rca_data.get("observed_contributors"):
        top_c = rca_data["observed_contributors"][0]
        if rca_data["total_delta"] < 0 and top_c["delta"] < 0:
            recs.append(
                {
                    "title": f"Address Underperformance in {top_c['dimension'].title()}: {top_c['segment']}",
                    "problem": f"{top_c['dimension'].title()} '{top_c['segment']}' accounted for {top_c['contribution_pct']:.1f}% of the {rca_data['metric']} decline ({rca_data['previous_period']} -> {rca_data['current_period']}).",
                    "evidence": top_c["statement"],
                    "business_impact": f"Single largest drag on {rca_data['metric']} ({top_c['delta']:+,.2f}).",
                    "recommended_action": f"Audit pricing, lead conversion, and fulfillment SLA specifically for {top_c['dimension']}='{top_c['segment']}'.",
                    "priority": "Critical",
                    "expected_outcome": f"Recover {abs(top_c['delta']) * 0.5:,.2f} in monthly {rca_data['metric']}.",
                    "owner": "Regional / Category Manager",
                }
            )

    # 3. Anomaly recommendations
    for anom in ta_data.get("anomalies", [])[:2]:
        recs.append(
            {
                "title": f"Investigate {anom['severity']} Anomaly in {anom['metric'].replace('_', ' ').title()} ({anom['period']})",
                "problem": f"{anom['metric']} deviated {anom['deviation_pct']:+.1f}% from expected baseline in {anom['period']}.",
                "evidence": anom["supporting_evidence"],
                "business_impact": "Unexplained variance may indicate data quality issues, one-off shocks, or emerging structural shifts.",
                "recommended_action": anom["recommended_investigation"],
                "priority": "High" if anom["severity"] in ("Critical", "High") else "Medium",
                "expected_outcome": "Confirm whether variance is transient or structural and update operational controls.",
                "owner": "Business Intelligence & Finance",
            }
        )

    # 4. Forecast-driven recommendations
    if fc_data.get("ok"):
        hist_last = fc_data["historical"][-1]["value"]
        nxt = fc_data["next_month_summary"]["expected"]
        if hist_last > 0:
            proj_chg = ((nxt - hist_last) / hist_last) * 100.0
            if proj_chg < -3.0:
                recs.append(
                    {
                        "title": f"Proactive Intervention for Projected {fc_data['metric'].replace('_', ' ').title()} Dip",
                        "problem": f"Forecast ({fc_data['selected_model']}) projects {proj_chg:.1f}% decline next month ({hist_last:,.2f} -> {nxt:,.2f}).",
                        "evidence": f"Backtested on {fc_data['training_period']} (MAPE: {fc_data['model_comparison'][0]['mape']}%).",
                        "business_impact": "Early commercial/operational intervention can prevent projected shortfall.",
                        "recommended_action": "Launch targeted demand-generation campaign or cost-containment plan ahead of next period.",
                        "priority": "High",
                        "expected_outcome": f"Lift next-month {fc_data['metric']} toward best-case scenario ({fc_data['next_month_summary']['best_case']:,.2f}).",
                        "owner": "Executive Leadership",
                    }
                )
            elif proj_chg > 5.0:
                recs.append(
                    {
                        "title": f"Scale Capacity for Projected {fc_data['metric'].replace('_', ' ').title()} Growth (+{proj_chg:.1f}%)",
                        "problem": f"Forecast ({fc_data['selected_model']}) projects +{proj_chg:.1f}% growth next month.",
                        "evidence": f"Backtested on {fc_data['training_period']} (MAPE: {fc_data['model_comparison'][0]['mape']}%).",
                        "business_impact": "Insufficient inventory or staffing could cap upside or degrade SLAs.",
                        "recommended_action": "Pre-allocate inventory, fulfillment capacity, and support staffing to match expected demand.",
                        "priority": "Medium",
                        "expected_outcome": "Capture full upside without backlog spikes.",
                        "owner": "Supply Chain & Operations",
                    }
                )

    # 5. Data Quality check
    with get_meta_conn() as conn:
        ds_rows = conn.execute("SELECT original_filename, quality_score FROM datasets WHERE workspace_id = ?", (workspace_id,)).fetchall()
    for ds in ds_rows:
        if ds["quality_score"] < 85.0:
            recs.append(
                {
                    "title": f"Improve Data Quality for {ds['original_filename']} (Score: {ds['quality_score']}/100)",
                    "problem": f"Dataset '{ds['original_filename']}' has a data quality score of {ds['quality_score']}/100.",
                    "evidence": "Automated profiling detected missing values, duplicates, or formatting inconsistencies.",
                    "business_impact": "Data gaps reduce precision of KPIs, anomaly detection, and forecasting.",
                    "recommended_action": "Standardize source export formats, enforce non-null required fields, and deduplicate upstream records.",
                    "priority": "Medium",
                    "expected_outcome": "Raise data quality score above 95/100.",
                    "owner": "Data Engineering / Analytics",
                }
            )

    return recs


def list_action_items(workspace_id: int) -> List[Dict[str, Any]]:
    with get_meta_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM action_items WHERE workspace_id = ? ORDER BY id DESC",
            (workspace_id,),
        ).fetchall()
    return [dict(r) for r in rows]


def create_action_item(workspace_id: int, data: Dict[str, Any]) -> Dict[str, Any]:
    now = utc_now()
    with get_meta_conn() as conn:
        cur = conn.execute(
            """
            INSERT INTO action_items (workspace_id, title, problem, evidence, business_impact, recommended_action, priority, expected_outcome, owner, deadline, status, outcome_notes, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                workspace_id,
                data.get("title", "Action Item"),
                data.get("problem", ""),
                data.get("evidence", ""),
                data.get("business_impact", ""),
                data.get("recommended_action", ""),
                data.get("priority", "Medium"),
                data.get("expected_outcome", ""),
                data.get("owner", "Unassigned"),
                data.get("deadline"),
                data.get("status", "Accepted"),
                data.get("outcome_notes", ""),
                now,
                now,
            ),
        )
        item_id = cur.lastrowid
        row = conn.execute("SELECT * FROM action_items WHERE id = ?", (item_id,)).fetchone()
    return dict(row)


def update_action_item(workspace_id: int, item_id: int, updates: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    allowed = {"owner", "deadline", "status", "outcome_notes", "priority"}
    fields = []
    values = []
    for k, v in updates.items():
        if k in allowed:
            fields.append(f"{k} = ?")
            values.append(v)
    if not fields:
        return None
    fields.append("updated_at = ?")
    values.append(utc_now())
    values.extend([item_id, workspace_id])
    with get_meta_conn() as conn:
        conn.execute(
            f"UPDATE action_items SET {', '.join(fields)} WHERE id = ? AND workspace_id = ?",
            values,
        )
        row = conn.execute("SELECT * FROM action_items WHERE id = ? AND workspace_id = ?", (item_id, workspace_id)).fetchone()
    return dict(row) if row else None
