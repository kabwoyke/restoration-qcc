import threading

JOBS = {}
JOBS_LOCK = threading.Lock()

ACTIVE_STAGE_JOB = {
    "rotation": None,
    "crop": None,
    "autofill": None,
}

LAST_DB_CREDS = {
    "server": None,
    "driver": None,
    "database": None,
    "uid": None,
    "pwd": None,
}

STAGE_DB_CREDS = {'rotation': None, 'crop': None, 'autofill': None}

# In-memory scheduler passwords -- never written to disk.
# Populated when the user submits the scheduler DB panel or connects via a
# stage panel.  Cleared on process restart (by design -- passwords are not
# persisted).
SCHEDULER_PWDS: dict = {'rotation': None, 'crop': None, 'autofill': None}