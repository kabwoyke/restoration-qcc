from pathlib import Path

# Wherever the Windows share '\\192.168.1.15\sf_documents' is mounted on THIS
# Linux box. Confirm with: mount | grep cifs
SF_DOCUMENTS_MOUNT = Path('/mnt/sf_documents')


def resolve_batch_directory(db_batch_directory: str) -> Path:
    """
    BatchDirectory in the DB is a Windows UNC path, e.g.:
      '\\\\192.168.1.15\\sf_documents\\SF_24\\RAW\\M00102A\\M00102A08'

    Strip the '\\\\<server>\\sf_documents\\' prefix and load the remainder
    directly from wherever that share is mounted locally.
    """
    raw = db_batch_directory.strip().strip('"').strip("'")
    raw = raw.replace('\\', '/').lstrip('/')

    parts = raw.split('/')

    # Drop the server/host segment (e.g. '192.168.1.15')
    if parts and _looks_like_host(parts[0]):
        parts = parts[1:]

    # Drop the share name segment (e.g. 'sf_documents') since that's what's
    # actually mounted at SF_DOCUMENTS_MOUNT -- everything after it is the
    # real relative path we need.
    if parts and parts[0].lower() == 'sf_documents':
        parts = parts[1:]

    remainder = '/'.join(parts)
    return SF_DOCUMENTS_MOUNT / remainder


def _looks_like_host(segment: str) -> bool:
    octets = segment.split('.')
    return len(octets) == 4 and all(o.isdigit() for o in octets)