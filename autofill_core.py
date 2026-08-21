"""
autofill_core.py
----------------
Auto-Fill stage: fill small black damage patches with solid white.
Delegates to enhanced scanner.py for fast downscaled damage detection & parallel processing.
"""
from scanner import (
    DARK_THRESH as DARK_THRESHOLD,
    MAX_BLOB_AREA_RATIO,
    fill_damage,
    generate_preview,
    process_batch_with_backup,
)

__all__ = [
    "DARK_THRESHOLD",
    "MAX_BLOB_AREA_RATIO",
    "fill_damage",
    "generate_preview",
    "process_batch_with_backup",
]