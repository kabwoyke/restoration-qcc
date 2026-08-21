from pathlib import Path
import time
import config_store
from scheduler import Scheduler
import threading
from utils.log import _log
from utils.models import _resolve_model_paths
import cropping_core as cc
import autofill_core as afc
import orientation_core as oc
import uuid
import logging
from utils.state import JOBS_LOCK, JOBS, ACTIVE_STAGE_JOB, STAGE_DB_CREDS, SCHEDULER_PWDS

logger = logging.getLogger("qcc_autocrop")

# ---------------------------------------------------------------------------
# Job creation
# ---------------------------------------------------------------------------

def _new_job(kind, batches):
    job_id = uuid.uuid4().hex[:12]
    job = {
        'id': job_id,
        'kind': kind,
        'status': 'running',
        'started_at': time.time(),
        'finished_at': None,
        'batches_total': len(batches),
        'batches_done': 0,
        'current_batch': None,
        'current_file': None,
        'files_done_current': 0,
        'files_total_current': 0,
        'log': [],
        'results': [],
        'cancel_requested': False,
        'pause_requested': False,
        'trigger': 'manual',
    }
    with JOBS_LOCK:
        JOBS[job_id] = job
    return job_id


# ---------------------------------------------------------------------------
# Core job runner -- includes pipeline chaining and report persistence
# ---------------------------------------------------------------------------

def _run_job(job_id, kind, batches, threshold, update_status, db_creds, settings, trigger_label, extra_params):
    import reports_store

    with JOBS_LOCK:
        job = JOBS[job_id]
        job['trigger'] = trigger_label
        # Pipeline = ordered list of stages to run in sequence.
        # Passed in explicitly by the UI's per-panel selector; falls back to
        # the legacy single-hop rotation_next setting when absent.
        job['pipeline'] = extra_params.get('pipeline') or _default_pipeline_for(kind, settings)

    ACTIVE_STAGE_JOB[kind] = job_id
    pipeline_cfg = settings['pipeline'][kind]
    ollama_cfg = settings.get('ollama')
    status_column = pipeline_cfg.get('status_column', 'StatusText')

    # When this stage is not the first step in an explicit pipeline chain, a
    # prior stage has already moved originals into QCCBackups.  Passing
    # skip_backup=True tells process_batch_with_backup to read directly from
    # the current img_path and write in place, skipping the move/check loop
    # entirely so the backup appears exactly once per stage (manual run) and
    # exactly once total (chained run), matching the user-visible behaviour.
    pipeline_list = extra_params.get('pipeline') or [kind]
    try:
        _chain_step_idx = pipeline_list.index(kind)
    except ValueError:
        _chain_step_idx = 0
    _is_chained_step = _chain_step_idx > 0  # True for crop/autofill when rotation went first

    completed_batches = []

    for batch in batches:
        # Handle pause requested
        while job.get('pause_requested') and not job.get('cancel_requested'):
            if job['status'] != 'paused':
                job['status'] = 'paused'
                _log(job, "Job paused by user.")
            time.sleep(0.3)

        if job['status'] == 'paused' and not job.get('pause_requested'):
            job['status'] = 'running'
            _log(job, "Job resumed by user.")

        if job['cancel_requested']:
            _log(job, "Cancelled by user.")
            job['status'] = 'cancelled'
            break

        batch_name = batch.get('BatchName', 'unknown')
        batch_dir = batch.get('BatchDirectory')
        job['current_batch'] = batch_name
        job['files_done_current'] = 0
        job['files_total_current'] = 0

        batch_db_creds = batch.get('_server_creds', db_creds)

        if not batch_dir or not Path(batch_dir).exists():
            _log(job, f"[{batch_name}] SKIPPED -- directory missing: {batch_dir}")
            job['results'].append({'batch_name': batch_name, 'batch_directory': batch_dir,
                                   'status': 'error', 'error': 'directory missing'})
            job['batches_done'] += 1
            continue

        def progress_cb(done, total, filename):
            job['files_done_current'] = done
            job['files_total_current'] = total
            job['current_file'] = filename

        def cancel_check():
            while job.get('pause_requested') and not job.get('cancel_requested'):
                if job['status'] != 'paused':
                    job['status'] = 'paused'
                    _log(job, "Job paused by user.")
                time.sleep(0.3)
            if job['status'] == 'paused' and not job.get('pause_requested'):
                job['status'] = 'running'
                _log(job, "Job resumed by user.")
            return job['cancel_requested']

        start = time.time()
        # Mark In-Progress status in SQL Server
        if update_status and batch.get('BatchID') is not None and batch_db_creds:
            in_prog_status = "Auto Rotation In Progress" if kind == 'rotation' else \
                             "Auto Cropping In Progress" if kind == 'crop' else "Autofill inprogress"
            in_prog_code = 15 if kind == 'rotation' else 19 if kind == 'crop' else 22
            try:
                cc.update_batch_status(
                    server=batch_db_creds['server'],
                    driver=batch_db_creds['driver'],
                    database=batch_db_creds['database'],
                    uid=batch_db_creds['uid'],
                    pwd=batch_db_creds['pwd'],
                    batch_id=batch['BatchID'],
                    status_text=in_prog_status,
                    status_code=in_prog_code,
                    status_column=status_column,
                )
            except Exception as e:
                _log(job, f"[{batch_name}] Notice: Could not set in-progress status: {e}")

        try:
            if kind == 'crop':
                _log(job, f"[{batch_name}] {'Cropping (backup already done by prior stage)' if _is_chained_step else 'Backing up, then cropping'} (threshold={threshold})...")
                stats = cc.process_batch_with_backup(
                    batch_dir, threshold=threshold, progress_cb=progress_cb, cancel_check=cancel_check,
                    skip_backup=_is_chained_step,
                )
                summary = (f"cropped: {stats['cropped_success']}, unchanged: {stats['cropped_unchanged']}, "
                           f"failed: {stats['cropped_failed']}")
            elif kind == 'rotation':
                model_override = extra_params.get('model_override')
                model_paths, profile_name = _resolve_model_paths(settings, batch.get('DocumentType'), model_override=model_override)
                if not model_paths:
                    raise RuntimeError(
                        f"no orientation model checkpoint configured for document type "
                        f"'{batch.get('DocumentType') or '(none)'}' -- add one in Settings"
                    )
                deskew = extra_params.get('deskew', False)
                _log(job, f"[{batch_name}] {'Rotating (backup already done by prior stage)' if _is_chained_step else 'Backing up, then rotating'} (model: {profile_name}, deskew={deskew})...")
                stats = oc.process_batch_with_backup(
                    batch_dir, model_paths=model_paths, ollama_cfg=ollama_cfg,
                    progress_cb=progress_cb, cancel_check=cancel_check, deskew=deskew,
                    skip_backup=_is_chained_step,
                )
                summary = (f"rotated: {stats['rotated_success']}, unchanged: {stats['rotated_unchanged']}, "
                           f"failed: {stats['rotated_failed']}, ollama-assisted: {stats['ollama_assisted']}")
            elif kind == 'autofill':
                _log(job, f"[{batch_name}] {'Auto-filling (backup already done by prior stage)' if _is_chained_step else 'Backing up, then auto-filling'} (threshold={threshold})...")
                stats = afc.process_batch_with_backup(
                    batch_dir, threshold=threshold, progress_cb=progress_cb, cancel_check=cancel_check,
                    skip_backup=_is_chained_step,
                )
                summary = (f"filled: {stats['filled_success']}, unchanged: {stats['filled_unchanged']}, "
                           f"failed: {stats['filled_failed']}")
            else:
                raise ValueError(f"Unknown kind: {kind}")

            elapsed = time.time() - start
            stats['elapsed_seconds'] = round(elapsed, 1)
            stats['batch_name'] = batch_name
            stats['batch_directory'] = batch_dir

            if job['cancel_requested']:
                stats['status'] = 'cancelled'
                job['results'].append(stats)
                _log(job, f"[{batch_name}] Job cancelled by user.")
                job['status'] = 'cancelled'
                break

            stats['status'] = 'done'

            _log(job, f"[{batch_name}] Done in {cc.format_time(elapsed)} -- {summary}, "
                       f"moved to backup: {stats['moved_to_backup']}, already backed up: {stats['already_backed_up']}")
            for err in stats.get('errors', [])[:20]:
                _log(job, f"[{batch_name}]   ERROR: {err}")

            job['results'].append(stats)
            completed_batches.append(batch)

            if update_status and batch.get('BatchID') is not None and batch_db_creds:
                try:
                    cc.update_batch_status(
                        server=batch_db_creds['server'],
                        driver=batch_db_creds['driver'],
                        database=batch_db_creds['database'],
                        uid=batch_db_creds['uid'],
                        pwd=batch_db_creds['pwd'],
                        batch_id=batch['BatchID'],
                        status_text=pipeline_cfg['out_status'],
                        status_code=pipeline_cfg['out_code'],
                        status_column=status_column,
                    )
                    _log(job, f"[{batch_name}] Database status updated to '{pipeline_cfg['out_status']}'.")
                except Exception as e:
                    _log(job, f"[{batch_name}] Failed to update DB status: {e}")

        except Exception as e:
            _log(job, f"[{batch_name}] FAILED: {e}")
            job['results'].append({'batch_name': batch_name, 'batch_directory': batch_dir,
                                   'status': 'error', 'error': str(e)})

        job['batches_done'] += 1

    if job['status'] == 'running':
        job['status'] = 'done'
    job['finished_at'] = time.time()
    job['current_batch'] = None
    _log(job, f"Job finished with status: {job['status']}")
    ACTIVE_STAGE_JOB[kind] = None

    # Persist this run to disk so it survives a restart and shows up in Reports.
    try:
        reports_store.record_job(job)
    except Exception as e:
        logger.warning(f"Failed to persist report for job {job_id}: {e}")

    # -------------------------------------------------------------------------
    # Pipeline chaining -- generic, arbitrary-order, N-step.
    # job['pipeline'] is an ordered list of stages, e.g. ['rotation', 'crop'].
    # If the stage that just finished has a next entry, hand completed batches
    # to it automatically -- same backup-then-write semantics.
    # The chained stage receives skip_backup=True (computed from pipeline
    # position) so its process_batch_with_backup skips the backup move/check
    # entirely -- the first stage in the chain already handled it.
    # -------------------------------------------------------------------------
    pipeline = job.get('pipeline') or [kind]
    try:
        step_idx = pipeline.index(kind)
    except ValueError:
        step_idx = -1

    if job['status'] == 'done' and completed_batches and step_idx != -1 and step_idx + 1 < len(pipeline):
        next_kind = pipeline[step_idx + 1]
        _arrow = ' \u2192 '
        _log(job, f"Chaining {len(completed_batches)} batch(es) into {next_kind} "
                   f"(pipeline: {_arrow.join(pipeline)})...")
        crop_thresh = settings.get('scheduler', {}).get('crop', {}).get('threshold', 150)
        fill_thresh = settings.get('scheduler', {}).get('autofill', {}).get('threshold', 60)
        next_threshold = (crop_thresh if next_kind == 'crop'
                         else fill_thresh if next_kind == 'autofill' else 100)
        next_extra_params = {'pipeline': pipeline}
        if next_kind == 'rotation':
            next_extra_params['deskew'] = extra_params.get('deskew', False)
        _start_job(next_kind, completed_batches, next_threshold, update_status, db_creds,
                   config_store.load(), trigger_label=f"chained from {kind} job {job_id} (pipeline)",
                   extra_params=next_extra_params)


def _default_pipeline_for(kind, settings):
    """Backward-compat default: only 'rotation' auto-chains, via rotation_next setting."""
    if kind == 'rotation':
        rotation_next = settings.get('scheduler', {}).get('rotation_next', 'none')
        if rotation_next in ('crop', 'autofill'):
            return ['rotation', rotation_next]
    return [kind]


# ---------------------------------------------------------------------------
# Job starter
# ---------------------------------------------------------------------------

def _start_job(kind, batches, threshold, update_status, db_creds, settings, trigger_label='manual', extra_params=None):
    job_id = _new_job(kind, batches)
    ACTIVE_STAGE_JOB[kind] = job_id
    with JOBS_LOCK:
        job = JOBS[job_id]
    _log(job, f"Starting {kind} run on {len(batches)} batch(es) ({trigger_label}).")
    thread = threading.Thread(
        target=_run_job,
        args=(job_id, kind, batches, threshold, update_status, db_creds, settings, trigger_label, extra_params or {}),
        daemon=True,
    )
    thread.start()
    return job_id


# ---------------------------------------------------------------------------
# Scheduler wiring -- per-stage creds via STAGE_DB_CREDS
# ---------------------------------------------------------------------------

def _scheduler_get_creds(kind):
    """
    Returns a list of all valid credential dicts for a stage.
    Includes all saved database connections, plus any active UI session credentials.
    """
    valid = []
    saved_list = config_store.get_stage_connections(kind)
    in_mem_pwd = SCHEDULER_PWDS.get(kind)
    for conn in saved_list:
        p = conn.get('pwd') if conn.get('pwd') is not None else (in_mem_pwd if in_mem_pwd is not None else '')
        if conn.get('server') and conn.get('database'):
            valid.append({
                'server': conn['server'],
                'driver': conn.get('driver', 'ODBC Driver 17 for SQL Server'),
                'database': conn['database'],
                'uid': conn.get('uid', ''),
                'pwd': p,
            })
    live = STAGE_DB_CREDS.get(kind)
    if live and live.get('server') and live.get('database'):
        if not any(c['server'] == live['server'] and c['database'] == live['database'] for c in valid):
            valid.append(dict(live))
    return valid


def _scheduler_restore_creds():
    """
    Called once at startup to populate STAGE_DB_CREDS from saved connections.
    """
    try:
        for kind in ('rotation', 'crop', 'autofill'):
            conns = config_store.get_stage_connections(kind)
            if conns:
                first = conns[0]
                STAGE_DB_CREDS[kind] = {
                    'server': first.get('server', ''),
                    'driver': first.get('driver', 'ODBC Driver 17 for SQL Server'),
                    'database': first.get('database', ''),
                    'uid': first.get('uid', ''),
                    'pwd': first.get('pwd', ''),
                }
    except Exception as exc:
        logger.warning(f"Could not restore scheduler DB connections from settings: {exc}")


def _scheduler_stage_busy(kind):
    return ACTIVE_STAGE_JOB.get(kind) is not None


def _scheduler_set_pwd(kind, pwd):
    """Store the scheduler password for one stage in memory and save to connected databases."""
    SCHEDULER_PWDS[kind] = pwd or None
    conns = config_store.get_stage_connections(kind)
    for conn in conns:
        if conn.get('server') and conn.get('database'):
            config_store.set_stage_connection(kind, conn['server'], conn.get('driver', 'ODBC Driver 17 for SQL Server'), conn.get('uid', ''), conn['database'], pwd)
    creds = STAGE_DB_CREDS.get(kind)
    if creds and isinstance(creds, dict):
        STAGE_DB_CREDS[kind] = {**creds, 'pwd': pwd or ''}


def _scheduler_start_run(kind, batches, reason, creds):
    if ACTIVE_STAGE_JOB.get(kind):
        return
    settings = config_store.load()
    crop_thresh = settings.get('scheduler', {}).get('crop', {}).get('threshold', 150)
    fill_thresh = settings.get('scheduler', {}).get('autofill', {}).get('threshold', 60)
    threshold = crop_thresh if kind == 'crop' else (fill_thresh if kind == 'autofill' else 100)
    extra_params = {}
    if kind == 'rotation':
        rotation_next = settings.get('scheduler', {}).get('rotation_next', 'none')
        if rotation_next == 'crop':
            extra_params['pipeline'] = ['rotation', 'crop']
        elif rotation_next == 'autofill':
            extra_params['pipeline'] = ['rotation', 'autofill']

    _start_job(kind, batches, threshold, update_status=True, db_creds=creds,
               settings=settings, trigger_label=f"auto ({reason})", extra_params=extra_params)


scheduler = Scheduler(_scheduler_get_creds, _scheduler_stage_busy, _scheduler_start_run)
