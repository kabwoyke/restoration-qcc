"""
QCC Pipeline -- Flask UI around cropping_core.py + orientation_core.py + autofill_core.py

CHANGES in this version (see DOCUMENTATION.md for the full writeup):
  1. STAGE_DB_CREDS replaces the single global LAST_DB_CREDS. Each stage
     (rotation/crop/autofill) now keeps its own last-connected DB creds, and
     the scheduler polls each stage with ITS OWN creds instead of whichever
     stage connected most recently. This was the root cause of "two places
     to fill in" / scheduler cross-talk / status-fetch failures.
  2. /api/db/batches accepts an optional `stage` field to know which
     stage's slot to remember the connection in, and optional `batch_id` /
     `batch_name` filters (schema-safe, allow-listed columns only -- see
     db.search_batches).
  3. Rotation branching is now settings['scheduler']['rotation_next'] =
     "none" | "crop" | "autofill" (one dropdown), replacing the two
     chain_* booleans.
  4. Every finished job is persisted via reports_store.record_job(), and
     /api/reports (+ /api/reports/csv) exposes the combined, restart-proof
     history, filterable by stage.
  5. New endpoints for the prompt-driven Ollama selective rotation
     (ollama_selective_rotate.py): /api/ollama/selective/preview and
     /api/ollama/selective/apply.
"""
import os
import csv
import io
import logging
import threading
import time
import uuid
from flask_login import current_user

from models.models import  db , User
from flask_cors import CORS
from pathlib import Path
from utils.log import _log
from flask_login import LoginManager



from flask import Flask, jsonify, render_template, request, Response ,redirect , abort , url_for , flash
from routes.auth import auth_bp
from routes.report import reports_bp
from routes.restoration import restoration_bp
import config_store
import cropping_core as cc
import orientation_core as oc
import re


import autofill_core as afc
import reports_store
import update_errors as ue
import ollama_selective_rotate as osr
from utils.state import ACTIVE_STAGE_JOB, JOBS, JOBS_LOCK, LAST_DB_CREDS, STAGE_DB_CREDS
from utils.helpers import (
    _scheduler_get_creds, _start_job, scheduler,
    _resolve_model_paths, _new_job,
    _scheduler_stage_busy, _scheduler_start_run,
    _scheduler_restore_creds, _scheduler_set_pwd,
)

logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')
logger = logging.getLogger("qcc_autocrop")

app = Flask(__name__)
CORS(app)
app.secret_key = 'qcc'
app.config['SEND_FILE_MAX_AGE_DEFAULT'] = 0
app.config['TEMPLATES_AUTO_RELOAD'] = True

REPORTS_API_PATTERN = re.compile(r'^/reports(/.*)?/api(/.*)?$')

# 3. Configure Database
app.config['SQLALCHEMY_DATABASE_URI'] = 'sqlite:///qcc_local.db'
app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False
db.init_app(app)

# 4. Configure Login Manager
login_manager = LoginManager()
login_manager.init_app(app)
login_manager.login_view = 'auth.login'

@login_manager.user_loader
def load_user(user_id):
    # Retrieve the user from your database using the user_id string
    # Replace this with your actual database query (e.g., SQLAlchemy, MongoDB, etc.)
    return User.query.get(int(user_id)) 

app.register_blueprint(auth_bp , url_prefix='/auth')
app.register_blueprint(reports_bp , url_prefix='/reports')
app.register_blueprint(restoration_bp , url_prefix='/restoration')


from flask import request, abort, redirect, url_for, flash
from flask_login import current_user
@app.before_request
def enforce_role_authorization():
    # 1. Clean the incoming path completely (removes trailing slashes)
    path = request.path.rstrip('/')

    # 2. ABSOLUTE SYSTEM EXEMPTIONS:
    # Directly match strings to ensure the login page is 100% immune to intercept crashes
    if (request.endpoint == 'static' or
        request.blueprint == 'auth' or
        path == '/auth/login' or
        path.startswith('/api') or
        REPORTS_API_PATTERN.match(path)):
        return None  # Let asset loads and authentication pass instantly

    # 3. MANDATORY LOGIN CHECK: Protect all non-exempt pages
    if not current_user.is_authenticated:
        flash('You must log in to access this page.')
        return redirect(url_for('auth.login'))

    # 4. ADMIN REDIRECT LOGIC
    if current_user.role == 'admin':
        if path == '' or path == '/':
            return None
        return redirect('/')

    # 5. STANDARD USER BOUNDARIES
    if current_user.role == 'user':
        if path.startswith('/reports'):
            return None
        if path.startswith('/restoration'):
                    return None

        if path == '' or path == '/dashboard':
            return redirect('/reports/dashboard/')

        abort(403)




# ---------------------------------------------------------------------------
# Start the background scheduler as soon as the Flask app object is created.
# Doing it here (rather than only inside `if __name__ == '__main__'`) means
# the auto-trigger thread runs regardless of how the app is launched --
# direct `python app.py`, gunicorn, or any other WSGI host.
# The thread is daemon=True so it never blocks a clean shutdown.
# ---------------------------------------------------------------------------
scheduler.start()
_scheduler_restore_creds()   # pre-populate non-password fields from saved db_connections

# scheduler, _start_job, _run_job, _default_pipeline_for, _scheduler_get_creds,
# _scheduler_stage_busy, _scheduler_start_run are all imported from utils.helpers.


# ---------------------------------------------------------------------------
# Pages
# ---------------------------------------------------------------------------

@app.route('/')
def index():
    return render_template('index.html')


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------

@app.route('/api/settings', methods=['GET'])
def api_settings_get():
    return jsonify({'ok': True, 'settings': config_store.load()})

@app.route('/api/settings', methods=['POST'])
def api_settings_patch():
    patch = request.get_json(force=True) or {}
    merged = config_store.update(patch)
    return jsonify({'ok': True, 'settings': merged})

# Theme toggle
@app.route('/api/theme', methods=['POST'])
def api_theme():
    data = request.get_json(force=True) or {}
    theme = data.get('theme', 'dark')
    if theme not in ('dark', 'light'):
        return jsonify({'ok': False, 'error': 'Invalid theme'}), 400
    config_store.update({'theme': theme})
    return jsonify({'ok': True, 'theme': theme})


# ---------------------------------------------------------------------------
# Model discovery (scans Model/ folder for .pth / .pt files)
# ---------------------------------------------------------------------------

@app.route('/api/models/discover', methods=['GET', 'POST'])
def api_models_discover():
    """Scan Model directory (or requested directory) for .pth / .pt model checkpoint files."""
    data = request.get_json(silent=True) or {}
    custom_dir = (data.get('directory') or '').strip()
    if custom_dir:
        model_dir = Path(custom_dir)
    else:
        model_dir = Path(__file__).parent / "Model"
    
    files = []
    if model_dir.exists() and model_dir.is_dir():
        for p in sorted(model_dir.iterdir()):
            if p.is_file() and p.suffix.lower() in ('.pth', '.pt', '.onnx', '.ckpt'):
                files.append({
                    'filename': p.name,
                    'path': str(p.resolve()),
                    'size_mb': round(p.stat().st_size / (1024 * 1024), 2)
                })
    return jsonify({
        'ok': True,
        'directory': str(model_dir.resolve() if model_dir.exists() else model_dir),
        'files': files
    })


# ---------------------------------------------------------------------------
# Scheduler Password Management
# ---------------------------------------------------------------------------

@app.route('/api/scheduler/pwd', methods=['POST'])
def api_scheduler_pwd():
    """Store scheduler password for a stage in memory so the scheduler thread can poll."""
    data = request.get_json(force=True) or {}
    kind = data.get('kind')
    pwd = data.get('pwd', '')
    if kind not in ('rotation', 'crop', 'autofill'):
        return jsonify({'ok': False, 'error': "kind must be 'rotation', 'crop', or 'autofill'"}), 400
    _scheduler_set_pwd(kind, pwd)
    logger.info(f"Scheduler password set for {kind} stage.")
    return jsonify({'ok': True, 'kind': kind, 'has_pwd': bool(pwd)})


# ---------------------------------------------------------------------------
# Ollama test (per-page orientation fallback, pre-existing)
# ---------------------------------------------------------------------------

@app.route('/api/ollama/test', methods=['POST'])
def api_ollama_test():
    import requests
    data = request.get_json(force=True) or {}
    base_url = (data.get('base_url') or 'http://localhost:11434').rstrip('/')
    model = data.get('model') or 'llava'
    try:
        resp = requests.get(f"{base_url}/api/tags", timeout=6)
        resp.raise_for_status()
        names = [m.get('name', '') for m in resp.json().get('models', [])]
        has_model = any(model in n for n in names)
        return jsonify({'ok': True, 'reachable': True, 'has_model': has_model, 'models': names})
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500


# ---------------------------------------------------------------------------
# Ollama selective rotation (new -- prompt-driven, per-batch, optional step)
# ---------------------------------------------------------------------------

@app.route('/api/ollama/selective/preview', methods=['POST'])
def api_ollama_selective_preview():
    """Read-only. Runs the batch against a free-text prompt and returns
    which pages matched + suggested rotation. Nothing is written to disk."""
    data = request.get_json(force=True) or {}
    batch_dir = data.get('batch_directory')
    prompt = (data.get('prompt') or '').strip()
    if not batch_dir or not Path(batch_dir).exists():
        return jsonify({'ok': False, 'error': 'batch_directory is required and must exist'}), 400
    if not prompt:
        return jsonify({'ok': False, 'error': 'prompt is required, e.g. "identify all pages with a table"'}), 400

    settings = config_store.load()
    ollama_cfg = settings.get('ollama', {})
    base_url = data.get('base_url') or ollama_cfg.get('base_url', 'http://localhost:11434')
    model = data.get('model') or ollama_cfg.get('selective_model', 'qwen2.5vl')
    sample_size = data.get('sample_size')  # None = whole batch

    try:
        result = osr.select_batch(batch_dir, prompt, base_url, model, sample_size=sample_size)
        return jsonify({'ok': True, **result})
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500


@app.route('/api/ollama/selective/apply', methods=['POST'])
def api_ollama_selective_apply():
    """Rotates only the pages the caller confirms (normally: the 'matched'
    list echoed back from /preview, after the user has reviewed it)."""
    data = request.get_json(force=True) or {}
    batch_dir = data.get('batch_directory')
    matched = data.get('matched') or []
    if not batch_dir or not Path(batch_dir).exists():
        return jsonify({'ok': False, 'error': 'batch_directory is required and must exist'}), 400
    if not matched:
        return jsonify({'ok': False, 'error': 'matched is required -- pass the list from /preview'}), 400

    try:
        stats = osr.apply_selection(batch_dir, matched)
        return jsonify({'ok': True, **stats})
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500


# ---------------------------------------------------------------------------
# Database source -- per-stage connections, multiple servers per stage
# ---------------------------------------------------------------------------

def _parse_servers(server_str):
    """Split comma-separated server list, strip whitespace."""
    return [s.strip() for s in server_str.split(',') if s.strip()]

@app.route('/api/db/test', methods=['POST'])
def api_db_test():
    data = request.get_json(force=True) or {}
    server_str = data.get('server', '').strip()
    driver = data.get('driver', '').strip()
    uid = data.get('uid', '').strip()
    pwd = data.get('pwd', '')
    stage = data.get('stage')
    if not server_str or not driver or not uid:
        return jsonify({'ok': False, 'error': "Server, driver and username are required."}), 400

    servers = _parse_servers(server_str)
    if not servers:
        return jsonify({'ok': False, 'error': "No valid server names."}), 400

    try:
        dbs = cc.list_server_databases(servers[0], driver, uid, pwd)
    except Exception as e:
        return jsonify({'ok': False, 'error': f"Connection to {servers[0]} failed: {e}"}), 500

    if stage in ('rotation', 'crop', 'autofill'):
        creds = {'server': server_str, 'driver': driver, 'database': dbs[0] if dbs else 'master', 'uid': uid, 'pwd': pwd}
        STAGE_DB_CREDS[stage] = creds
        _scheduler_set_pwd(stage, pwd)

    return jsonify({'ok': True, 'databases': dbs})


@app.route('/api/db/distinct', methods=['POST'])
def api_db_distinct():
    data = request.get_json(force=True) or {}
    required = ['server', 'driver', 'database', 'uid', 'pwd']
    missing = [f for f in required if not data.get(f)]
    if missing:
        return jsonify({'ok': False, 'error': f"Missing: {', '.join(missing)}"}), 400
    status_column = data.get('status_column', 'StatusText')
    try:
        values = cc.distinct_statuses(
            data['server'], data['driver'], data['database'],
            data['uid'], data['pwd'], status_column=status_column
        )
        return jsonify({'ok': True, 'values': values})
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)})


@app.route('/api/db/batches', methods=['POST'])
def api_db_batches():
    """
    Fetch batches for a stage. `stage` (rotation/crop/autofill) tells the
    backend which STAGE_DB_CREDS slot to remember this connection in, so
    the scheduler can later poll each stage independently.

    Optional `batch_id` / `batch_name` add extra allow-listed filters on
    top of status -- all combine with AND.
    """
    data = request.get_json(force=True) or {}
    required = ['server', 'driver', 'database', 'uid', 'pwd']
    missing = [f for f in required if not data.get(f)]
    if missing:
        return jsonify({'ok': False, 'error': f"Missing: {', '.join(missing)}"}), 400

    stage = data.get('stage')
    if stage not in (None, 'rotation', 'crop', 'autofill'):
        return jsonify({'ok': False, 'error': "stage must be 'rotation', 'crop', or 'autofill'"}), 400

    server_str = data['server']
    servers = _parse_servers(server_str)
    status_filter = data.get('status_filter') or None
    status_column = data.get('status_column', 'StatusText')
    batch_id = (data.get('batch_id') or '').strip() or None
    batch_name = (data.get('batch_name') or '').strip() or None
    batch_id_min = (data.get('batch_id_min') or '').strip() or None
    batch_id_max = (data.get('batch_id_max') or '').strip() or None

    all_batches = []
    errors = []
    for server in servers:
        try:
            if batch_id or batch_name or batch_id_min or batch_id_max:
                batches = cc.search_batches(
                    server, data['driver'], data['database'],
                    data['uid'], data['pwd'],
                    status_filter=status_filter, status_column=status_column,
                    batch_id=batch_id, batch_name=batch_name,
                    batch_id_min=batch_id_min, batch_id_max=batch_id_max,
                )
            else:
                batches = cc.get_batches_from_db(
                    server, data['driver'], data['database'],
                    data['uid'], data['pwd'],
                    status_filter=status_filter,
                    status_column=status_column,
                )
            for b in batches:
                b['_server_creds'] = {
                    'server': server,
                    'driver': data['driver'],
                    'database': data['database'],
                    'uid': data['uid'],
                    'pwd': data['pwd'],
                }
            all_batches.extend(batches)
        except Exception as e:
            logger.warning(f"Failed to fetch from server {server}: {e}")
            errors.append(f"Server {server}: {e}")

    if not all_batches and errors:
        return jsonify({'ok': False, 'error': '; '.join(errors)})

    if servers:
        creds = {'server': server_str, 'driver': data['driver'],
                'database': data['database'], 'uid': data['uid'], 'pwd': data['pwd']}
        if stage:
            STAGE_DB_CREDS[stage] = creds
            config_store.set_stage_connection(stage, server_str, data['driver'], data['uid'], data['database'])
    return jsonify({'ok': True, 'batches': all_batches})


# ---------------------------------------------------------------------------
# Folder source (unchanged)
# ---------------------------------------------------------------------------

@app.route('/api/folder/discover', methods=['POST'])
def api_folder_discover():
    data = request.get_json(force=True) or {}
    parent_folder = (data.get('parent_folder') or '').strip()
    if not parent_folder:
        return jsonify({'ok': False, 'error': 'parent_folder is required'}), 400
    try:
        batches = cc.discover_batches_from_folder(parent_folder)
        return jsonify({'ok': True, 'batches': batches})
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500

@app.route('/api/folder/prepare', methods=['POST'])
def api_folder_prepare():
    data = request.get_json(force=True) or {}
    batches = data.get('batches') or []
    if not batches:
        return jsonify({'ok': False, 'error': 'No batches supplied'}), 400
    results = cc.prepare_backup_folders(batches)
    return jsonify({'ok': True, 'results': results})


# ---------------------------------------------------------------------------
# Preview (supports rotation with deskew, crop, autofill)
# ---------------------------------------------------------------------------

@app.route('/api/preview', methods=['POST'])
def api_preview():
    data = request.get_json(force=True) or {}
    kind = data.get('kind', 'crop')
    batch_dir = data.get('batch_directory')
    sample_size = int(data.get('sample_size', 6))
    if not batch_dir:
        return jsonify({'ok': False, 'error': 'batch_directory is required'}), 400
    if not Path(batch_dir).exists():
        return jsonify({'ok': False, 'error': f'Directory does not exist: {batch_dir}'}), 400
    try:
        if kind == 'crop':
            threshold = int(data.get('threshold', 100))
            result = cc.generate_preview(batch_dir, threshold=threshold, sample_size=sample_size)
        elif kind == 'rotation':
            settings = config_store.load()
            model_paths, profile_name = _resolve_model_paths(settings, data.get('document_type'))
            if not model_paths:
                return jsonify({'ok': False, 'error': 'No orientation model configured for this document type.'}), 400
            deskew = data.get('deskew', False)
            result = oc.generate_preview(batch_dir, model_paths=model_paths, sample_size=sample_size,
                                         ollama_cfg=settings.get('ollama'), deskew=deskew)
            result['model_profile'] = profile_name
        elif kind == 'autofill':
            threshold = int(data.get('threshold', 60))
            result = afc.generate_preview(batch_dir, threshold=threshold, sample_size=sample_size)
        else:
            return jsonify({'ok': False, 'error': f'Unknown kind: {kind}'}), 400
        return jsonify({'ok': True, **result})
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500


# ---------------------------------------------------------------------------
# Live run (start)
# ---------------------------------------------------------------------------

@app.route('/api/run/start', methods=['POST'])
def api_run_start():
    data = request.get_json(force=True) or {}
    kind = data.get('kind')
    if kind not in ('rotation', 'crop', 'autofill'):
        return jsonify({'ok': False, 'error': "kind must be 'rotation', 'crop', or 'autofill'"}), 400
    batches = data.get('batches') or []
    threshold = int(data.get('threshold', 100))
    update_status = bool(data.get('update_status', False))
    db_creds = data.get('db_creds')
    extra_params = {}
    if kind == 'rotation':
        extra_params['deskew'] = data.get('deskew', False)

    # Optional multi-stage pipeline, e.g. ["rotation", "crop", "autofill"] or
    # ["crop", "rotation"]. Each stage runs to completion, backs up + writes
    # in place as normal, then automatically hands its completed batches to
    # the next stage in the list -- no manual re-click required.
    pipeline = data.get('pipeline')
    if pipeline is not None:
        valid_stages = ('rotation', 'crop', 'autofill')
        if (not isinstance(pipeline, list) or not pipeline
                or any(p not in valid_stages for p in pipeline)
                or len(set(pipeline)) != len(pipeline)):
            return jsonify({'ok': False, 'error':
                            "pipeline must be a list of unique stages from "
                            "'rotation', 'crop', 'autofill'"}), 400
        if pipeline[0] != kind:
            return jsonify({'ok': False, 'error': "pipeline[0] must match kind"}), 400
        extra_params['pipeline'] = pipeline

    if not batches:
        return jsonify({'ok': False, 'error': 'No batches supplied'}), 400
    if ACTIVE_STAGE_JOB.get(kind):
        return jsonify({'ok': False, 'error': f'A {kind} job is already running.'}), 409

    settings = config_store.load()
    if kind == 'crop':
        settings['_chain_crop_threshold'] = threshold
    elif kind == 'autofill':
        settings['_chain_fill_threshold'] = threshold
    job_id = _start_job(kind, batches, threshold, update_status, db_creds, settings, extra_params=extra_params)
    return jsonify({'ok': True, 'job_id': job_id})


@app.route('/api/run/status/<job_id>')
def api_run_status(job_id):
    with JOBS_LOCK:
        job = JOBS.get(job_id)
    if not job:
        return jsonify({'ok': False, 'error': 'Unknown job id'}), 404
    return jsonify({'ok': True, **job})

@app.route('/api/run/cancel/<job_id>', methods=['POST'])
def api_run_cancel(job_id):
    with JOBS_LOCK:
        job = JOBS.get(job_id)
    if not job:
        return jsonify({'ok': False, 'error': 'Unknown job id'}), 404
    job['cancel_requested'] = True
    return jsonify({'ok': True})


@app.route('/api/run/pause/<job_id>', methods=['POST'])
def api_run_pause(job_id):
    with JOBS_LOCK:
        job = JOBS.get(job_id)
    if not job:
        return jsonify({'ok': False, 'error': 'Unknown job id'}), 404
    job['pause_requested'] = True
    return jsonify({'ok': True})


@app.route('/api/run/resume/<job_id>', methods=['POST'])
def api_run_resume(job_id):
    with JOBS_LOCK:
        job = JOBS.get(job_id)
    if not job:
        return jsonify({'ok': False, 'error': 'Unknown job id'}), 404
    job['pause_requested'] = False
    return jsonify({'ok': True})


@app.route('/api/run/active')
def api_run_active():
    return jsonify({'ok': True, 'active': dict(ACTIVE_STAGE_JOB)})


# ---------------------------------------------------------------------------
# CSV report download (single job -- unchanged)
# ---------------------------------------------------------------------------

@app.route('/api/run/csv/<job_id>')
def api_run_csv(job_id):
    with JOBS_LOCK:
        job = JOBS.get(job_id)
    if not job:
        return jsonify({'ok': False, 'error': 'Unknown job'}), 404
    if job['status'] not in ('done', 'cancelled'):
        return jsonify({'ok': False, 'error': 'Job not finished yet'}), 400

    results = job.get('results', [])
    if not results:
        return Response("No results", mimetype='text/csv')

    kind = job['kind']
    if kind == 'rotation':
        headers = ['batch_name', 'total_images', 'rotated_success', 'rotated_unchanged',
                   'rotated_failed', 'ollama_assisted', 'moved_to_backup',
                   'already_backed_up', 'elapsed_seconds', 'status']
    elif kind == 'crop':
        headers = ['batch_name', 'total_images', 'cropped_success', 'cropped_unchanged',
                   'cropped_failed', 'moved_to_backup', 'already_backed_up',
                   'elapsed_seconds', 'status']
    elif kind == 'autofill':
        headers = ['batch_name', 'total_images', 'filled_success', 'filled_unchanged',
                   'filled_failed', 'moved_to_backup', 'already_backed_up',
                   'elapsed_seconds', 'status']
    else:
        headers = ['batch_name', 'total_images', 'status']

    output = io.StringIO()
    writer = csv.DictWriter(output, fieldnames=headers, extrasaction='ignore')
    writer.writeheader()
    for r in results:
        writer.writerow(r)
    csv_data = output.getvalue()
    return Response(csv_data, mimetype='text/csv',
                    headers={'Content-Disposition': f'attachment; filename=report_{job_id}.csv'})


# ---------------------------------------------------------------------------
# Reports tab -- persisted, cross-restart, filterable by stage (new)
# ---------------------------------------------------------------------------

@app.route('/api/reports')
def api_reports():
    stage = request.args.get('stage') or None
    if stage not in (None, 'rotation', 'crop', 'autofill'):
        return jsonify({'ok': False, 'error': "stage must be 'rotation', 'crop', or 'autofill'"}), 400
    limit = int(request.args.get('limit', 1000))
    rows = reports_store.list_reports(stage=stage, limit=limit)
    return jsonify({'ok': True, 'rows': rows})


@app.route('/api/reports/csv')
def api_reports_csv():
    stage = request.args.get('stage') or None
    rows = reports_store.list_reports(stage=stage, limit=int(request.args.get('limit', 20000)))
    csv_data = reports_store.to_csv(rows)
    fname = f"reports_{stage or 'all'}.csv"
    return Response(csv_data, mimetype='text/csv',
                    headers={'Content-Disposition': f'attachment; filename={fname}'})


# ---------------------------------------------------------------------------
# Error Recovery & System Error Analytics Endpoints
# ---------------------------------------------------------------------------

@app.route('/api/errors/list', methods=['POST'])
def api_errors_list():
    """Fetch error batches from DB in real time."""
    data = request.get_json(force=True) or {}
    server = (data.get('server') or '').strip()
    driver = (data.get('driver') or '').strip()
    database = (data.get('database') or '').strip()
    uid = (data.get('uid') or '').strip()
    pwd = data.get('pwd', '')
    status_filter = (data.get('status_filter') or '').strip() or None

    if not server or not driver or not database or not uid:
        # Fallback to any saved STAGE_DB_CREDS if available
        creds = STAGE_DB_CREDS.get('crop') or STAGE_DB_CREDS.get('autofill') or STAGE_DB_CREDS.get('rotation')
        if creds:
            server = creds.get('server')
            driver = creds.get('driver')
            database = creds.get('database')
            uid = creds.get('uid')
            pwd = creds.get('pwd', '')

    if not server or not driver or not database or not uid:
        return jsonify({'ok': False, 'error': 'Database credentials (server, driver, database, username) are required.'}), 400

    try:
        batches = ue.fetch_db_error_batches(server, driver, database, uid, pwd, status_filter=status_filter)
        return jsonify({'ok': True, 'batches': batches, 'count': len(batches)})
    except Exception as e:
        logger.error(f"Error fetching error batches: {e}")
        return jsonify({'ok': False, 'error': str(e)}), 500


@app.route('/api/errors/recover', methods=['POST'])
def api_errors_recover():
    """Execute Error Recovery (file restore from QCCBackups & status reset) upon user approval."""
    data = request.get_json(force=True) or {}
    server = (data.get('server') or '').strip()
    driver = (data.get('driver') or '').strip()
    database = (data.get('database') or '').strip()
    uid = (data.get('uid') or '').strip()
    pwd = data.get('pwd', '')
    batches = data.get('batches') or []
    target_status_code = data.get('target_status_code')
    target_status_text = (data.get('target_status_text') or '').strip()
    dry_run = bool(data.get('dry_run', False))

    if not batches:
        return jsonify({'ok': False, 'error': 'No batches selected for error recovery.'}), 400
    if not target_status_text:
        return jsonify({'ok': False, 'error': 'Target status text is required.'}), 400

    if target_status_code is None:
        target_status_code = db.STATUS_MAP.get(target_status_text, 1000)

    try:
        target_status_code = int(target_status_code)
    except (ValueError, TypeError):
        target_status_code = 1000

    if not server or not driver or not database or not uid:
        creds = STAGE_DB_CREDS.get('crop') or STAGE_DB_CREDS.get('autofill') or STAGE_DB_CREDS.get('rotation')
        if creds:
            server = creds.get('server')
            driver = creds.get('driver')
            database = creds.get('database')
            uid = creds.get('uid')
            pwd = creds.get('pwd', '')

    if not server or not driver or not database or not uid:
        return jsonify({'ok': False, 'error': 'Database credentials are required to execute recovery.'}), 400

    try:
        res = ue.run_error_recovery(
            server, driver, database, uid, pwd,
            batches, target_status_code=target_status_code, target_status_text=target_status_text,
            dry_run=dry_run
        )
        return jsonify(res)
    except Exception as e:
        logger.error(f"Error executing recovery: {e}")
        return jsonify({'ok': False, 'error': str(e)}), 500


@app.route('/api/analytics/errors')
def api_analytics_errors():
    """
    Analytics & Error Percentage route:
    Computes error percentages for Crop & Autofill, overall system error rate,
    and system health working predictor.
    """
    try:
        reports = reports_store.list_reports()
        
        totals = {
            'crop': {'images': 0, 'success': 0, 'failed': 0, 'batches': 0, 'error_batches': 0},
            'autofill': {'images': 0, 'success': 0, 'failed': 0, 'batches': 0, 'error_batches': 0},
            'rotation': {'images': 0, 'success': 0, 'failed': 0, 'batches': 0, 'error_batches': 0},
        }

        for r in reports:
            kind = r.get('kind') or r.get('stage')
            if kind in totals:
                tot = totals[kind]
                tot['batches'] += 1
                imgs = r.get('total_images') or 0
                tot['images'] += imgs

                if kind == 'crop':
                    succ = r.get('cropped_success') or 0
                    fail = r.get('cropped_failed') or 0
                elif kind == 'autofill':
                    succ = r.get('filled_success') or 0
                    fail = r.get('filled_failed') or 0
                else:
                    succ = r.get('rotated_success') or 0
                    fail = r.get('rotated_failed') or 0

                tot['success'] += succ
                tot['failed'] += fail
                if fail > 0 or r.get('status') == 'error':
                    tot['error_batches'] += 1

        def _calc_pct(num, den):
            return round((num / den * 100), 2) if den > 0 else 0.0

        crop_img_error_pct = _calc_pct(totals['crop']['failed'], totals['crop']['images'])
        crop_batch_error_pct = _calc_pct(totals['crop']['error_batches'], totals['crop']['batches'])

        fill_img_error_pct = _calc_pct(totals['autofill']['failed'], totals['autofill']['images'])
        fill_batch_error_pct = _calc_pct(totals['autofill']['error_batches'], totals['autofill']['batches'])

        rot_img_error_pct = _calc_pct(totals['rotation']['failed'], totals['rotation']['images'])
        rot_batch_error_pct = _calc_pct(totals['rotation']['error_batches'], totals['rotation']['batches'])

        all_images = totals['crop']['images'] + totals['autofill']['images'] + totals['rotation']['images']
        all_failed = totals['crop']['failed'] + totals['autofill']['failed'] + totals['rotation']['failed']
        overall_error_pct = _calc_pct(all_failed, all_images)

        all_batches = totals['crop']['batches'] + totals['autofill']['batches'] + totals['rotation']['batches']
        all_err_batches = totals['crop']['error_batches'] + totals['autofill']['error_batches'] + totals['rotation']['error_batches']
        overall_batch_error_pct = _calc_pct(all_err_batches, all_batches)

        # Health predictor calculation
        health_score = max(0.0, round(100.0 - overall_error_pct, 1)) if all_images > 0 else 100.0
        if health_score >= 98.0:
            health_label = "Working Perfectly"
            health_status = "excellent"
        elif health_score >= 95.0:
            health_label = "Good"
            health_status = "good"
        elif health_score >= 85.0:
            health_label = "Warning - Moderate Errors"
            health_status = "warning"
        else:
            health_label = "Critical - High Error Rate"
            health_status = "critical"

        # Try to pull live DB error count if DB creds available
        db_error_count = 0
        creds = STAGE_DB_CREDS.get('crop') or STAGE_DB_CREDS.get('autofill') or STAGE_DB_CREDS.get('rotation')
        if creds and creds.get('server'):
            try:
                db_batches = ue.fetch_db_error_batches(
                    creds['server'], creds['driver'], creds['database'], creds['uid'], creds.get('pwd', '')
                )
                db_error_count = len(db_batches)
            except Exception:
                pass

        return jsonify({
            'ok': True,
            'analytics': {
                'cropping': {
                    'image_error_percentage': crop_img_error_pct,
                    'batch_error_percentage': crop_batch_error_pct,
                    'total_images': totals['crop']['images'],
                    'failed_images': totals['crop']['failed'],
                    'total_batches': totals['crop']['batches'],
                    'error_batches': totals['crop']['error_batches'],
                },
                'autofill': {
                    'image_error_percentage': fill_img_error_pct,
                    'batch_error_percentage': fill_batch_error_pct,
                    'total_images': totals['autofill']['images'],
                    'failed_images': totals['autofill']['failed'],
                    'total_batches': totals['autofill']['batches'],
                    'error_batches': totals['autofill']['error_batches'],
                },
                'rotation': {
                    'image_error_percentage': rot_img_error_pct,
                    'batch_error_percentage': rot_batch_error_pct,
                    'total_images': totals['rotation']['images'],
                    'failed_images': totals['rotation']['failed'],
                    'total_batches': totals['rotation']['batches'],
                    'error_batches': totals['rotation']['error_batches'],
                },
                'overall': {
                    'error_percentage': overall_error_pct,
                    'batch_error_percentage': overall_batch_error_pct,
                    'health_score': health_score,
                    'health_label': health_label,
                    'health_status': health_status,
                    'live_db_error_batches': db_error_count,
                }
            }
        })
    except Exception as e:
        logger.error(f"Error computing analytics: {e}")
        return jsonify({'ok': False, 'error': str(e)}), 500


# ---------------------------------------------------------------------------
# Scheduler check endpoint (for manual "check now" trigger)
# ---------------------------------------------------------------------------

@app.route('/api/scheduler/check/<kind>', methods=['POST'])
def api_scheduler_check(kind):
    if kind not in ('rotation', 'crop', 'autofill'):
        return jsonify({'ok': False, 'error': "kind must be 'rotation', 'crop', or 'autofill'"})
    creds = _scheduler_get_creds(kind)
    if not creds:
        return jsonify({'ok': False, 'error': f'Connect a database for the {kind} stage first.'})
    if ACTIVE_STAGE_JOB.get(kind):
        return jsonify({'ok': False, 'error': f'A {kind} job is already running.'})

    settings = config_store.load()
    pipeline = settings['pipeline'][kind]
    in_status = pipeline['in_status']
    status_column = pipeline.get('status_column', 'StatusText')

    server_str = creds['server']
    servers = _parse_servers(server_str)
    all_batches = []
    errors = []
    for server in servers:
        try:
            batches = cc.get_batches_from_db(
                server, creds['driver'], creds['database'],
                creds['uid'], creds['pwd'],
                status_filter=in_status,
                status_column=status_column,
            )
            for b in batches:
                b['_server_creds'] = {
                    'server': server,
                    'driver': creds['driver'],
                    'database': creds['database'],
                    'uid': creds['uid'],
                    'pwd': creds['pwd'],
                }
            all_batches.extend(batches)
        except Exception as e:
            logger.warning(f"Scheduler check failed for server {server}: {e}")
            errors.append(f"Server {server}: {e}")

    if not all_batches:
        err_msg = ('; '.join(errors)) if errors else f"No batches with status '{in_status}'."
        return jsonify({'ok': True, 'found': 0, 'message': err_msg})

    crop_thresh = settings.get('scheduler', {}).get('crop', {}).get('threshold', 150)
    fill_thresh = settings.get('scheduler', {}).get('autofill', {}).get('threshold', 60)
    threshold = crop_thresh if kind == 'crop' else (fill_thresh if kind == 'autofill' else 100)

    extra_params = {'deskew': False} if kind == 'rotation' else {}
    job_id = _start_job(kind, all_batches, threshold, update_status=True,
                        db_creds=creds, settings=settings,
                        trigger_label='manual check-now', extra_params=extra_params)
    return jsonify({'ok': True, 'found': len(all_batches), 'job_id': job_id})


@app.route('/api/scheduler/status')
def api_scheduler_status():
    settings = config_store.load()
    sched_cfg = settings.get('scheduler', {})
    return jsonify({
        'ok': True,
        **scheduler.status(),
        'active_jobs': dict(ACTIVE_STAGE_JOB),
        # Per-stage now, instead of a single has_db_creds boolean, so the UI
        # can show exactly which stage(s) still need a connection.
        # _scheduler_get_creds() always returns a list (possibly empty), never
        # None -- `is not None` was always truthy. Use bool() so a stage with
        # zero saved/live connections correctly reports "not connected".
        'has_db_creds': {k: bool(_scheduler_get_creds(k)) for k in ('rotation', 'crop', 'autofill')},
        # Current enabled/disabled flag per stage, so the frontend's poll loop
        # can keep the toggle switches in sync with what's actually saved
        # (previously missing entirely -- the UI only updated toggles from
        # its own click handlers, never from a background poll).
        'enabled': {k: bool(sched_cfg.get(k, {}).get('enabled', False)) for k in ('rotation', 'crop', 'autofill')},
    })


# ---------------------------------------------------------------------------
# Scheduler toggle -- instant enable/disable a single stage without saving
# the entire scheduler form. Called by the toggle switch in the UI.
# ---------------------------------------------------------------------------

@app.route('/api/scheduler/toggle/<kind>', methods=['POST'])
def api_scheduler_toggle(kind):
    if kind not in ('rotation', 'crop', 'autofill'):
        return jsonify({'ok': False, 'error': "kind must be 'rotation', 'crop', or 'autofill'"}), 400
    data = request.get_json(force=True) or {}
    enabled = bool(data.get('enabled', False))
    config_store.update({'scheduler': {kind: {'enabled': enabled}}})
    logger.info(f"Scheduler {kind} {'enabled' if enabled else 'disabled'} via UI toggle.")
    return jsonify({'ok': True, 'kind': kind, 'enabled': enabled})


@app.route('/api/scheduler/confirm/<kind>', methods=['POST'])
def api_scheduler_confirm(kind):
    if kind not in ('rotation', 'crop', 'autofill'):
        return jsonify({'ok': False, 'error': 'Invalid kind'}), 400
    ok, msg = scheduler.confirm_run(kind)
    return jsonify({'ok': ok, 'message': msg})


@app.route('/api/scheduler/dismiss/<kind>', methods=['POST'])
def api_scheduler_dismiss(kind):
    if kind not in ('rotation', 'crop', 'autofill'):
        return jsonify({'ok': False, 'error': 'Invalid kind'}), 400
    ok, msg = scheduler.dismiss_run(kind)
    return jsonify({'ok': ok, 'message': msg})


@app.route('/api/scheduler/stop_all', methods=['POST'])
def api_scheduler_stop_all():
    config_store.update({
        'scheduler': {
            'rotation': {'enabled': False},
            'crop': {'enabled': False},
            'autofill': {'enabled': False},
        }
    })
    with JOBS_LOCK:
        for job_id, j in list(JOBS.items()):
            j['cancel_requested'] = True
            j['status'] = 'cancelled'
        for k in ACTIVE_STAGE_JOB:
            ACTIVE_STAGE_JOB[k] = None
    logger.info("All background schedulers stopped & disconnected by user.")
    return jsonify({'ok': True, 'message': 'All background schedulers disconnected and stopped.'})


@app.route('/api/scheduler/enable_all', methods=['POST'])
def api_scheduler_enable_all():
    config_store.update({
        'scheduler': {
            'rotation': {'enabled': True},
            'crop': {'enabled': True},
            'autofill': {'enabled': True},
        }
    })
    logger.info("All background schedulers re-connected & enabled by user.")
    return jsonify({'ok': True, 'message': 'All background schedulers re-connected and enabled.'})





if __name__ == '__main__':
    # scheduler.start() is already called at module level above; calling it a
    # second time here is a no-op (the method guards against double-start), but
    # we leave this comment so it's clear why the explicit call was removed.
    with app.app_context():
        db.create_all()
    debug = os.environ.get('QCC_DEBUG', '0') == '1'
    app.run(host='0.0.0.0', port=8000, debug=debug, use_reloader=False)