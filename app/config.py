import os
import secrets
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
STORAGE_DIR = BASE_DIR / "storage"
UPLOADS_DIR = STORAGE_DIR / "uploads"
EXPORTS_DIR = STORAGE_DIR / "exports"
META_DB_PATH = STORAGE_DIR / "app_metadata.db"

UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
EXPORTS_DIR.mkdir(parents=True, exist_ok=True)


def _load_or_create_secret() -> str:
    env_key = os.environ.get("ABA_SECRET_KEY", "").strip()
    if env_key:
        return env_key
    key_file = STORAGE_DIR / ".secret_key"
    if key_file.exists():
        return key_file.read_text(encoding="utf-8").strip()
    generated = secrets.token_hex(32)
    key_file.write_text(generated, encoding="utf-8")
    try:
        os.chmod(key_file, 0o600)
    except Exception:
        pass
    return generated


SECRET_KEY = _load_or_create_secret()
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "")
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-2.5-flash")

MAX_UPLOAD_BYTES = 50 * 1024 * 1024  # 50 MB
ALLOWED_EXTENSIONS = {".csv", ".xlsx", ".xls"}
TOKEN_TTL_SECONDS = 60 * 60 * 24  # 24 hours
DEFAULT_SQL_ROW_LIMIT = 1000
