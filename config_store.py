"""
config_store.py
----------------
Small JSON-file-backed settings store.

CHANGES in this version:
  * Added `db_connections` -- one saved connection (server/driver/uid/database,
    NEVER the password) per stage: rotation / crop / autofill. This is what
    lets the scheduler poll a different database per stage instead of the
    single shared `db_last` that used to get overwritten by whichever stage
    connected last.
  * Replaced the two confusing chain booleans (`chain_rotation_to_crop`,
    `chain_crop_to_autofill`) with a single explicit dropdown value:
    `scheduler.rotation_next` = "none" | "crop" | "autofill".
    `_migrate()` reads old settings.json files that still have the booleans
    and converts them once, so existing installs don't lose their setting.
"""
import json
import threading
from pathlib import Path

DATA_DIR = Path(__file__).parent / "data"
SETTINGS_PATH = DATA_DIR / "settings.json"

_LOCK = threading.Lock()

DEFAULTS = {
    "pipeline": {
        "rotation": {
            "in_status": "Ready For Auto Rotation",
            "out_status": "Ready For Auto Cropping",
            "out_code": 18,
            "status_column": "StatusText",
        },
        "crop": {
            "in_status": "Ready For Auto Cropping",
            "out_status": "Ready For AutoFill",
            "out_code": 21,
            "status_column": "StatusText",
        },
        "autofill": {
            "in_status": "Ready For AutoFill",
            "out_status": "Ready For Review",
            "out_code": 24,
            "status_column": "StatusText",
        },
    },
    "orientation_models": [
        {"name": "Default", "match": "", "model_paths": []}
    ],
    "scheduler": {
        "rotation": {
            "enabled": True,
            "interval_minutes": 5,    # matches scheduler.SCHEDULE_INTERVAL_MINUTES
            "batch_count_trigger": 3, # matches scheduler.BATCH_COUNT_THRESHOLD
        },
        "crop": {
            "enabled": True,
            "interval_minutes": 5,
            "batch_count_trigger": 3,
            "threshold": 150,
        },
        "autofill": {
            "enabled": True,
            "interval_minutes": 5,
            "batch_count_trigger": 3,
            "threshold": 60,
        },
        # Single either/or choice. Replaces chain_rotation_to_crop /
        # chain_crop_to_autofill. One of: "none", "crop", "autofill".
        "rotation_next": "crop",
    },
    "ollama": {
        "enabled": False,
        "base_url": "http://localhost:11434",
        "model": "llava",
        "trigger": "low_confidence",
        "confidence_threshold": 0.55,
        "timeout_seconds": 45,
        # Independent toggle for the new selective/prompt-driven rotation
        # fallback (see ollama_selective_rotate.py). Kept separate from the
        # per-page orientation fallback above so turning one on doesn't
        # silently turn on the other.
        "selective_enabled": False,
        "selective_model": "qwen2.5vl",
    },
    "theme": "dark",
    # Legacy single global connection. Kept only so older settings.json
    # files still parse; no longer written to by the app. Prefer
    # `db_connections` below.
    "db_last": {
        "server": "", "driver": "ODBC Driver 17 for SQL Server", "uid": "", "database": "",
    },
    # Per-stage saved connection info (list of connections per stage).
    "db_connections": {
        "rotation": [],
        "crop": [],
        "autofill": [],
    },
}


def _deep_merge(base, overrides):
    out = dict(base)
    for k, v in overrides.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def _migrate(settings):
    """One-way migration for settings.json files saved by the old version."""
    sched = settings.get("scheduler", {})
    if "rotation_next" not in sched:
        if sched.get("chain_rotation_to_crop"):
            sched["rotation_next"] = "crop"
        elif sched.get("chain_crop_to_autofill"):
            sched["rotation_next"] = "crop"
        else:
            sched["rotation_next"] = "crop"
    sched.pop("chain_rotation_to_crop", None)
    sched.pop("chain_crop_to_autofill", None)
    settings["scheduler"] = sched

    # Migrate legacy single dict db_connections to list per stage
    db_conns = settings.get("db_connections", {})
    for stage in ("rotation", "crop", "autofill"):
        val = db_conns.get(stage)
        if isinstance(val, dict):
            if val.get("server") and val.get("database"):
                db_conns[stage] = [val]
            else:
                db_conns[stage] = []
        elif not isinstance(val, list):
            db_conns[stage] = []
    settings["db_connections"] = db_conns
    return settings


def load():
    with _LOCK:
        if not SETTINGS_PATH.exists():
            return json.loads(json.dumps(DEFAULTS))
        try:
            with open(SETTINGS_PATH, 'r', encoding='utf-8') as f:
                saved = json.load(f)
        except Exception:
            return json.loads(json.dumps(DEFAULTS))
        merged = _deep_merge(DEFAULTS, saved)
        return _migrate(merged)


def save(settings):
    with _LOCK:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        tmp = SETTINGS_PATH.with_suffix('.tmp')
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(settings, f, indent=2)
        tmp.replace(SETTINGS_PATH)


def update(patch):
    current = load()
    merged = _deep_merge(current, patch)
    save(merged)
    return merged


def get_stage_connections(stage):
    """Retrieve all saved database connections for a stage."""
    conns = load().get("db_connections", {}).get(stage, [])
    if isinstance(conns, dict):
        return [conns] if conns.get("server") and conns.get("database") else []
    return conns if isinstance(conns, list) else []


def set_stage_connection(stage, server, driver, uid, database, pwd=""):
    """Add or update a database connection for a stage, persisting credentials for scheduler polling."""
    if stage not in ("rotation", "crop", "autofill"):
        raise ValueError(f"Unknown stage: {stage}")
    current_conns = list(get_stage_connections(stage))
    updated = False
    for conn in current_conns:
        if conn.get("server") == server and conn.get("database") == database:
            conn["driver"] = driver
            conn["uid"] = uid
            if pwd:
                conn["pwd"] = pwd
            updated = True
            break
    if not updated:
        current_conns.append({
            "server": server, "driver": driver, "database": database, "uid": uid, "pwd": pwd,
        })
    db_map = load().get("db_connections", {})
    db_map[stage] = current_conns
    return update({"db_connections": db_map})


def remove_stage_connection(stage, server, database):
    """Remove a saved database connection for a stage."""
    if stage not in ("rotation", "crop", "autofill"):
        raise ValueError(f"Unknown stage: {stage}")
    current_conns = get_stage_connections(stage)
    filtered = [c for c in current_conns if not (c.get("server") == server and c.get("database") == database)]
    db_map = load().get("db_connections", {})
    db_map[stage] = filtered
    return update({"db_connections": db_map})