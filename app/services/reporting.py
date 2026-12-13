import csv
import io
import uuid
from pathlib import Path
from typing import Any, Dict, List

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import openpyxl
from openpyxl.styles import Font, PatternFill
from pptx import Presentation
from pptx.util import Inches, Pt
from reportlab.lib import colors
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.platypus import Image as RLImage, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from ..config import EXPORTS_DIR
from ..db import utc_now
from .forecasting import generate_forecast
from .kpi_engine import build_dashboard_charts, discover_kpis
from .recommendations import generate_evidence_based_recommendations
from .root_cause import perform_root_cause_analysis
from .trend_anomaly import analyze_trends_and_anomalies


REPORT_TYPES = [
    "Executive Summary",
    "Monthly Business Review",
    "Performance Analysis",
    "KPI Report",
    "Anomaly Report",
    "Root Cause Analysis",
    "Forecast Report",
    "Management Recommendations",
]


def _gather_report_context(workspace_id: int) -> Dict[str, Any]:
    kpis = discover_kpis(workspace_id).get("kpis", [])
    dash = build_dashboard_charts(workspace_id)
    ta = analyze_trends_and_anomalies(workspace_id)
    rca = perform_root_cause_analysis(workspace_id)
    fc = generate_forecast(workspace_id, horizon=3)
    recs = generate_evidence_based_recommendations(workspace_id)
    return {
        "generated_at": utc_now()[:19].replace("T", " ") + " UTC",
        "kpis": kpis,
        "charts": dash.get("charts", {}),
        "trends": ta.get("trends", []),
        "anomalies": ta.get("anomalies", []),
        "rca": rca,
        "forecast": fc,
        "recommendations": recs,
    }


def _render_chart_png(ctx: Dict[str, Any], out_path: Path) -> bool:
    ts = ctx["charts"].get("time_series")
    if not ts or not ts.get("labels"):
        return False
    fig, ax = plt.subplots(figsize=(7.2, 3.2), dpi=150)
    ax.plot(ts["labels"], ts["values"], marker="o", linewidth=2.2, color="#2563eb")
    ax.fill_between(range(len(ts["labels"])), ts["values"], alpha=0.12, color="#2563eb")
    ax.set_title(ts["title"], fontsize=11, fontweight="bold", pad=10)
    ax.tick_params(axis="x", rotation=35, labelsize=8)
    ax.tick_params(axis="y", labelsize=8)
    ax.grid(True, linestyle="--", alpha=0.35)
    plt.tight_layout()
    fig.savefig(out_path)
    plt.close(fig)
    return True


def generate_report_file(workspace_id: int, report_type: str, export_format: str) -> Dict[str, Any]:
    if report_type not in REPORT_TYPES:
        report_type = "Executive Summary"
    fmt = export_format.lower().strip()
    if fmt not in ("pdf", "excel", "xlsx", "powerpoint", "pptx", "csv"):
        raise ValueError(f"Unsupported export format: {export_format}")

    ctx = _gather_report_context(workspace_id)
    uid = uuid.uuid4().hex[:8]
    safe_slug = report_type.lower().replace(" ", "_")

    if fmt == "csv":
        fname = f"{safe_slug}_{uid}.csv"
        fpath = EXPORTS_DIR / fname
        with open(fpath, "w", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            writer.writerow(["Section", "Metric / Title", "Value / Priority", "Change / Status", "Details / Evidence"])
            for k in ctx["kpis"]:
                writer.writerow(["KPI", k["name"], k["actual_value"], f"{k.get('pct_change', '')}%", k["formula"]])
            for a in ctx["anomalies"]:
                writer.writerow(["Anomaly", f"{a['metric']} ({a['period']})", a["actual_value"], a["severity"], a["supporting_evidence"]])
            for r in ctx["recommendations"]:
                writer.writerow(["Recommendation", r["title"], r["priority"], r["owner"], r["recommended_action"]])
        return {"filename": fname, "path": str(fpath), "format": "csv", "report_type": report_type}

    if fmt in ("excel", "xlsx"):
        fname = f"{safe_slug}_{uid}.xlsx"
        fpath = EXPORTS_DIR / fname
        wb = openpyxl.Workbook()
        header_fill = PatternFill("solid", fgColor="1E3A8A")
        header_font = Font(bold=True, color="FFFFFF")

        # Sheet 1: KPIs
        ws1 = wb.active
        ws1.title = "KPI Summary"
        headers1 = ["KPI Name", "Category", "Actual Value", "Previous Value", "% Change", "Status", "Formula", "Source Table"]
        ws1.append(headers1)
        for col_idx in range(1, len(headers1) + 1):
            c = ws1.cell(1, col_idx)
            c.fill = header_fill
            c.font = header_font
        for k in ctx["kpis"]:
            ws1.append([k["name"], k["category"], k["actual_value"], k.get("previous_value"), k.get("pct_change"), k["status"], k["formula"], k["source_table"]])

        # Sheet 2: Anomalies & Trends
        ws2 = wb.create_sheet("Trends & Anomalies")
        headers2 = ["Type", "Metric", "Period", "Actual", "Baseline / Prev", "Deviation / Change %", "Severity / Direction", "Evidence / Interpretation"]
        ws2.append(headers2)
        for col_idx in range(1, len(headers2) + 1):
            c = ws2.cell(1, col_idx)
            c.fill = header_fill
            c.font = header_font
        for a in ctx["anomalies"]:
            ws2.append(["Anomaly", a["metric"], a["period"], a["actual_value"], a["expected_baseline"], a["deviation_pct"], a["severity"], a["supporting_evidence"]])
        for t in ctx["trends"][-10:]:
            ws2.append([f"Trend ({t['granularity']})", t["metric"], t["period"], t["current_value"], t["previous_value"], t["pct_change"], t["direction"], t["business_interpretation"]])

        # Sheet 3: Recommendations
        ws3 = wb.create_sheet("Recommendations")
        headers3 = ["Priority", "Title", "Problem", "Evidence", "Recommended Action", "Expected Outcome", "Owner"]
        ws3.append(headers3)
        for col_idx in range(1, len(headers3) + 1):
            c = ws3.cell(1, col_idx)
            c.fill = header_fill
            c.font = header_font
        for r in ctx["recommendations"]:
            ws3.append([r["priority"], r["title"], r["problem"], r["evidence"], r["recommended_action"], r["expected_outcome"], r["owner"]])

        for ws in (ws1, ws2, ws3):
            for col in ws.columns:
                max_len = max((len(str(cell.value or "")) for cell in col), default=12)
                ws.column_dimensions[col[0].column_letter].width = min(max_len + 4, 48)

        wb.save(fpath)
        return {"filename": fname, "path": str(fpath), "format": "xlsx", "report_type": report_type}

    if fmt in ("powerpoint", "pptx"):
        fname = f"{safe_slug}_{uid}.pptx"
        fpath = EXPORTS_DIR / fname
        prs = Presentation()
        prs.slide_width = Inches(13.333)
        prs.slide_height = Inches(7.5)

        # Slide 1: Cover
        s1 = prs.slides.add_slide(prs.slide_layouts[0])
        s1.shapes.title.text = f"AI Business Analyst — {report_type}"
        s1.placeholders[1].text = f"Generated on {ctx['generated_at']}\nEvidence-Based Analytics & Decision Support"

        # Slide 2: KPI Summary
        s2 = prs.slides.add_slide(prs.slide_layouts[5])
        s2.shapes.title.text = "Key Performance Indicators"
        kpis = ctx["kpis"][:8]
        if kpis:
            tbl_shape = s2.shapes.add_table(len(kpis) + 1, 5, Inches(0.6), Inches(1.4), Inches(12.1), Inches(4.8))
            t = tbl_shape.table
            for idx, h in enumerate(["KPI", "Category", "Actual", "% Change", "Status"]):
                t.cell(0, idx).text = h
            for r_i, k in enumerate(kpis, start=1):
                t.cell(r_i, 0).text = str(k["name"])
                t.cell(r_i, 1).text = str(k["category"])
                t.cell(r_i, 2).text = f"{k['actual_value']:,.2f}" if isinstance(k["actual_value"], (int, float)) else str(k["actual_value"])
                t.cell(r_i, 3).text = f"{k['pct_change']:+.1f}%" if k.get("pct_change") is not None else "N/A"
                t.cell(r_i, 4).text = str(k["status"]).upper()

        # Slide 3: Performance Trend Chart
        chart_png = EXPORTS_DIR / f"_tmp_chart_{uid}.png"
        if _render_chart_png(ctx, chart_png):
            s3 = prs.slides.add_slide(prs.slide_layouts[5])
            s3.shapes.title.text = "Performance Trend Overview"
            s3.shapes.add_picture(str(chart_png), Inches(1.0), Inches(1.5), width=Inches(11.0))

        # Slide 4: Root Cause & Anomalies
        s4 = prs.slides.add_slide(prs.slide_layouts[1])
        s4.shapes.title.text = "Root Cause & Anomaly Findings"
        tf4 = s4.placeholders[1].text_frame
        tf4.clear()
        if ctx["rca"].get("ok"):
            p = tf4.paragraphs[0]
            p.text = f"Period Variance ({ctx['rca']['previous_period']} -> {ctx['rca']['current_period']}): {ctx['rca']['metric']} changed {ctx['rca']['pct_delta']:+.1f}%"
            for c in ctx["rca"].get("observed_contributors", [])[:3]:
                p2 = tf4.add_paragraph()
                p2.text = f"• {c['statement']}"
        for a in ctx["anomalies"][:3]:
            p3 = tf4.add_paragraph()
            p3.text = f"• [{a['severity']}] {a['metric']} ({a['period']}): {a['supporting_evidence']}"

        # Slide 5: Recommendations
        s5 = prs.slides.add_slide(prs.slide_layouts[1])
        s5.shapes.title.text = "Management Recommendations"
        tf5 = s5.placeholders[1].text_frame
        tf5.clear()
        for idx, r in enumerate(ctx["recommendations"][:5]):
            p = tf5.paragraphs[0] if idx == 0 else tf5.add_paragraph()
            p.text = f"[{r['priority']}] {r['title']} — {r['recommended_action']} (Owner: {r['owner']})"

        prs.save(fpath)
        if chart_png.exists():
            chart_png.unlink()
        return {"filename": fname, "path": str(fpath), "format": "pptx", "report_type": report_type}

    # Default: PDF
    fname = f"{safe_slug}_{uid}.pdf"
    fpath = EXPORTS_DIR / fname
    doc = SimpleDocTemplate(str(fpath), pagesize=letter, rightMargin=40, leftMargin=40, topMargin=40, bottomMargin=40)
    styles = getSampleStyleSheet()
    story = []

    story.append(Paragraph(f"AI Business Analyst — {report_type}", styles["Title"]))
    story.append(Paragraph(f"Generated: {ctx['generated_at']}", styles["Normal"]))
    story.append(Spacer(1, 14))

    # KPIs Table
    story.append(Paragraph("Key Performance Indicators", styles["Heading2"]))
    if ctx["kpis"]:
        tdata = [["KPI", "Category", "Actual", "% Change", "Status"]]
        for k in ctx["kpis"][:10]:
            val_str = f"{k['actual_value']:,.2f}" if isinstance(k["actual_value"], (int, float)) else str(k["actual_value"])
            chg_str = f"{k['pct_change']:+.1f}%" if k.get("pct_change") is not None else "—"
            tdata.append([k["name"], k["category"], val_str, chg_str, k["status"].upper()])
        tbl = Table(tdata, colWidths=[150, 115, 85, 75, 80])
        tbl.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1E3A8A")),
                    ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                    ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                    ("FONTSIZE", (0, 0), (-1, -1), 8.5),
                    ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#CBD5E1")),
                    ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F8FAFC")]),
                ]
            )
        )
        story.append(tbl)
    story.append(Spacer(1, 14))

    # Chart
    chart_png = EXPORTS_DIR / f"_tmp_pdf_chart_{uid}.png"
    if _render_chart_png(ctx, chart_png):
        story.append(Paragraph("Performance Trend", styles["Heading2"]))
        story.append(RLImage(str(chart_png), width=480, height=215))
        story.append(Spacer(1, 12))

    # Root Cause & Anomalies
    if ctx["rca"].get("ok"):
        story.append(Paragraph("Root Cause Variance Summary", styles["Heading2"]))
        story.append(
            Paragraph(
                f"{ctx['rca']['metric'].replace('_', ' ').title()} changed by {ctx['rca']['pct_delta']:+.1f}% "
                f"({ctx['rca']['previous_period']} -> {ctx['rca']['current_period']}).",
                styles["Normal"],
            )
        )
        for c in ctx["rca"].get("observed_contributors", [])[:4]:
            story.append(Paragraph(f"• {c['statement']}", styles["Normal"]))
        story.append(Spacer(1, 10))

    if ctx["anomalies"]:
        story.append(Paragraph("Detected Anomalies", styles["Heading2"]))
        for a in ctx["anomalies"][:5]:
            story.append(Paragraph(f"• [{a['severity']}] {a['metric']} ({a['period']}): {a['supporting_evidence']}", styles["Normal"]))
        story.append(Spacer(1, 10))

    if ctx["forecast"].get("ok"):
        nm = ctx["forecast"]["next_month_summary"]
        story.append(Paragraph("Predictive Forecast", styles["Heading2"]))
        story.append(
            Paragraph(
                f"Model: {ctx['forecast']['selected_model']} | Next Month ({nm['period']}): "
                f"Expected {nm['expected']:,.2f} (Range: {nm['worst_case']:,.2f} – {nm['best_case']:,.2f})",
                styles["Normal"],
            )
        )
        story.append(Spacer(1, 10))

    story.append(Paragraph("Management Recommendations", styles["Heading2"]))
    for r in ctx["recommendations"][:6]:
        story.append(Paragraph(f"<b>[{r['priority']}] {r['title']}</b>: {r['recommended_action']} <i>(Owner: {r['owner']})</i>", styles["Normal"]))
        story.append(Spacer(1, 4))

    doc.build(story)
    if chart_png.exists():
        chart_png.unlink()
    return {"filename": fname, "path": str(fpath), "format": "pdf", "report_type": report_type}
