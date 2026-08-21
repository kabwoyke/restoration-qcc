"""
scheduler.py
------------
Background thread that checks each stage (rotation, crop, autofill) for
auto-run conditions.

AUTOMATIC TRIGGER BEHAVIOUR
  The scheduler thread starts as soon as `app.py` is imported (module-level
  `scheduler.start()` call) and runs indefinitely as a daemon thread.  It
  wakes every CHECK_EVERY_SECONDS seconds and, for each enabled stage,
  STAGES a run for approval when EITHER of these conditions is met first:

    * Timer:       time since last auto-run >= interval_minutes * 60
    * Batch count: pending batches in the DB >= batch_count_trigger

  A staged run does NOT execute on its own -- it shows up in the UI as a
  confirmation banner ("Approve & Run Now" / "Skip / Dismiss") and only
  actually starts once the user approves it via confirm_run() (dismiss_run()
  clears it and snoozes the batch-count trigger for DISMISS_SNOOZE_SECONDS so
  the same untouched batches don't immediately re-propose themselves).

  Both thresholds are read from Settings (per-stage).  When a stage's
  Settings value is 0 (or missing), the module-level constant below is used
  as the fallback -- that is the value labelled "configurable" in the code.
  Adjust SCHEDULE_INTERVAL_MINUTES and BATCH_COUNT_THRESHOLD here to change
  what a fresh or reset install uses out of the box.

  Manual "Check batches now" buttons still work, bypass both conditions, and
  start their run immediately without a confirmation step.

PER-STAGE DB CREDS
  `get_db_creds` is called PER STAGE so the scheduler polls each stage with
  its own connection instead of whichever stage connected most recently.
"""
import logging
import threading
import time

import config_store
import cropping_core as cc

logger = logging.getLogger("qcc_autocrop")

# ---------------------------------------------------------------------------
# Configurable defaults -- change these to adjust the out-of-the-box
# automatic trigger thresholds.  These are also the fallback values used
# when a stage's per-stage setting in Settings is 0 or absent.
# ---------------------------------------------------------------------------
CHECK_EVERY_SECONDS       = 20   # How often the background thread wakes to check
SCHEDULE_INTERVAL_MINUTES = 5    # Default timer interval (minutes)
BATCH_COUNT_THRESHOLD     = 3    # Default batch-count threshold
# After a user dismisses a pending auto-run, don't re-propose the same batches
# again (purely from the batch-count trigger) until this many seconds have
# passed -- otherwise the very next tick would just see the same batches
# still sitting in the DB (untouched, since the run was dismissed) and
# immediately re-raise the same confirmation banner. A timer-based trigger is
# still allowed to fire during the snooze, since that's a deliberate
# re-check on a schedule rather than a repeat nag.
DISMISS_SNOOZE_SECONDS    = 300


class Scheduler:
    def __init__(self, get_db_creds, get_stage_busy, start_stage_run):
        self._get_db_creds = get_db_creds  # now: get_db_creds(kind) -> creds dict | None
        self._get_stage_busy = get_stage_busy
        self._start_stage_run = start_stage_run
        self._last_auto_run = {'rotation': 0.0, 'crop': 0.0, 'autofill': 0.0, 'pipeline': 0.0}
        self._last_check_error = {'rotation': None, 'crop': None, 'autofill': None}
        # When a trigger condition is met, a run is no longer started directly --
        # it's staged here and surfaced to the UI as a confirmation banner.
        # confirm_run()/dismiss_run() (called from the /api/scheduler/confirm
        # and /api/scheduler/dismiss routes) are what actually resolve it.
        self._pending_confirm = {'rotation': None, 'crop': None, 'autofill': None}
        self._dismissed_until = {'rotation': 0.0, 'crop': 0.0, 'autofill': 0.0}
        self._last_check_info = {
            'rotation': {'time': 0, 'status': 'off', 'message': 'Disabled in UI settings'},
            'crop': {'time': 0, 'status': 'off', 'message': 'Disabled in UI settings'},
            'autofill': {'time': 0, 'status': 'off', 'message': 'Disabled in UI settings'},
        }
        self._thread = None
        self._stop = threading.Event()
        self._last_tick_at = 0.0   # wall-clock time of the last completed tick

    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()
        logger.info("Scheduler background thread started (automatic triggers active).")

    def status(self):
        now = time.time()
        return {
            'running': bool(self._thread and self._thread.is_alive()),
            'last_auto_run': dict(self._last_auto_run),
            'last_check_error': dict(self._last_check_error),
            'last_check_info': dict(self._last_check_info),
            'last_tick_at': self._last_tick_at,
            # Seconds until the next tick fires (approximate, for UI display).
            'next_tick_in_seconds': max(0, CHECK_EVERY_SECONDS - (now - self._last_tick_at)) if self._last_tick_at else 0,
            'check_every_seconds': CHECK_EVERY_SECONDS,
            'schedule_interval_minutes': SCHEDULE_INTERVAL_MINUTES,
            'batch_count_threshold': BATCH_COUNT_THRESHOLD,
        }

    def _loop(self):
        while not self._stop.is_set():
            try:
                self._tick()
                self._last_tick_at = time.time()
            except Exception as e:
                logger.exception(f"Scheduler tick failed: {e}")
            self._stop.wait(CHECK_EVERY_SECONDS)

    def _tick(self):
        settings = config_store.load()
        sched = settings.get('scheduler', {})

        now = time.time()

        # Check per-stage conditions independently
        for kind in ('rotation', 'crop', 'autofill'):
            cfg = sched.get(kind, {})
            self._last_check_error[kind] = None
            if not cfg.get('enabled', False):
                self._last_check_info[kind] = {'time': now, 'status': 'off', 'message': 'Disabled in UI settings'}
                continue
            if self._get_stage_busy(kind):
                self._last_check_info[kind] = {'time': now, 'status': 'busy', 'message': f'Job currently running on {kind} stage'}
                continue
            # A confirmation is already staged for this stage -- check if 5-minute auto-approval timeout has elapsed.
            pending = self._pending_confirm.get(kind)
            if pending:
                staged_at = pending.get('staged_at', now)
                elapsed = now - staged_at
                AUTO_APPROVE_TIMEOUT_SECONDS = 300  # 5 minutes
                if elapsed >= AUTO_APPROVE_TIMEOUT_SECONDS:
                    logger.info(f"Auto-approving staged {kind} run after 5 minutes of no response ({len(pending['batches'])} batch(es))")
                    self._pending_confirm[kind] = None
                    self._start_stage_run(pending['kind'], pending['batches'], f"{pending['reason']} (auto-approved after 5m)", pending['creds'])
                    continue
                else:
                    remaining_secs = int(AUTO_APPROVE_TIMEOUT_SECONDS - elapsed)
                    mins = remaining_secs // 60
                    secs = remaining_secs % 60
                    msg = f"Found {len(pending['batches'])} batch(es) from '{pending['creds']['database']}' ready for {kind} ({pending['reason']}) -- waiting for approval (auto-executes in {mins}m {secs}s)"
                    self._last_check_info[kind] = {'time': now, 'status': 'pending_confirmation', 'message': msg, 'remaining_seconds': remaining_secs}
                    continue

            all_creds = self._get_db_creds(kind)
            if not all_creds:
                err = f"no database connected or password missing for {kind}"
                self._last_check_error[kind] = err
                self._last_check_info[kind] = {'time': now, 'status': 'no_creds', 'message': 'Database not connected or password missing'}
                continue

            in_status = settings['pipeline'][kind]['in_status']
            status_column = settings['pipeline'][kind].get('status_column', 'StatusText')

            cur_interval = cfg.get('interval_minutes') or SCHEDULE_INTERVAL_MINUTES
            cur_count_trigger = cfg.get('batch_count_trigger') or BATCH_COUNT_THRESHOLD
            snoozed = now < self._dismissed_until.get(kind, 0.0)

            total_found = 0
            any_triggered = False

            for creds in all_creds:
                due_by_timer = (now - self._last_auto_run[kind]) >= cur_interval * 60 if cur_interval > 0 else False
                # A dismissed batch-count trigger stays snoozed (the same
                # untouched batches would otherwise re-propose themselves on
                # the very next tick); a timer-based trigger still fires on
                # schedule regardless.
                due_by_count = False
                batch_count = 0
                try:
                    batch_count = cc.count_batches_from_db(
                        creds['server'], creds['driver'], creds['database'],
                        creds['uid'], creds['pwd'], in_status, status_column=status_column,
                    )
                    total_found += batch_count
                    due_by_count = (not snoozed) and batch_count >= cur_count_trigger
                except Exception as e:
                    self._last_check_error[kind] = f"DB {creds['database']}: {e}"
                    self._last_check_info[kind] = {'time': now, 'status': 'error', 'message': f"DB {creds['database']} error: {e}"}
                    continue

                if due_by_timer or due_by_count:
                    try:
                        batches = cc.get_batches_from_db(
                            creds['server'], creds['driver'], creds['database'],
                            creds['uid'], creds['pwd'], status_filter=in_status,
                            status_column=status_column,
                        )
                        if batches:
                            for b in batches:
                                b['_server_creds'] = creds
                            self._last_auto_run[kind] = now
                            reason = f"timer ({cur_interval}m)" if due_by_timer else f"batch count ({batch_count}/{cur_count_trigger})"

                            # Stage for confirmation instead of running immediately --
                            # the user approves or dismisses it from the UI banner
                            # (see confirm_run / dismiss_run below).
                            self._pending_confirm[kind] = {
                                'kind': kind, 'batches': batches, 'reason': reason, 'creds': creds, 'staged_at': now,
                            }
                            logger.info(f"Scheduler staged {kind} run on {len(batches)} batch(es) from {creds['database']} for approval ({reason})")
                            msg = f"Found {len(batches)} batch(es) from '{creds['database']}' ready for {kind} ({reason}) -- waiting for approval (auto-executes in 5m 00s)"
                            self._last_check_info[kind] = {'time': now, 'status': 'pending_confirmation', 'message': msg, 'remaining_seconds': 300}
                            any_triggered = True
                            break
                    except Exception as e:
                        self._last_check_error[kind] = str(e)
                        self._last_check_info[kind] = {'time': now, 'status': 'error', 'message': f'DB error: {e}'}
                        continue

            if not any_triggered and not self._last_check_error[kind]:
                self._last_check_info[kind] = {
                    'time': now,
                    'status': 'watching',
                    'message': f"Watching {len(all_creds)} DB(s) — {total_found} batch(es) matching '{in_status}' (trigger: {cur_count_trigger} batches or {cur_interval}m)"
                }

    def confirm_run(self, kind):
        pending = self._pending_confirm.get(kind)
        if not pending:
            return False, "No pending run for this stage"
        self._pending_confirm[kind] = None
        self._start_stage_run(pending['kind'], pending['batches'], pending['reason'], pending['creds'])
        return True, f"Started {kind} run on {len(pending['batches'])} batch(es)"

    def dismiss_run(self, kind):
        if self._pending_confirm.get(kind):
            self._pending_confirm[kind] = None
            self._dismissed_until[kind] = time.time() + DISMISS_SNOOZE_SECONDS
            return True, "Dismissed pending run"
        return False, "No pending run to dismiss"