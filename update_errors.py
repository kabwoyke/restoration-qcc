r"""
update_errors.py
----------------
QC Error Recovery Module & Utility.

Recovers batches from error states (e.g., "Auto Cropping Error" [20], "Autofill Error" [23]):
  1. Looks up error batches from SQL Server DB (or specified batch IDs).
  2. Inside BatchDirectory\QCCBackups, finds backed-up images ending with "_1" suffix.
  3. Restores each image back into BatchDirectory by stripping the "_1" suffix.
  4. Resets the batch's Status & StatusText in SQL Server to the chosen target state.

Can be run standalone via CLI or invoked programmatically via `run_error_recovery()`.
"""

import os
import shutil
import pyodbc
from datetime import datetime
from db import _connect, STATUS_MAP, count_images_fast

# Default fallback credentials (can be overridden dynamically)
DRY_RUN = False
SQL_SERVER = "192.168.1.12"
SQL_DATABASE = "SF_DOCUMENTS"
SQL_DRIVER = "ODBC Driver 17 for SQL Server"
SQL_USERNAME = "st"
SQL_PASSWORD = "@Server2018"

BATCH_TABLE = "batchtable"
BATCH_ID_COLUMN = "BatchID"
BATCH_NAME_COLUMN = "BatchName"
BATCH_DIRECTORY_COLUMN = "BatchDirectory"
STATUS_COLUMN = "Status"
STATUS_TEXT_COLUMN = "StatusText"

QCC_BACKUPS_FOLDER_NAME = "QCCBackups"
BACKUP_SUFFIX = "_1"

KNOWN_ERROR_STATUSES = {
    16: "Auto Rotation Error",
    20: "Auto Cropping Error",
    23: "Autofill Error",
    26: "Review Error",
}


def log(msg, log_file=None):
    line = f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {msg}"
    print(line)
    if log_file:
        try:
            with open(log_file, "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except Exception:
            pass


def fetch_db_error_batches(server, driver, database, uid, pwd, status_filter=None):
    """
    Fetch batches currently in error status from SQL Server.
    If `status_filter` is provided, filters by that status text/code;
    otherwise fetches all batches matching known error statuses or containing 'Error' in StatusText.
    """
    conn = _connect(server, driver, uid, pwd, database=database)
    try:
        cursor = conn.cursor()
        params = []

        if status_filter and str(status_filter).strip():
            sf = str(status_filter).strip()
            if sf.isdigit():
                where_clause = f"WHERE {STATUS_COLUMN} = ?"
                params.append(int(sf))
            else:
                where_clause = f"WHERE {STATUS_TEXT_COLUMN} = ?"
                params.append(sf)
        else:
            status_codes = list(KNOWN_ERROR_STATUSES.keys())
            placeholders = ",".join(["?"] * len(status_codes))
            where_clause = (
                f"WHERE {STATUS_COLUMN} IN ({placeholders}) "
                f"OR {STATUS_TEXT_COLUMN} LIKE '%Error%'"
            )
            params.extend(status_codes)

        query = (
            f"SELECT {BATCH_ID_COLUMN}, {BATCH_NAME_COLUMN}, {BATCH_DIRECTORY_COLUMN}, "
            f"{STATUS_COLUMN}, {STATUS_TEXT_COLUMN} "
            f"FROM {BATCH_TABLE} {where_clause}"
        )
        cursor.execute(query, params)
        rows = cursor.fetchall()

        batches = []
        for r in rows:
            batch_id, batch_name, batch_dir, status_code, status_text = r[0], r[1], r[2], r[3], r[4]
            backup_count = count_backup_images(batch_dir)
            batches.append({
                "BatchID": batch_id,
                "BatchName": batch_name,
                "BatchDirectory": batch_dir,
                "Status": status_code,
                "StatusText": status_text,
                "BackupImageCount": backup_count,
            })
        return batches
    finally:
        conn.close()


def count_backup_images(batch_dir):
    r"""Count how many backed-up images exist in BatchDirectory\QCCBackups with suffix `_1`."""
    if not batch_dir or not os.path.isdir(batch_dir):
        return 0
    qcc_path = os.path.join(batch_dir, QCC_BACKUPS_FOLDER_NAME)
    if not os.path.isdir(qcc_path):
        return 0
    count = 0
    for root, _dirs, files in os.walk(qcc_path):
        for filename in files:
            name, _ext = os.path.splitext(filename)
            if name.endswith(BACKUP_SUFFIX):
                count += 1
    return count


def restore_backup_images_for_batch(batch_dir, dry_run=False, logger_func=None):
    r"""
    Copies files from BatchDirectory\QCCBackups back to BatchDirectory,
    stripping the `_1` suffix. Returns (copied_count, skipped_count).
    """
    if not batch_dir or not os.path.isdir(batch_dir):
        if logger_func:
            logger_func(f"WARNING: Batch directory missing: {batch_dir}")
        return 0, 0

    qcc_path = os.path.join(batch_dir, QCC_BACKUPS_FOLDER_NAME)
    if not os.path.isdir(qcc_path):
        if logger_func:
            logger_func(f"WARNING: No {QCC_BACKUPS_FOLDER_NAME} folder at: {qcc_path}")
        return 0, 0

    copied = 0
    skipped = 0

    for root, _dirs, files in os.walk(qcc_path):
        for filename in files:
            name, ext = os.path.splitext(filename)
            if not name.endswith(BACKUP_SUFFIX):
                skipped += 1
                continue

            src_path = os.path.join(root, filename)
            new_name = name[:-len(BACKUP_SUFFIX)]
            new_filename = new_name + ext
            dst_path = os.path.join(batch_dir, new_filename)

            if dry_run:
                if logger_func:
                    logger_func(f"[DRY RUN] Would copy: {src_path} -> {dst_path}")
            else:
                try:
                    shutil.copy2(src_path, dst_path)
                    copied += 1
                    if logger_func:
                        logger_func(f"Copied: {src_path} -> {dst_path}")
                except Exception as e:
                    if logger_func:
                        logger_func(f"ERROR copying {src_path} -> {dst_path}: {e}")

    return copied, skipped


def run_error_recovery(server, driver, database, uid, pwd, batch_list,
                       target_status_code, target_status_text, dry_run=False):
    """
    Programmatically run error recovery on a list of batches.
    `batch_list`: list of dicts containing BatchID and BatchDirectory.
    `target_status_code`: numeric code (e.g. 1000, 18, 21).
    `target_status_text`: string (e.g. "Ready for Quality Control", "Ready For Auto Cropping").
    """
    conn = _connect(server, driver, uid, pwd, database=database)
    logs = []

    def _log(msg):
        line = f"[{datetime.now():%H:%M:%S}] {msg}"
        logs.append(line)

    _log(f"Starting Error Recovery on {len(batch_list)} batch(es). Target Status: '{target_status_text}' ({target_status_code}). Dry Run: {dry_run}")

    summary = {"processed": 0, "copied_total": 0, "errors": 0}

    try:
        cursor = conn.cursor()
        for b in batch_list:
            b_id = b.get("BatchID")
            b_dir = b.get("BatchDirectory")
            b_name = b.get("BatchName", f"Batch {b_id}")

            _log(f"Processing batch {b_id} ({b_name})...")

            if not b_dir or not os.path.isdir(b_dir):
                _log(f"ERROR: Batch directory not found on disk: {b_dir}")
                summary["errors"] += 1
                continue

            try:
                copied, _skipped = restore_backup_images_for_batch(b_dir, dry_run=dry_run, logger_func=_log)
                summary["copied_total"] += copied

                if dry_run:
                    _log(f"[DRY RUN] Would update Batch {b_id} -> Status={target_status_code} ({target_status_text})")
                else:
                    cursor.execute(
                        f"UPDATE {BATCH_TABLE} SET {STATUS_COLUMN} = ?, {STATUS_TEXT_COLUMN} = ? WHERE {BATCH_ID_COLUMN} = ?",
                        (target_status_code, target_status_text, b_id)
                    )
                    conn.commit()
                    _log(f"Updated Batch {b_id} -> Status={target_status_code} ({target_status_text})")

                summary["processed"] += 1
            except Exception as e:
                _log(f"ERROR processing batch {b_id}: {e}")
                summary["errors"] += 1

        _log(f"Recovery finished. Processed: {summary['processed']}/{len(batch_list)}, Images Restored: {summary['copied_total']}, Errors: {summary['errors']}")
        return {
            "ok": True,
            "summary": summary,
            "logs": logs,
        }
    except Exception as e:
        _log(f"Database error during recovery: {e}")
        return {
            "ok": False,
            "error": str(e),
            "logs": logs,
        }
    finally:
        conn.close()


def main():
    log("=" * 70)
    log(f"QC Error Recovery run started. DRY_RUN = {DRY_RUN}")
    log("=" * 70)

    conn = _connect(SQL_SERVER, SQL_DRIVER, SQL_USERNAME, SQL_PASSWORD, database=SQL_DATABASE)
    try:
        cursor = conn.cursor()
        query = f"SELECT {BATCH_ID_COLUMN}, {BATCH_DIRECTORY_COLUMN}, {STATUS_COLUMN} FROM {BATCH_TABLE} WHERE {STATUS_COLUMN} IN (20, 23)"
        cursor.execute(query)
        rows = cursor.fetchall()
        batches = [{"BatchID": r[0], "BatchDirectory": r[1], "Status": r[2]} for r in rows]

        res = run_error_recovery(
            SQL_SERVER, SQL_DRIVER, SQL_DATABASE, SQL_USERNAME, SQL_PASSWORD,
            batches, target_status_code=1000, target_status_text="Ready for Quality Control",
            dry_run=DRY_RUN
        )
        for l in res.get("logs", []):
            log(l)
    finally:
        conn.close()


if __name__ == "__main__":
    main()