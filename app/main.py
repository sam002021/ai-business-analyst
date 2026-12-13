import json
from pathlib import Path
from typing import Any, Dict, List, Optional

import numpy as np
from fastapi import Depends, FastAPI, File, Header, HTTPException, Query, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from .config import BASE_DIR, EXPORTS_DIR, STORAGE_DIR
from .db import get_meta_conn, init_meta_db, log_audit, utc_now
from .security import (
    check_rate_limit,
    create_access_token,
    hash_password,
    validate_upload_file,
    verify_access_token,
    verify_password,
)
from .services.ai_analyst import answer_business_question
from .services.forecasting import generate_forecast
from .services.ingestion import detect_table_relationships, drop_workspace_table, get_workspace_schema, ingest_file, load_table_dataframe
from .services.kpi_engine import build_dashboard_charts, create_custom_kpi, discover_kpis
from .services.recommendations import (
    create_action_item,
    generate_evidence_based_recommendations,
    list_action_items,
    update_action_item,
)
from .services.reporting import REPORT_TYPES, generate_report_file
from .services.root_cause import perform_root_cause_analysis
from .services.sql_engine import execute_readonly_sql, explain_sql, nl_to_sql
from .services.trend_anomaly import analyze_trends_and_anomalies

init_meta_db()

app = FastAPI(title="AI Business Analyst Platform", version="1.0.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def add_security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    response.headers["Permissions-Policy"] = "geolocation=(), microphone=(), camera=()"
    return response

STATIC_DIR = BASE_DIR / "static"
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


# --- Auth & Workspace Dependency ---
def get_current_context(authorization: Optional[str] = Header(default=None)) -> Dict[str, Any]:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Authentication required.")
    token = authorization.split(" ", 1)[1].strip()
    payload = verify_access_token(token)
    if not payload:
        raise HTTPException(status_code=401, detail="Invalid or expired session token.")
    user_id = int(payload["uid"])
    with get_meta_conn() as conn:
        ws = conn.execute("SELECT id, name, db_path FROM workspaces WHERE user_id = ? ORDER BY id ASC LIMIT 1", (user_id,)).fetchone()
        if not ws:
            raise HTTPException(status_code=404, detail="Workspace not found.")
    return {"user_id": user_id, "username": payload["sub"], "role": payload["role"], "workspace_id": ws["id"], "workspace_name": ws["name"]}


# --- Request Models ---
class AuthRequest(BaseModel):
    username: str
    password: str
    full_name: Optional[str] = "Business Analyst"


class CustomKPIRequest(BaseModel):
    name: str
    definition: str
    table_name: str
    formula_expression: str
    unit: str = "number"


class SQLRunRequest(BaseModel):
    sql: str
    natural_language: Optional[str] = None


class NLSQLRequest(BaseModel):
    question: str
    table_name: Optional[str] = None


class SaveQueryRequest(BaseModel):
    title: str
    sql_text: str
    description: str = ""


class ChatRequest(BaseModel):
    question: str


class ActionCreateRequest(BaseModel):
    title: str
    problem: str
    evidence: str
    business_impact: str
    recommended_action: str
    priority: str = "Medium"
    expected_outcome: str = ""
    owner: str = "Unassigned"
    deadline: Optional[str] = None
    status: str = "Accepted"


class ActionUpdateRequest(BaseModel):
    owner: Optional[str] = None
    deadline: Optional[str] = None
    status: Optional[str] = None
    outcome_notes: Optional[str] = None
    priority: Optional[str] = None


class ReportRequest(BaseModel):
    report_type: str = "Executive Summary"
    export_format: str = "pdf"


class SettingsUpdateRequest(BaseModel):
    z_score_threshold: Optional[float] = None
    iqr_multiplier: Optional[float] = None
    theme: Optional[str] = None
    currency_symbol: Optional[str] = None


# --- Root & Health ---
@app.get("/", response_class=HTMLResponse)
def serve_spa():
    return (STATIC_DIR / "index.html").read_text(encoding="utf-8")


@app.get("/api/health")
def health():
    return {"status": "ok", "platform": "AI Business Analyst"}


# --- Auth Endpoints ---
@app.post("/api/auth/register")
def register(req: AuthRequest, request: Request):
    ip = request.client.host if request.client else 'unknown'
    if not check_rate_limit(f'reg:{ip}', max_requests=5, window_seconds=60):
        raise HTTPException(status_code=429, detail='Too many registration attempts. Please wait 1 minute.')
    username = req.username.strip().lower()
    if len(username) < 3 or len(req.password) < 6:
        raise HTTPException(status_code=400, detail="Username must be >=3 chars and password >=6 chars.")
    with get_meta_conn() as conn:
        exists = conn.execute("SELECT id FROM users WHERE username = ?", (username,)).fetchone()
        if exists:
            raise HTTPException(status_code=409, detail="Username already exists.")
        cur = conn.execute(
            "INSERT INTO users (username, full_name, password_hash, role, created_at) VALUES (?, ?, ?, 'analyst', ?)",
            (username, req.full_name or username, hash_password(req.password), utc_now()),
        )
        uid = cur.lastrowid
        ws_db = str(STORAGE_DIR / f"workspace_user_{uid}.db")
        ws_cur = conn.execute(
            "INSERT INTO workspaces (user_id, name, db_path, created_at) VALUES (?, ?, ?, ?)",
            (uid, f"{req.full_name or username}'s Workspace", ws_db, utc_now()),
        )
        ws_id = ws_cur.lastrowid
        conn.execute(
            "INSERT INTO workspace_settings (workspace_id, z_score_threshold, iqr_multiplier, theme, currency_symbol, updated_at) VALUES (?, 2.5, 1.5, 'dark', '$', ?)",
            (ws_id, utc_now()),
        )
    token = create_access_token(uid, username, "analyst")
    log_audit(uid, ws_id, "USER_REGISTER", f"Registered user {username}")
    return {"token": token, "user": {"id": uid, "username": username, "full_name": req.full_name, "role": "analyst"}}


@app.post("/api/auth/login")
def login(req: AuthRequest, request: Request):
    ip = request.client.host if request.client else 'unknown'
    if not check_rate_limit(f'login:{ip}', max_requests=10, window_seconds=60):
        raise HTTPException(status_code=429, detail='Too many login attempts. Please wait 1 minute.')
    username = req.username.strip().lower()
    with get_meta_conn() as conn:
        user = conn.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()
        if not user or not verify_password(req.password, user["password_hash"]):
            raise HTTPException(status_code=401, detail="Invalid credentials.")
        ws = conn.execute("SELECT id FROM workspaces WHERE user_id = ? LIMIT 1", (user["id"],)).fetchone()
    token = create_access_token(user["id"], user["username"], user["role"])
    log_audit(user["id"], ws["id"] if ws else None, "USER_LOGIN", f"User {username} signed in")
    return {
        "token": token,
        "user": {"id": user["id"], "username": user["username"], "full_name": user["full_name"], "role": user["role"]},
    }


@app.get("/api/auth/me")
def me(ctx: Dict[str, Any] = Depends(get_current_context)):
    return ctx


# --- Phase 2: Data Sources & Profiling ---
@app.post("/api/datasets/upload")
async def upload_datasets(files: List[UploadFile] = File(...), ctx: Dict[str, Any] = Depends(get_current_context)):
    results = []
    for f in files:
        content = await f.read()
        ok, err = validate_upload_file(f.filename or "", len(content))
        if not ok:
            raise HTTPException(status_code=400, detail=f"{f.filename}: {err}")
        try:
            res = ingest_file(ctx["workspace_id"], f.filename or "upload.csv", content)
            results.append(res)
            log_audit(ctx["user_id"], ctx["workspace_id"], "DATASET_UPLOAD", f"Uploaded {f.filename} ({len(content)} bytes)")
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"Failed to process '{f.filename}': {exc}")
    return {"uploaded": results}


@app.get("/api/datasets")
def list_datasets(ctx: Dict[str, Any] = Depends(get_current_context)):
    ws_id = ctx["workspace_id"]
    with get_meta_conn() as conn:
        ds_rows = conn.execute(
            "SELECT id, original_filename, file_type, file_size_bytes, quality_score, profiling_json, relationships_json, created_at FROM datasets WHERE workspace_id = ? ORDER BY id DESC",
            (ws_id,),
        ).fetchall()
    datasets = []
    for r in ds_rows:
        datasets.append(
            {
                "id": r["id"],
                "original_filename": r["original_filename"],
                "file_type": r["file_type"],
                "file_size_bytes": r["file_size_bytes"],
                "quality_score": r["quality_score"],
                "profiling": json.loads(r["profiling_json"]),
                "relationships": json.loads(r["relationships_json"]),
                "created_at": r["created_at"],
            }
        )
    return {
        "datasets": datasets,
        "tables": get_workspace_schema(ws_id),
        "relationships": detect_table_relationships(ws_id),
    }


@app.delete("/api/datasets/table/{table_name}")
def delete_workspace_table(table_name: str, ctx: Dict[str, Any] = Depends(get_current_context)):
    try:
        res = drop_workspace_table(ctx["workspace_id"], table_name)
        log_audit(ctx["user_id"], ctx["workspace_id"], "DATASET_DROP", f"Dropped table {table_name}")
        return {"ok": True, **res}
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@app.get("/api/datasets/table/{table_name}/preview")
def preview_table(
    table_name: str,
    limit: int = Query(default=100, ge=1, le=500),
    search: Optional[str] = None,
    ctx: Dict[str, Any] = Depends(get_current_context),
):
    try:
        df = load_table_dataframe(ctx["workspace_id"], table_name)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))

    if search and search.strip():
        q = search.strip().lower()
        mask = df.apply(lambda row: any(q in str(val).lower() for val in row.values if val is not None), axis=1)
        df = df[mask]

    rows = df.head(limit).replace({np.nan: None}).to_dict(orient="records")
    return {"table_name": table_name, "total_matched": int(len(df)), "columns": list(df.columns), "rows": rows}


# --- Phase 3: KPIs & Dashboard ---
@app.get("/api/kpis")
def get_kpis(
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    region: Optional[str] = None,
    category: Optional[str] = None,
    product: Optional[str] = None,
    status: Optional[str] = None,
    business_unit: Optional[str] = None,
    customer_segment: Optional[str] = None,
    ctx: Dict[str, Any] = Depends(get_current_context),
):
    filters = {
        "date_from": date_from,
        "date_to": date_to,
        "region": region,
        "category": category,
        "product": product,
        "status": status,
        "business_unit": business_unit,
        "customer_segment": customer_segment,
    }
    return discover_kpis(ctx["workspace_id"], filters=filters)


@app.post("/api/kpis/custom")
def add_custom_kpi(req: CustomKPIRequest, ctx: Dict[str, Any] = Depends(get_current_context)):
    try:
        res = create_custom_kpi(ctx["workspace_id"], req.name, req.definition, req.table_name, req.formula_expression, req.unit)
        log_audit(ctx["user_id"], ctx["workspace_id"], "CUSTOM_KPI_CREATE", f"Created KPI {req.name}")
        return res
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.get("/api/dashboard")
def get_dashboard(
    table_name: Optional[str] = None,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    region: Optional[str] = None,
    category: Optional[str] = None,
    product: Optional[str] = None,
    status: Optional[str] = None,
    business_unit: Optional[str] = None,
    customer_segment: Optional[str] = None,
    ctx: Dict[str, Any] = Depends(get_current_context),
):
    filters = {
        "date_from": date_from,
        "date_to": date_to,
        "region": region,
        "category": category,
        "product": product,
        "status": status,
        "business_unit": business_unit,
        "customer_segment": customer_segment,
    }
    kpis = discover_kpis(ctx["workspace_id"], filters=filters)
    charts = build_dashboard_charts(ctx["workspace_id"], table_name=table_name, filters=filters)
    return {**kpis, **charts}


# --- Phase 4: SQL Intelligence Engine ---
@app.post("/api/sql/execute")
def run_sql(req: SQLRunRequest, ctx: Dict[str, Any] = Depends(get_current_context)):
    res = execute_readonly_sql(ctx["workspace_id"], req.sql, natural_language=req.natural_language)
    log_audit(ctx["user_id"], ctx["workspace_id"], "SQL_EXECUTE", f"Status={res['ok']} Rows={res['row_count']}")
    return res


@app.post("/api/sql/nl-to-sql")
def convert_nl_to_sql(req: NLSQLRequest, ctx: Dict[str, Any] = Depends(get_current_context)):
    return nl_to_sql(ctx["workspace_id"], req.question, preferred_table=req.table_name)


@app.post("/api/sql/explain")
def explain_sql_endpoint(req: SQLRunRequest, ctx: Dict[str, Any] = Depends(get_current_context)):
    return {"explanation": explain_sql(req.sql)}


@app.get("/api/sql/history")
def get_sql_history(ctx: Dict[str, Any] = Depends(get_current_context)):
    with get_meta_conn() as conn:
        hist = conn.execute(
            "SELECT * FROM query_history WHERE workspace_id = ? ORDER BY id DESC LIMIT 30",
            (ctx["workspace_id"],),
        ).fetchall()
        saved = conn.execute(
            "SELECT * FROM saved_queries WHERE workspace_id = ? ORDER BY id DESC",
            (ctx["workspace_id"],),
        ).fetchall()
    return {"history": [dict(r) for r in hist], "saved_queries": [dict(r) for r in saved]}


@app.post("/api/sql/save")
def save_sql_query(req: SaveQueryRequest, ctx: Dict[str, Any] = Depends(get_current_context)):
    with get_meta_conn() as conn:
        cur = conn.execute(
            "INSERT INTO saved_queries (workspace_id, title, sql_text, description, created_at) VALUES (?, ?, ?, ?, ?)",
            (ctx["workspace_id"], req.title, req.sql_text, req.description, utc_now()),
        )
        row = conn.execute("SELECT * FROM saved_queries WHERE id = ?", (cur.lastrowid,)).fetchone()
    return dict(row)


# --- Phase 5: AI Business Analyst Chat ---
@app.post("/api/analyst/chat")
def ai_chat(req: ChatRequest, ctx: Dict[str, Any] = Depends(get_current_context)):
    res = answer_business_question(ctx["workspace_id"], req.question)
    log_audit(ctx["user_id"], ctx["workspace_id"], "AI_ANALYST_QUERY", req.question[:200])
    return res


# --- Phase 6: Trends & Anomalies ---
@app.get("/api/analytics/trends-anomalies")
def get_trends_anomalies(
    table_name: Optional[str] = None,
    z_threshold: Optional[float] = None,
    iqr_multiplier: Optional[float] = None,
    ctx: Dict[str, Any] = Depends(get_current_context),
):
    return analyze_trends_and_anomalies(ctx["workspace_id"], table_name=table_name, z_threshold=z_threshold, iqr_multiplier=iqr_multiplier)


# --- Phase 7: Root Cause Analysis ---
@app.get("/api/analytics/root-cause")
def get_root_cause(
    table_name: Optional[str] = None,
    metric: Optional[str] = None,
    target_period: Optional[str] = None,
    ctx: Dict[str, Any] = Depends(get_current_context),
):
    return perform_root_cause_analysis(ctx["workspace_id"], table_name=table_name, metric=metric, target_period=target_period)


# --- Phase 8: Forecasting ---
@app.get("/api/analytics/forecast")
def get_forecast(
    table_name: Optional[str] = None,
    metric: Optional[str] = None,
    horizon: int = Query(default=3, ge=1, le=12),
    ctx: Dict[str, Any] = Depends(get_current_context),
):
    return generate_forecast(ctx["workspace_id"], table_name=table_name, metric=metric, horizon=horizon)


# --- Phase 9: Recommendations & Action Tracker ---
@app.get("/api/recommendations")
def get_recommendations(ctx: Dict[str, Any] = Depends(get_current_context)):
    return {
        "recommendations": generate_evidence_based_recommendations(ctx["workspace_id"]),
        "actions": list_action_items(ctx["workspace_id"]),
    }


@app.post("/api/actions")
def add_action(req: ActionCreateRequest, ctx: Dict[str, Any] = Depends(get_current_context)):
    item = create_action_item(ctx["workspace_id"], req.model_dump())
    log_audit(ctx["user_id"], ctx["workspace_id"], "ACTION_CREATE", item["title"])
    return item


@app.patch("/api/actions/{item_id}")
def patch_action(item_id: int, req: ActionUpdateRequest, ctx: Dict[str, Any] = Depends(get_current_context)):
    updated = update_action_item(ctx["workspace_id"], item_id, req.model_dump(exclude_none=True))
    if not updated:
        raise HTTPException(status_code=404, detail="Action item not found.")
    return updated


# --- Phase 10: Automated Reports ---
@app.get("/api/reports/types")
def get_report_types():
    return {"report_types": REPORT_TYPES, "formats": ["pdf", "xlsx", "pptx", "csv"]}


@app.post("/api/reports/generate")
def generate_report(req: ReportRequest, ctx: Dict[str, Any] = Depends(get_current_context)):
    try:
        res = generate_report_file(ctx["workspace_id"], req.report_type, req.export_format)
        log_audit(ctx["user_id"], ctx["workspace_id"], "REPORT_GENERATE", f"{req.report_type} ({req.export_format})")
        return {"filename": res["filename"], "format": res["format"], "report_type": res["report_type"], "download_url": f"/api/reports/download/{res['filename']}"}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.get("/api/reports/download/{filename}")
def download_report(filename: str):
    safe_name = Path(filename).name
    fpath = EXPORTS_DIR / safe_name
    if not fpath.exists():
        raise HTTPException(status_code=404, detail="Report file not found.")
    return FileResponse(path=str(fpath), filename=safe_name)


# --- Settings & Audit Logs ---
@app.get("/api/settings")
def get_settings(ctx: Dict[str, Any] = Depends(get_current_context)):
    with get_meta_conn() as conn:
        st = conn.execute("SELECT * FROM workspace_settings WHERE workspace_id = ?", (ctx["workspace_id"],)).fetchone()
        logs = conn.execute(
            "SELECT action, details, created_at FROM audit_logs WHERE workspace_id = ? ORDER BY id DESC LIMIT 30",
            (ctx["workspace_id"],),
        ).fetchall()
    return {"settings": dict(st) if st else {}, "audit_logs": [dict(l) for l in logs]}


@app.patch("/api/settings")
def update_settings(req: SettingsUpdateRequest, ctx: Dict[str, Any] = Depends(get_current_context)):
    updates = req.model_dump(exclude_none=True)
    if not updates:
        return {"ok": True}
    fields = [f"{k} = ?" for k in updates.keys()]
    values = list(updates.values())
    fields.append("updated_at = ?")
    values.append(utc_now())
    values.append(ctx["workspace_id"])
    with get_meta_conn() as conn:
        conn.execute(f"UPDATE workspace_settings SET {', '.join(fields)} WHERE workspace_id = ?", values)
        st = conn.execute("SELECT * FROM workspace_settings WHERE workspace_id = ?", (ctx["workspace_id"],)).fetchone()
    return {"ok": True, "settings": dict(st)}
