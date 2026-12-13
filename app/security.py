import base64
import hashlib
import hmac
import json
import re
import secrets
import sqlite3
import time
from collections import defaultdict, deque
from pathlib import Path
from typing import Dict, Optional, Tuple

from .config import ALLOWED_EXTENSIONS, MAX_UPLOAD_BYTES, SECRET_KEY, TOKEN_TTL_SECONDS

# In-memory sliding window rate limiter: key -> deque[timestamps]
_RATE_BUCKETS: Dict[str, deque] = defaultdict(deque)


def check_rate_limit(key: str, max_requests: int = 10, window_seconds: int = 60) -> bool:
    now = time.time()
    q = _RATE_BUCKETS[key]
    while q and q[0] <= now - window_seconds:
        q.popleft()
    if len(q) >= max_requests:
        return False
    q.append(now)
    return True


def hash_password(password: str, salt: Optional[str] = None) -> str:
    if salt is None:
        salt = secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), 120_000)
    return f"{salt}${dk.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
    try:
        salt, _ = stored_hash.split("$", 1)
    except ValueError:
        return False
    candidate = hash_password(password, salt)
    return hmac.compare_digest(candidate, stored_hash)


def create_access_token(user_id: int, username: str, role: str = "analyst") -> str:
    payload = {
        "uid": user_id,
        "sub": username,
        "role": role,
        "exp": int(time.time()) + TOKEN_TTL_SECONDS,
    }
    raw = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    b64 = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    sig = hmac.new(SECRET_KEY.encode("utf-8"), b64.encode("ascii"), hashlib.sha256).hexdigest()
    return f"{b64}.{sig}"


def verify_access_token(token: str) -> Optional[dict]:
    try:
        b64, sig = token.split(".", 1)
        expected_sig = hmac.new(SECRET_KEY.encode("utf-8"), b64.encode("ascii"), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(sig, expected_sig):
            return None
        padded = b64 + "=" * (-len(b64) % 4)
        payload = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))
        if payload.get("exp", 0) < int(time.time()):
            return None
        return payload
    except Exception:
        return None


def validate_upload_file(filename: str, size_bytes: int) -> Tuple[bool, str]:
    if not filename or "\x00" in filename:
        return False, "Invalid filename."
    safe_name = Path(filename).name
    if ".." in filename or safe_name != filename.replace("\\", "/").split("/")[-1]:
        return False, "Invalid file path."
    ext = Path(safe_name).suffix.lower()
    if ext not in ALLOWED_EXTENSIONS:
        return False, f"Unsupported file extension '{ext}'. Allowed: {', '.join(sorted(ALLOWED_EXTENSIONS))}."
    if size_bytes <= 0:
        return False, "Uploaded file is empty."
    if size_bytes > MAX_UPLOAD_BYTES:
        return False, f"File exceeds maximum size limit of {MAX_UPLOAD_BYTES // (1024 * 1024)} MB."
    return True, ""


def sanitize_identifier(name: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9_]+", "_", str(name).strip()).strip("_").lower()
    if not cleaned:
        cleaned = "col"
    if cleaned[0].isdigit():
        cleaned = f"c_{cleaned}"
    return cleaned[:64]


_FORBIDDEN_SQL_KEYWORDS = {
    "INSERT", "UPDATE", "DELETE", "DROP", "ALTER", "CREATE", "REPLACE",
    "TRUNCATE", "ATTACH", "DETACH", "PRAGMA", "VACUUM", "REINDEX",
    "GRANT", "REVOKE", "EXEC", "EXECUTE", "MERGE", "CALL", "LOAD_EXTENSION",
    "SQLITE_MASTER", "SQLITE_SCHEMA", "SQLITE_TEMP_MASTER", "RANDOMBLOB", "ZEROBLOB",
}


def _strip_sql_comments_and_strings(sql: str) -> str:
    sql_no_block = re.sub(r"/\*.*?\*/", " ", sql, flags=re.DOTALL)
    sql_no_line = re.sub(r"--[^\n]*", " ", sql_no_block)
    sql_no_str = re.sub(r"'(?:''|[^'])*'", " '' ", sql_no_line)
    return sql_no_str


def validate_readonly_sql(sql: str) -> Tuple[bool, str]:
    if not sql or not sql.strip():
        return False, "SQL query cannot be empty."

    cleaned = sql.strip().rstrip(";").strip()
    stripped = _strip_sql_comments_and_strings(cleaned)

    if ";" in stripped:
        return False, "Multiple SQL statements are not permitted in a single execution."

    tokens = re.findall(r"[A-Za-z_][A-Za-z0-9_]*", stripped.upper())
    if not tokens:
        return False, "Invalid SQL query."

    first_kw = tokens[0]
    if first_kw not in {"SELECT", "WITH", "EXPLAIN"}:
        return False, f"Only read-only SELECT / WITH queries are allowed (found '{first_kw}')."

    for kw in tokens:
        if kw in _FORBIDDEN_SQL_KEYWORDS:
            return False, f"Forbidden SQL keyword '{kw}' detected. Read-only workspace enforced."

    return True, ""


def sqlite_readonly_authorizer(action, arg1, arg2, db_name, trigger_name):
    # Block system catalog tables and dangerous functions
    if action == sqlite3.SQLITE_READ and arg1 and str(arg1).lower().startswith("sqlite_"):
        return sqlite3.SQLITE_DENY
    if action == sqlite3.SQLITE_FUNCTION and arg2 and str(arg2).lower() in {"load_extension", "randomblob", "zeroblob"}:
        return sqlite3.SQLITE_DENY
    if action in (sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_FUNCTION):
        return sqlite3.SQLITE_OK
    return sqlite3.SQLITE_DENY
