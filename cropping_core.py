"""
cropping_core.py
-----------------
Reusable core logic for the QCC Auto-Crop tool.
"""
import base64
import io
import logging
import shutil
import time
from pathlib import Path
from utils.image_utils import list_images , count_images , BACKUP_DIR_NAME , IMAGE_EXTS
from db import *
import cv2
import numpy as np
from PIL import Image
import platform
from pathlib import Path, PureWindowsPath


logger = logging.getLogger("qcc_autocrop")


# ---------------------------------------------------------------------------
# Core crop-detection logic
# ---------------------------------------------------------------------------

def _detect_crop_box(img_np, threshold):
    """Bounding box of the largest foreground contour, or None."""
    gray = cv2.cvtColor(img_np, cv2.COLOR_BGR2GRAY)
    _, thresh = cv2.threshold(gray, threshold, 255, cv2.THRESH_BINARY)
    contours, _ = cv2.findContours(thresh, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)

    if not contours:
        return None

    largest_contour = max(contours, key=cv2.contourArea)
    x, y, w, h = cv2.boundingRect(largest_contour)

    if w < img_np.shape[1] * 0.4 or h < img_np.shape[0] * 0.4:
        return None

    return x, y, w, h


def _crop_frame(img_pil_frame, threshold):
    """Crop a single PIL frame. Returns (cropped_pil, status, orig_size)."""
    original_mode = img_pil_frame.mode
    rgb_frame = img_pil_frame.convert('RGB') if original_mode != 'RGB' else img_pil_frame.copy()

    img_np = cv2.cvtColor(np.array(rgb_frame), cv2.COLOR_RGB2BGR)
    orig_w, orig_h = rgb_frame.width, rgb_frame.height

    box = _detect_crop_box(img_np, threshold)

    if box is not None:
        x, y, w, h = box
        if (w, h) != (orig_w, orig_h):
            img_np = img_np[y:y + h, x:x + w]
            status = 'cropped'
        else:
            status = 'unchanged'
    else:
        status = 'unchanged'

    cropped_rgb = cv2.cvtColor(img_np, cv2.COLOR_BGR2RGB)
    cropped_pil = Image.fromarray(cropped_rgb)

    if original_mode in ['1', 'L', 'P', 'RGB', 'RGBA']:
        cropped_pil = cropped_pil.convert(original_mode)

    return cropped_pil, status, (orig_w, orig_h)


def remove_black_borders(image_path, output_path, threshold=150):
    """Crop image_path and save to output_path. Returns (success, message)."""
    try:
        with Image.open(image_path) as img_pil:
            n_frames = getattr(img_pil, "n_frames", 1)
            default_dpi = img_pil.info.get('dpi', (300, 300))

            cropped_frames, statuses, sizes = [], [], []

            for frame_idx in range(n_frames):
                img_pil.seek(frame_idx)
                cropped_pil, status, orig_size = _crop_frame(img_pil, threshold)
                cropped_frames.append(cropped_pil)
                statuses.append(status)
                sizes.append((orig_size, cropped_pil.size))

            first, rest = cropped_frames[0], cropped_frames[1:]
            if rest:
                first.save(output_path, dpi=default_dpi, quality=95, save_all=True, append_images=rest)
            else:
                first.save(output_path, dpi=default_dpi, quality=95)

            any_cropped = any(s == 'cropped' for s in statuses)
            if any_cropped:
                return True, None
            else:
                return True, f"UNCHANGED: no reliable border found on any of {n_frames} page(s)"

    except Exception as e:
        return False, f"Error processing {image_path}: {str(e)}"


def make_thumb_b64(pil_img, max_dim=380):
    """Downscale a PIL image and return it as a base64 JPEG string."""
    thumb = pil_img.copy()
    thumb.thumbnail((max_dim, max_dim))
    if thumb.mode not in ('RGB', 'L'):
        thumb = thumb.convert('RGB')
    buf = io.BytesIO()
    thumb.save(buf, format='JPEG', quality=82)
    return base64.b64encode(buf.getvalue()).decode('utf-8')


# ---------------------------------------------------------------------------
# Filesystem helpers
# ---------------------------------------------------------------------------





def discover_batches_from_folder(parent_folder):
    """Walk parent_folder/<box>/<batch> and return batch descriptors."""
    parent = Path(parent_folder)
    discovered = []

    if not parent.exists():
        raise FileNotFoundError(f"Folder does not exist: {parent_folder}")
    if not parent.is_dir():
        raise NotADirectoryError(f"Not a folder: {parent_folder}")

    box_dirs = sorted(p for p in parent.iterdir() if p.is_dir())
    if not box_dirs:
        return discovered

    for box_dir in box_dirs:
        batch_dirs = sorted(p for p in box_dir.iterdir() if p.is_dir())
        if batch_dirs:
            for batch_dir in batch_dirs:
                discovered.append({
                    'BatchID': None,
                    'BatchName': f"{box_dir.name}/{batch_dir.name}",
                    'BatchDirectory': str(batch_dir),
                    'ImageCount': count_images(batch_dir),
                })
        else:
            if count_images(box_dir) > 0:
                discovered.append({
                    'BatchID': None,
                    'BatchName': box_dir.name,
                    'BatchDirectory': str(box_dir),
                    'ImageCount': count_images(box_dir),
                })

    return discovered


def backup_target_path(backup_dir, rel):
    """
    Compute the backup file path for `rel` inside `backup_dir`, appending an
    '_1' suffix to the filename (e.g. 'img.jpg' -> 'img_1.jpg').

    If the stem already ends with '_1' (which can happen if a filename
    legitimately already carries that suffix), it is NOT appended again --
    this keeps the naming stable and prevents '_1_1' style collisions when
    multiple pipeline stages (autofill / cropping / orientation) each call
    this helper against the same original filename.
    """
    rel = Path(rel)
    stem = rel.stem
    if stem.endswith('_1'):
        new_name = rel.name
    else:
        new_name = f"{stem}_1{rel.suffix}"
    return backup_dir / rel.with_name(new_name)


def ensure_backup_folder(batch_dir):
    """Create QCCBackups under batch_dir. Skip (no-op) if it already exists."""
    backup_dir = Path(batch_dir) / BACKUP_DIR_NAME
    if backup_dir.exists():
        return {'created': False, 'path': str(backup_dir), 'status': 'skipped (already exists)'}
    backup_dir.mkdir(parents=True, exist_ok=True)
    return {'created': True, 'path': str(backup_dir), 'status': 'created'}


def prepare_backup_folders(batches):
    """For every batch that has images, ensure its QCCBackups folder exists."""
    results = []
    for b in batches:
        batch_dir = Path(b['BatchDirectory'])
        if not batch_dir.exists():
            results.append({
                'batch_name': b['BatchName'], 'batch_directory': str(batch_dir),
                'status': 'skipped (directory missing)', 'image_count': 0,
            })
            continue
        n_images = count_images(batch_dir)
        if n_images == 0:
            results.append({
                'batch_name': b['BatchName'], 'batch_directory': str(batch_dir),
                'status': 'skipped (no images)', 'image_count': 0,
            })
            continue
        r = ensure_backup_folder(batch_dir)
        results.append({
            'batch_name': b['BatchName'],
            'batch_directory': str(batch_dir),
            'status': r['status'],
            'backup_path': r['path'],
            'image_count': n_images,
        })
    return results


# ---------------------------------------------------------------------------
# Preview (read-only)
# ---------------------------------------------------------------------------

def generate_preview(batch_dir, threshold=150, sample_size=6):
    batch_dir = Path(batch_dir)
    images = list_images(batch_dir)
    sample = images[:max(0, sample_size)]
    previews = []

    for p in sample:
        try:
            with Image.open(p) as img:
                img.seek(0)
                frame = img.convert('RGB') if img.mode != 'RGB' else img.copy()
                cropped_pil, status, orig_size = _crop_frame(frame, threshold)
                previews.append({
                    'filename': p.name,
                    'status': status,
                    'orig_size': list(orig_size),
                    'new_size': list(cropped_pil.size),
                    'before': make_thumb_b64(frame),
                    'after': make_thumb_b64(cropped_pil),
                })
        except Exception as e:
            previews.append({'filename': p.name, 'status': 'error', 'error': str(e)})

    return {
        'batch_directory': str(batch_dir),
        'total_images': len(images),
        'sample_count': len(sample),
        'previews': previews,
    }


# ---------------------------------------------------------------------------
# Live run: backup-then-crop
# ---------------------------------------------------------------------------

def process_batch_with_backup(batch_dir, threshold=150, progress_cb=None, cancel_check=None,
                              skip_backup=False):
    """
    Crop every image in batch_dir.

    skip_backup=True: this stage is part of a multi-stage chain and an earlier
    stage has already moved originals to QCCBackups.  Read directly from img_path
    and write in place; skip all backup accounting.
    """
    batch_dir = Path(batch_dir)
    backup_dir = batch_dir / BACKUP_DIR_NAME

    if not skip_backup:
        backup_dir.mkdir(parents=True, exist_ok=True)

    image_files = list_images(batch_dir)
    total = len(image_files)

    stats = {
        'total_images': total,
        'moved_to_backup': 0,
        'already_backed_up': 0,
        'cropped_success': 0,
        'cropped_unchanged': 0,
        'cropped_failed': 0,
        'backup_dir': str(backup_dir),
        'errors': [],
    }

    for idx, img_path in enumerate(image_files, start=1):
        if cancel_check and cancel_check():
            stats['cancelled_at'] = idx
            break

        rel = img_path.relative_to(batch_dir)

        try:
            if skip_backup:
                source_path = img_path
            else:
                backup_path = backup_target_path(backup_dir, rel)
                backup_path.parent.mkdir(parents=True, exist_ok=True)
                if backup_path.exists():
                    stats['already_backed_up'] += 1
                    source_path = img_path
                else:
                    shutil.move(str(img_path), str(backup_path))
                    stats['moved_to_backup'] += 1
                    source_path = backup_path

            success, msg = remove_black_borders(str(source_path), str(img_path), threshold=threshold)
            if not success:
                stats['cropped_failed'] += 1
                stats['errors'].append(f"{rel}: {msg}")
            elif msg and msg.startswith("UNCHANGED:"):
                stats['cropped_unchanged'] += 1
            else:
                stats['cropped_success'] += 1
        except Exception as e:
            stats['cropped_failed'] += 1
            stats['errors'].append(f"{rel}: {str(e)}")

        if progress_cb:
            progress_cb(idx, total, str(rel))

    return stats


# ---------------------------------------------------------------------------
# SQL Server helpers with status column support
# ---------------------------------------------------------------------------

from db import _connect



def format_time(seconds):
    hours, remainder = divmod(seconds, 3600)
    minutes, seconds = divmod(remainder, 60)
    return f"{int(hours)}h {int(minutes)}m {int(seconds)}s"


# RESTORATION
# ---------------------------------------------------------------------------
# Restore: move backed-up originals back over the processed images
# ---------------------------------------------------------------------------

def original_path_from_backup(batch_dir, backup_rel):
    """
    Inverse of backup_target_path().

    Given a path relative to backup_dir (e.g. 'img_1.jpg'), return the
    corresponding path in batch_dir with the '_1' suffix stripped
    (e.g. batch_dir/'img.jpg').

    If the backup filename does NOT end in '_1' (edge case: the original
    file's stem already ended in '_1' before backup, so backup_target_path
    left it unchanged), the name is used as-is.
    """
    rel = Path(backup_rel)
    stem = rel.stem
    if stem.endswith('_1'):
        orig_stem = stem[:-2]
    else:
        orig_stem = stem
    return Path(batch_dir) / rel.with_name(f"{orig_stem}{rel.suffix}")



# ---------------------------------------------------------------------------
# Restore a single file from QCCBackups back to the batch root
# ---------------------------------------------------------------------------

def restore_single_file(batch_dir, filename):
    """
    Move one file from batch_dir/QCCBackups back to batch_dir, restoring the
    original (pre-processing) version and overwriting the current processed
    version sitting at that path. QCCBackups itself is never deleted --
    only the one matching file is moved out of it.
    """
    batch_dir = Path(batch_dir)
    backup_dir = batch_dir / BACKUP_DIR_NAME

    if not backup_dir.exists():
        return {'success': False, 'error': f"No backup folder found at {backup_dir}"}

    # filename passed in is the ORIGINAL name (e.g. 'img.jpg'), so we need to
    # find its backed-up counterpart inside QCCBackups (e.g. 'img_1.jpg')
    target_path = batch_dir / filename
    backup_path = backup_target_path(backup_dir, filename)

    if not backup_path.exists():
        return {
            'success': False,
            'error': f"Backup file not found: {backup_path}",
        }

    try:
        target_path.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(backup_path), str(target_path))
    except Exception as e:
        return {'success': False, 'error': str(e)}

    return {
        'success': True,
        'restored_file': str(target_path),
        'backup_path_removed': str(backup_path),
        'backup_dir': str(backup_dir),
    }


# def restore_batch_from_backup(batch_dir, progress_cb=None, cancel_check=None,
#                                remove_backup_dir=False):
#     """
#     Restore every image in batch_dir/QCCBackups back to its original location,
#     overwriting whatever processed (cropped/rotated/filled) version currently
#     sits there.

#     remove_backup_dir=True: delete the now-empty QCCBackups folder once every
#     file has been moved back out of it. Leave False if you want to re-run the
#     pipeline again afterwards without re-discovering the batch.
#     """
#     batch_dir = Path(batch_dir)
#     backup_dir = batch_dir / BACKUP_DIR_NAME

#     stats = {
#         'total_backup_images': 0,
#         'restored': 0,
#         'failed': 0,
#         'errors': [],
#         'backup_dir': str(backup_dir),
#     }

#     if not backup_dir.exists():
#         stats['error'] = f"No backup folder found at {backup_dir}"
#         return stats

#     backup_files = list_images(backup_dir)
#     stats['total_backup_images'] = len(backup_files)
#     total = len(backup_files)

#     for idx, backup_path in enumerate(backup_files, start=1):
#         if cancel_check and cancel_check():
#             stats['cancelled_at'] = idx
#             break

#         rel = backup_path.relative_to(backup_dir)
#         target_path = original_path_from_backup(batch_dir, rel)

#         try:
#             target_path.parent.mkdir(parents=True, exist_ok=True)
#             shutil.move(str(backup_path), str(target_path))
#             stats['restored'] += 1
#         except Exception as e:
#             stats['failed'] += 1
#             stats['errors'].append(f"{rel}: {str(e)}")

#         if progress_cb:
#             progress_cb(idx, total, str(rel))

#     if remove_backup_dir:
#         try:
#             # only rmtree if it's actually empty of images to avoid nuking
#             # anything unexpected that landed in there
#             remaining = list_images(backup_dir)
#             if not remaining:
#                 shutil.rmtree(backup_dir)
#                 stats['backup_dir_removed'] = True
#             else:
#                 stats['backup_dir_removed'] = False
#                 stats['backup_dir_removed_reason'] = f"{len(remaining)} files still present"
#         except Exception as e:
#             stats['backup_dir_removed'] = False
#             stats['remove_error'] = str(e)

#     return stats