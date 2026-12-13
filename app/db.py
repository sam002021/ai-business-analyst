import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from .config import META_DB_PATH, STORAGE_DIR
from .security import hash_password


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


@contextmanager
def get_meta_conn():
    conn = sqlite3.connect(str(META_DB_PATH), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def init_meta_db():
    with get_meta_conn() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT UNIQUE NOT NULL,
                full_name TEXT NOT NULL,
                password_hash TEXT NOT NULL,
                role TEXT NOT NULL DEFAULT 'analyst',
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS workspaces (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                name TEXT NOT NULL,
                db_path TEXT NOT NULL,
                created_at TEXT NOT NULL,
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS datasets (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                workspace_id INTEGER NOT NULL,
                original_filename TEXT NOT NULL,
                stored_path TEXT NOT NULL,
                file_type TEXT NOT NULL,
                file_size_bytes INTEGER NOT NULL,
                quality_score REAL NOT NULL DEFAULT 0,
                profiling_json TEXT NOT NULL,
                relationships_json TEXT NOT NULL DEFAULT '[]',
                created_at TEXT NOT NULL,
                FOREIGN KEY (workspace_id) REFERENCES workspaces(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS dataset_tables (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                dataset_id INTEGER NOT NULL,
                workspace_id INTEGER NOT NULL,
                sheet_name TEXT NOT NULL,
                table_name TEXT NOT NULL,
                row_count INTEGER NOT NULL,
                col_count INTEGER NOT NULL,
                columns_json TEXT NOT NULL,
                primary_key_candidate TEXT,
                created_at TEXT NOT NULL,
                FOREIGN KEY (dataset_id) REFERENCES datasets(id) ON DELETE CASCADE,
                FOREIGN KEY (workspace_id) REFERENCES workspaces(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS custom_kpis (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                workspace_id INTEGER NOT NULL,
                name TEXT NOT NULL,
                definition TEXT NOT NULL,
                formula TEXT NOT NULL,
                sql_expression TEXT NOT NULL,
                unit TEXT NOT NULL DEFAULT 'number',
                created_at TEXT NOT NULL,
                FOREIGN KEY (workspace_id) REFERENCES workspaces(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS saved_queries (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                workspace_id INTEGER NOT NULL,
                title TEXT NOT NULL,
                sql_text TEXT NOT NULL,
                description TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                FOREIGN KEY (workspace_id) REFERENCES workspaces(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS query_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                workspace_id INTEGER NOT NULL,
                natural_language TEXT,
                sql_text TEXT NOT NULL,
                execution_ms REAL NOT NULL,
                row_count INTEGER NOT NULL,
                status TEXT NOT NULL,
                error_message TEXT,
                created_at TEXT NOT NULL,
                FOREIGN KEY (workspace_id) REFERENCES workspaces(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS action_items (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                workspace_id INTEGER NOT NULL,
                title TEXT NOT NULL,
                problem TEXT NOT NULL,
                evidence TEXT NOT NULL,
                business_impact TEXT NOT NULL,
                recommended_action TEXT NOT NULL,
                priority TEXT NOT NULL DEFAULT 'Medium',
                expected_outcome TEXT NOT NULL,
                owner TEXT NOT NULL DEFAULT 'Unassigned',
                deadline TEXT,
                status TEXT NOT NULL DEFAULT 'Proposed',
                outcome_notes TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                FOREIGN KEY (workspace_id) REFERENCES workspaces(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS workspace_settings (
                workspace_id INTEGER PRIMARY KEY,
                z_score_threshold REAL NOT NULL DEFAULT 2.5,
                iqr_multiplier REAL NOT NULL DEFAULT 1.5,
                theme TEXT NOT NULL DEFAULT 'dark',
                currency_symbol TEXT NOT NULL DEFAULT '$',
                updated_at TEXT NOT NULL,
                FOREIGN KEY (workspace_id) REFERENCES workspaces(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS audit_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER,
                workspace_id INTEGER,
                action TEXT NOT NULL,
                details TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL
            );
            """
        )

        # Ensure default demo analyst user & workspace exist
        row = conn.execute("SELECT id FROM users WHERE username = ?", ("analyst@company.com",)).fetchone()
        if not row:
            cur = conn.execute(
                "INSERT INTO users (username, full_name, password_hash, role, created_at) VALUES (?, ?, ?, ?, ?)",
                ("analyst@company.com", "Principal Analyst", hash_password("Analyst@2026"), "admin", utc_now()),
            )
            uid = cur.lastrowid
            ws_db = str(STORAGE_DIR / f"workspace_user_{uid}.db")
            ws_cur = conn.execute(
                "INSERT INTO workspaces (user_id, name, db_path, created_at) VALUES (?, ?, ?, ?)",
                (uid, "Default Analytics Workspace", ws_db, utc_now()),
            )
            ws_id = ws_cur.lastrowid
            conn.execute(
                "INSERT INTO workspace_settings (workspace_id, z_score_threshold, iqr_multiplier, theme, currency_symbol, updated_at) VALUES (?, 2.5, 1.5, 'dark', '$', ?)",
                (ws_id, utc_now()),
            )


def log_audit(user_id: Optional[int], workspace_id: Optional[int], action: str, details: str = ""):
    with get_meta_conn() as conn:
        conn.execute(
            "INSERT INTO audit_logs (user_id, workspace_id, action, details, created_at) VALUES (?, ?, ?, ?, ?)",
            (user_id, workspace_id, action, details[:1000], utc_now()),
        )
