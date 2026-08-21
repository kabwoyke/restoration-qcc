from utils.image_utils import count_images

LAST_DB_CREDS = {'server': None, 'driver': None, 'database': None, 'uid': None, 'pwd': None}

# Only these logical filter keys are ever allowed to reach SQL. Anything else
# in a request body is silently ignored -- this is what makes the new
# multi-column filter endpoint schema-safe.
ALLOWED_FILTER_COLUMNS = {
    'batch_id': 'BatchID',
    'batch_name': 'BatchName',
}


def _connect(server, driver, uid, pwd, database="master", timeout=8):
    import pyodbc
    # Attempt 1: Standard connection with Encrypt=no (most compatible for local/LAN SQL Server instances)
    try:
        conn_str = (
            f"DRIVER={{{driver}}};"
            f"SERVER={server};"
            f"DATABASE={database};"
            f"UID={uid};"
            f"PWD={pwd};"
            "Encrypt=no;"
            "TrustServerCertificate=yes;"
        )
        return pyodbc.connect(conn_str, timeout=timeout)
    except Exception:
        pass

    # Attempt 2: Encrypt=yes with TrustServerCertificate=yes
    try:
        conn_str = (
            f"DRIVER={{{driver}}};"
            f"SERVER={server};"
            f"DATABASE={database};"
            f"UID={uid};"
            f"PWD={pwd};"
            "Encrypt=yes;"
            "TrustServerCertificate=yes;"
        )
        return pyodbc.connect(conn_str, timeout=timeout)
    except Exception:
        pass

    # Attempt 3: Bare minimum connection string fallback
    conn_str = (
        f"DRIVER={{{driver}}};"
        f"SERVER={server};"
        f"DATABASE={database};"
        f"UID={uid};"
        f"PWD={pwd};"
        "Encrypt=yes;"
        "TrustServerCertificate=yes;"
    )
    return pyodbc.connect(conn_str, timeout=timeout)


def list_server_databases(server, driver, uid, pwd):
    conn = _connect(server, driver, uid, pwd, database="master")
    try:
        cursor = conn.cursor()
        cursor.execute("SELECT name FROM sys.databases WHERE database_id > 4 ORDER BY name")
        return [row[0] for row in cursor.fetchall()]
    finally:
        conn.close()


def count_images_fast(batch_dir):
    """Fast non-blocking image count check for UNC network paths."""
    if not batch_dir:
        return 0
    try:
        p = Path(batch_dir)
        if not p.exists():
            return 0
        return sum(1 for f in p.iterdir() if f.is_file() and f.suffix.lower() in ('.jpg', '.jpeg', '.tif', '.tiff', '.png'))
    except Exception:
        return 0


def get_batches_from_db(server, driver, database, uid, pwd,
                        status_filter="Ready For Quality Control",
                        status_column="StatusText",
                        fetch_image_counts=True):
    """
    Fetch batches with given status_filter on the specified status_column.
    Also tries to get DocumentType; falls back gracefully if column missing.
    """
    conn = _connect(server, driver, uid, pwd, database=database)
    try:
        cursor = conn.cursor()
        has_doc_type = True
        try:
            cursor.execute(
                f"""
                SELECT BatchID, BatchName, BatchDirectory, DocumentType
                FROM batchtable
                WHERE {status_column} = ?
                """,
                status_filter,
            )
            rows = cursor.fetchall()
        except Exception:
            has_doc_type = False
            cursor.execute(
                f"""
                SELECT BatchID, BatchName, BatchDirectory
                FROM batchtable
                WHERE {status_column} = ?
                """,
                status_filter,
            )
            rows = cursor.fetchall()

        out = []
        for r in rows:
            batch_dir = r.BatchDirectory
            out.append({
                'BatchID': r.BatchID,
                'BatchName': r.BatchName,
                'BatchDirectory': batch_dir,
                'DocumentType': (getattr(r, 'DocumentType', None) if has_doc_type else None),
                'ImageCount': count_images_fast(batch_dir) if (fetch_image_counts and batch_dir) else 0,
            })
        return out
    finally:
        conn.close()


def _parse_batch_ids_arg(batch_id_str):
    """
    Parse a string like '1322, 1323, 1325-1330' into explicit BatchIDs or (min, max) range.
    Returns (id_list, min_id, max_id)
    """
    if not batch_id_str or not str(batch_id_str).strip():
        return None, None, None
    s = str(batch_id_str).strip()
    if '-' in s and ',' not in s:
        parts = [p.strip() for p in s.split('-') if p.strip()]
        if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
            return None, int(parts[0]), int(parts[1])
    ids = []
    for item in s.split(','):
        item = item.strip()
        if not item:
            continue
        if '-' in item:
            sub = [p.strip() for p in item.split('-') if p.strip()]
            if len(sub) == 2 and sub[0].isdigit() and sub[1].isdigit():
                ids.extend(range(int(sub[0]), int(sub[1]) + 1))
        elif item.isdigit():
            ids.append(int(item))
    if ids:
        return ids, None, None
    return None, None, None


def search_batches(server, driver, database, uid, pwd,
                   status_filter=None, status_column="StatusText",
                   batch_id=None, batch_name=None,
                   batch_id_min=None, batch_id_max=None):
    """
    Same shape of result as get_batches_from_db, but supports extra
    BatchID list ('1322, 1323'), BatchID range ('1322-1330'), and BatchName filters.
    """
    if status_column not in ("StatusText",):
        status_column = "StatusText"

    conditions = []
    params = []
    if status_filter:
        conditions.append(f"{status_column} = ?")
        params.append(status_filter)

    if batch_id:
        id_list, b_min, b_max = _parse_batch_ids_arg(batch_id)
        if id_list:
            placeholders = ','.join(['?'] * len(id_list))
            conditions.append(f"{ALLOWED_FILTER_COLUMNS['batch_id']} IN ({placeholders})")
            params.extend(id_list)
        elif b_min is not None and b_max is not None:
            conditions.append(f"{ALLOWED_FILTER_COLUMNS['batch_id']} BETWEEN ? AND ?")
            params.extend([b_min, b_max])
        else:
            conditions.append(f"{ALLOWED_FILTER_COLUMNS['batch_id']} = ?")
            params.append(batch_id)

    if batch_name:
        conditions.append(f"{ALLOWED_FILTER_COLUMNS['batch_name']} LIKE ?")
        params.append(f"%{batch_name}%")

    if batch_id_min is not None and str(batch_id_min).strip() != '' and not (batch_id and '-' in str(batch_id)):
        try:
            conditions.append(f"{ALLOWED_FILTER_COLUMNS['batch_id']} >= ?")
            params.append(int(batch_id_min))
        except ValueError:
            pass
    if batch_id_max is not None and str(batch_id_max).strip() != '' and not (batch_id and '-' in str(batch_id)):
        try:
            conditions.append(f"{ALLOWED_FILTER_COLUMNS['batch_id']} <= ?")
            params.append(int(batch_id_max))
        except ValueError:
            pass

    where_sql = f"WHERE {' AND '.join(conditions)}" if conditions else ""

    conn = _connect(server, driver, uid, pwd, database=database)
    try:
        cursor = conn.cursor()
        has_doc_type = True
        try:
            cursor.execute(
                f"SELECT BatchID, BatchName, BatchDirectory, DocumentType FROM batchtable {where_sql}",
                params,
            )
            rows = cursor.fetchall()
        except Exception:
            has_doc_type = False
            cursor.execute(
                f"SELECT BatchID, BatchName, BatchDirectory FROM batchtable {where_sql}",
                params,
            )
            rows = cursor.fetchall()

        out = []
        for r in rows:
            batch_dir = r.BatchDirectory
            out.append({
                'BatchID': r.BatchID,
                'BatchName': r.BatchName,
                'BatchDirectory': batch_dir,
                'DocumentType': (getattr(r, 'DocumentType', None) if has_doc_type else None),
                'ImageCount': count_images(batch_dir) if batch_dir else 0,
            })
        return out
    finally:
        conn.close()


def count_batches_from_db(server, driver, database, uid, pwd,
                          status_filter, status_column="StatusText"):
    conn = _connect(server, driver, uid, pwd, database=database)
    try:
        cursor = conn.cursor()
        cursor.execute(f"SELECT COUNT(*) FROM batchtable WHERE {status_column} = ?", status_filter)
        row = cursor.fetchone()
        return int(row[0]) if row else 0
    finally:
        conn.close()


STATUS_MAP = {
    "Scan New Batch": 1,
    "Scan Complete": 2,
    "Scan Open": 3,
    "Scan Hold": 4,
    "Batch Error": 5,
    "Ready for QA": 6,
    "PostScan Complete": 7,
    "PostScan Error": 8,
    "PostScan Processing": 9,
    "Kofax Authentication Error": 10,
    "Blank Page removal in progress": 11,
    "Ready for Blank Page removal": 12,
    "Rescans": 13,
    "Blank Page Removal Complete": 14,
    "Auto Rotation In Progress": 15,
    "Auto Rotation Error": 16,
    "Ready For Auto Rotation": 17,
    "Ready For Auto Cropping": 18,
    "Auto Cropping In Progress": 19,
    "Auto Cropping Error": 20,
    "Ready For AutoFill": 21,
    "Autofill inprogress": 22,
    "Autofill Error": 23,
    "Ready For Review": 24,
    "Review In Progress": 25,
    "Review Error": 26,
    "Cleanup In Progress": 200,
    "Cleanup Complete": 201,
    "Cleanup Error": 202,
    "Ready for Quality Control": 1000,
    "Quality Control In Progress": 1001,
    "Quality Control Complete": 1002,
    "Quality Control Error": 1003,
    "Quality Control Evaluation In Progress": 1004,
    "Ready for Post Scan": 1005,
    "Ready for Automatic Validation": 1006,
    "Automatic Validation In Progress": 1007,
    "Automatic Validation Error": 1008,
    "Ready For Manual Validation": 1009,
    "Manual Validation In Progress": 1010,
    "Ready For Verification": 1011,
    "Image Manipulation In Progress": 2000,
    "Image Manipulation Error": 2001,
    "Image Manipulation Complete": 2002,
    "PostScan Output In Progress": 2003,
    "PostScan Output Error": 2004,
    "PostScan Output Complete": 2005,
    "Ready for PostScan DocNetics": 2050,
    "PostScan DocNetics In Progress": 2051,
    "PostScan DocNetics Error": 2052,
    "PostScan DocNetics Complete": 2053,
    "Ready for Batch Assembler": 2054,
    "Batch Assembler In Progress": 2055,
    "Batch Assembler Error": 2056,
    "Batch Assembler Complete": 2057,
    "Ready for Custom Assembly": 2058,
    "Custom Assembly In Progress": 2059,
    "Custom Assembly Error": 2060,
    "Custom Assembly Complete": 2061,
    "Ready for Lookup": 2062,
    "Ready for Cloud Capture Export": 2070,
    "Cloud Capture Export In Progress": 2071,
    "Cloud Capture Export Error": 2072,
    "Cloud Capture Export Complete": 2073,
    "Ready for Cloud Capture Import": 2074,
    "Cloud Capture Import In Progress": 2075,
    "Cloud Capture Import Error": 2076,
    "Cloud Capture Processing": 2077,
    "Cloud Capture Complete": 2078,
    "Ready For Automatic Image Insert": 2500,
    "Automatic Image Insert In Progress": 2501,
    "Automatic Image Insert Error": 2502,
    "Automatic Image Insert Processing": 2503,
    "Automatic Image Insert Complete": 2504,
    "Automatic Image Insert Incomplete": 2505
}


def update_batch_status(server, driver, database, uid, pwd, batch_id,
                        status_text="Ready For Auto Cropping", status_code=None,
                        status_column="StatusText", retries=3):
    if status_code is None:
        status_code = STATUS_MAP.get(status_text, 0)
    last_err = None
    for attempt in range(retries):
        try:
            conn = _connect(server, driver, uid, pwd, database=database)
            try:
                cursor = conn.cursor()
                cursor.execute(
                    f"""
                    UPDATE batchtable
                    SET {status_column} = ?, Status = ?
                    WHERE BatchID = ?
                    """,
                    status_text, status_code, batch_id,
                )
                conn.commit()
                return True
            finally:
                conn.close()
        except Exception as e:
            last_err = e
            if attempt < retries - 1:
                time.sleep(1)
    if last_err:
        raise last_err


def distinct_statuses(server, driver, database, uid, pwd, status_column="StatusText"):
    """Fetch distinct values from the given status column."""
    conn = _connect(server, driver, uid, pwd, database=database)
    try:
        cursor = conn.cursor()
        cursor.execute(f"SELECT DISTINCT {status_column} FROM batchtable ORDER BY {status_column}")
        return [row[0] for row in cursor.fetchall()]
    finally:
        conn.close()


def _parse_servers(server_str):
    """Split comma-separated server list, strip whitespace."""
    return [s.strip() for s in server_str.split(',') if s.strip()]