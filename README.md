# AI Business Analyst — Intelligent Data Analytics & Decision Support Platform

A production-ready, full-stack SaaS analytics platform that transforms raw Excel (`.xlsx`, `.xls`) and CSV datasets into automated data quality profiling, KPI discovery, interactive BI dashboards, read-only SQL intelligence, conversational AI analysis, trend & anomaly detection, root cause variance decomposition, backtested forecasting, evidence-based recommendations, and downloadable reports (PDF, Excel, PowerPoint, CSV).

## Quick Start

```bash
cd ai_business_analyst
uvicorn app.main:app --host 0.0.0.0 --port 8000
```

Open `http://localhost:8000` in your browser.

- **Demo Analyst Account:** `analyst@company.com` / `Analyst@2026`
- **Sample Dataset:** `sample_data/enterprise_business_data.xlsx` (3-sheet workbook: `Sales_Orders`, `Operations_Backlog`, `Customers`)

## Environment Variables (Optional)

- `GEMINI_API_KEY`: Enables Gemini-assisted natural-language-to-SQL and narrative synthesis (strictly grounded in aggregated SQL outputs; never sends raw sensitive datasets). When unset, the platform runs deterministically offline.
- `ABA_SECRET_KEY`: HMAC signing key for session tokens.

## Running Tests

```bash
python3 -m unittest tests/test_platform.py -v
```
