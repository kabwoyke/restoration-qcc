"""
restoration_routes.py
----------------------
Flask blueprint for the QCC Restoration console: connects to SF_DOCUMENTS
to look up a batch by name, lists images currently sitting in its
QCCBackups folder (i.e. images eligible for restore), serves backup-file
previews, and restores individual files back to the batch root.
"""
from pathlib import Path

import pyodbc
from flask import Blueprint, request, render_template, jsonify, send_file, abort

from db import _connect
from cropping_core import restore_single_file, backup_target_path, original_path_from_backup
from utils.image_utils import list_images, BACKUP_DIR_NAME
from utils.restoration_helpers import normalize_batch_path, resolve_batch_directory, BATCH_SERVER_ROOT

restoration_bp = Blueprint('restoration_bp', __name__)


# ---------------------------------------------------------------------------
# DB connection config
# ---------------------------------------------------------------------------
# TODO: move these into app config / environment variables rather than
# hardcoding here -- every route below currently duplicates them.
DB_SERVER = "192.168.1.12"
DB_DRIVER = "ODBC Driver 17 for SQL Server"
DB_UID = "st"
DB_PWD = "@Server2018"
DB_NAME = "SF_DOCUMENTS"


def get_db_connection(database=DB_NAME, timeout=8):
    """Shared helper so every route opens connections the same way."""
    return _connect(DB_SERVER, DB_DRIVER, DB_UID, DB_PWD, database=database, timeout=timeout)


# ---------------------------------------------------------------------------
# Pages
# ---------------------------------------------------------------------------

@restoration_bp.get("/home")
def render_restoration_page():
    return render_template("restoration/index.html")


@restoration_bp.get("/settings")
def render_settings_page():
    return render_template("restoration/settings.html")


# ---------------------------------------------------------------------------
# DB connectivity test
# ---------------------------------------------------------------------------

@restoration_bp.post("/db/test")
def test_connection():
    data = request.get_json() or {}

    server = data.get("server")
    driver = data.get("driver", DB_DRIVER)
    uid = data.get("uid")
    pwd = data.get("pwd")
    database = data.get("database", "master")
    timeout = int(data.get("timeout", 8))

    if not server or not uid or not pwd:
        return jsonify({
            "success": False,
            "error": "Missing required params: server, uid, pwd are required."
        }), 400

    try:
        conn = _connect(server, driver, uid, pwd, database=database, timeout=timeout)
        cursor = conn.cursor()
        cursor.execute("SELECT @@VERSION;")
        version_row = cursor.fetchone()
        cursor.close()
        conn.close()

        return jsonify({
            "success": True,
            "server": server,
            "database": database,
            "version": version_row[0] if version_row else None,
        })
    except pyodbc.Error as e:
        return jsonify({
            "success": False,
            "error": str(e),
            "sqlstate": e.args[0] if e.args else None,
        }), 500
    except Exception as e:
        return jsonify({
            "success": False,
            "error": f"Unexpected error: {e}",
        }), 500


# ---------------------------------------------------------------------------
# Fetch a batch + its images + its restorable (backed-up) images
# ---------------------------------------------------------------------------

@restoration_bp.get("/fetch_batches")
def get_batch():
  
    batch_name = request.args.get("batch_name")
    if not batch_name:
        return jsonify({"success": False, "error": "batch_name is required"}), 400

    try:
        conn = get_db_connection()
    except pyodbc.Error as e:
        return jsonify({"success": False, "error": f"DB connection failed: {e}"}), 500

    try:
        cursor = conn.cursor()
        cursor.execute(
            """
            SELECT BatchID, BatchName, BatchDirectory, DocCnt, Status, StatusText
            FROM batchtable
            WHERE BatchName = ?
            """,
            batch_name,
        )
        row = cursor.fetchone()
        cursor.close()
        conn.close()
    except pyodbc.Error as e:
        return jsonify({"success": False, "error": f"Query failed: {e}"}), 500

    if row is None:
        return jsonify({"success": False, "error": f"No batch found named '{batch_name}'"}), 404

    batch_id, db_batch_name, db_batch_directory, doc_cnt, status, status_text = row
    batch_dir = resolve_batch_directory(db_batch_directory)

    if not batch_dir.exists():
        return jsonify({
            "success": False,
            "error": f"Batch directory not found or unreachable: {batch_dir}",
            "batch_id": batch_id,
            "batch_name": db_batch_name,
            "db_batch_directory": db_batch_directory,
        }), 404

    try:
        images = list_images(batch_dir)
    except Exception as e:
        return jsonify({"success": False, "error": f"Failed to list images: {e}"}), 500

    # Restorable images: files currently sitting in QCCBackups, mapped back
    # to the original filename they'd be restored to.
    backup_dir = batch_dir / BACKUP_DIR_NAME
    restorable_images = []
    if backup_dir.exists():
        try:
            for p in list_images(backup_dir):
                rel = p.relative_to(backup_dir)
                original_name = original_path_from_backup(batch_dir, rel).name
                restorable_images.append({
                    "backup_filename": p.name,
                    "original_filename": original_name,
                })
        except Exception as e:
            return jsonify({"success": False, "error": f"Failed to list backup images: {e}"}), 500

    return jsonify({
        "success": True,
        "batch_id": batch_id,
        "batch_name": db_batch_name,
        "batch_directory": str(batch_dir),
        "doc_count_db": doc_cnt,
        "status": status,
        "status_text": status_text,
        "image_count": len(images),
        "images": [img.name for img in images],
        "restorable_images": restorable_images,
    })


# ---------------------------------------------------------------------------
# Preview a backed-up file (what a restore would roll the image back to)
# ---------------------------------------------------------------------------

@restoration_bp.get("/api/preview_file")
def preview_file():
    raw_path = request.args.get("batch_dir")
    filename = request.args.get("filename")
    if not raw_path or not filename:
        abort(400)

    batch_dir = normalize_batch_path(raw_path)

    # Security: only serve files that resolve under the known batch server root
    try:
        batch_dir.resolve().relative_to(BATCH_SERVER_ROOT.resolve())
    except ValueError:
        abort(403)

    backup_dir = batch_dir / BACKUP_DIR_NAME
    backup_path = backup_target_path(backup_dir, filename)

    if not backup_path.exists():
        abort(404)

    return send_file(str(backup_path))


# ---------------------------------------------------------------------------
# Restore a single file from QCCBackups back to the batch root
# ---------------------------------------------------------------------------

@restoration_bp.post("/db/restore_file")
def restore_file():
    data = request.get_json(silent=True) or {}
    raw_path = data.get("batch_dir")
    filename = data.get("filename")

    if not raw_path or not filename:
        return jsonify({
            "success": False,
            "error": "batch_dir and filename are required"
        }), 400

    batch_dir = normalize_batch_path(raw_path)

    if not batch_dir.exists():
        return jsonify({
            "success": False,
            "error": f"batch_dir not found or unreachable: {batch_dir}"
        }), 404

    result = restore_single_file(batch_dir, filename)

    if not result['success']:
        return jsonify(result), 404

    return jsonify(result)