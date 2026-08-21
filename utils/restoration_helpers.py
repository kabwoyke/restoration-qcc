import platform
from pathlib import Path

# Fixed, known batch file server -- wherever the share is mounted on THIS host
BATCH_SERVER_ROOT = Path('192.168.1.12')  # Linux, pre-mounted share
# BATCH_SERVER_ROOT = Path(r'\\192.168.1.15\batches')  # Windows UNC alternative


def _looks_like_host(segment: str) -> bool:
    """True if segment looks like an IP address (e.g. '192.168.1.15')."""
    octets = segment.split('.')
    return len(octets) == 4 and all(o.isdigit() for o in octets)


def resolve_batch_directory(db_batch_directory: str) -> Path:
    """
    Normalize whatever BatchDirectory stores in the DB against the known,
    already-mounted BATCH_SERVER_ROOT.

    DB values look like:
      '192.168.1.15/sf_documents/SF_24/RAW/M00803A/M00803A23'
      '\\\\192.168.1.15\\sf_documents\\SF_24\\RAW\\M00803A\\M00803A23'

    The leading IP identifies the source machine as far as whoever wrote
    the DB row is concerned -- it is NOT part of the actual folder
    structure once the share is mounted here, so it must be stripped
    (whatever IP it happens to be) and the remainder re-rooted under
    BATCH_SERVER_ROOT.
    """
    raw = db_batch_directory.strip().replace('\\', '/')
    raw = raw.lstrip('/')

    parts = raw.split('/')
    if parts and _looks_like_host(parts[0]):
        parts = parts[1:]

    remainder = '/'.join(parts)
    return BATCH_SERVER_ROOT / remainder


def normalize_batch_path(raw_path: str) -> Path:
    """
    Wraps a path that's ALREADY fully resolved -- e.g. batch_directory as
    returned by /fetch_batches and echoed back by the frontend on
    restore/preview calls. Do NOT re-run DB-parsing/host-stripping logic
    here; that would double-process an already-correct absolute path.
    """
    return Path(raw_path.strip())