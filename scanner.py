#!/usr/bin/env python3
"""
clean_scans.py — removes black tear/background/punch-hole regions from scanned
document photos without cropping out data, and without touching the
resolution or DPI of the actual document content.

WHY THIS DESIGN (read before changing thresholds):
  - Damage detection: pixels darker than DARK_THRESH are candidates. Only
    CONNECTED BLOBS larger than MIN_BLOB_AREA are treated as "damage" (torn
    paper / punch holes / background bleed). Individual dark ink strokes are
    small, isolated blobs and are never large enough to qualify — so text is
    never touched by construction, not by luck.
  - Fill mode: FILL_MODE = "white" paints damaged regions flat white — a
    single array assignment, no inpainting at all. This is now the default:
    it's both what was asked for and far cheaper than inpainting (which was
    profiled at ~92% of total per-image runtime). FILL_MODE = "inpaint" is
    kept for cases where a blended/textured fill is wanted instead — it
    inpaints on a downsampled copy (DOWNSAMPLE_SCALE) and composites the
    result back ONLY inside the mask; pixels outside the mask are copied
    verbatim from the original — byte-identical, not just close.
  - Throughput: each image is fully independent, so batches are split across
    a multiprocessing.Pool sized to the machine's core count.

USAGE:
  python3 clean_scans.py /path/to/input_dir /path/to/output_dir
  python3 clean_scans.py /path/to/input_dir /path/to/output_dir --workers 8
  python3 clean_scans.py /path/to/input_dir /path/to/output_dir --fill inpaint
  python3 clean_scans.py one_file.jpg one_file_cleaned.jpg   # single file mode

Tune DARK_THRESH / MIN_BLOB_AREA per document batch if backgrounds differ
(e.g. lighter carbon-copy paper, different scanner black level) — see the
CONFIG block below.
"""

import argparse
import logging
import multiprocessing as mp
import shutil
import sys
import time
from pathlib import Path

import cv2
import numpy as np
from PIL import Image

from cropping_core import BACKUP_DIR_NAME, IMAGE_EXTS, list_images, make_thumb_b64, backup_target_path

logger = logging.getLogger("qcc_autocrop")

# ---------------------------- CONFIG ----------------------------
DARK_THRESH = 60          # pixels darker than this are damage candidates
MIN_BLOB_AREA = 800        # px; blobs smaller than this are assumed to be ink, not damage
MAX_BLOB_AREA_RATIO = 0.35  # blobs covering more of the page than this are assumed to be
                             # real content (a dark photo/scan block), not damage — safety rail
DILATE_ITERS = 2           # grows the mask slightly to catch anti-aliased tear edges
DOWNSAMPLE_SCALE = 4        # (inpaint mode only) inpaint at 1/scale res, then composite at full-res
INPAINT_RADIUS = 5          # (inpaint mode only) radius used at the downsampled scale
FILL_MODE = "white"          # "white" (fast, flat fill) or "inpaint" (blended, slower)
WHITE_BGR = (255, 255, 255)  # fill color in BGR — change here if "white" should be off-white/beige
VALID_EXTS = {'.jpg', '.jpeg', '.png', '.tif', '.tiff', '.bmp'}
DETECT_MAX_DIM = 2000        # detection runs on a copy downscaled so its longest side is at most
                              # this many px, then the mask is scaled back up. Damage blobs are
                              # large by definition, so they survive downscaling; this just skips
                              # doing connected-components work at full scanner resolution.
                              # Set to 0 to disable and always detect at full resolution.
# ------------------------------------------------------------------


def _damage_mask_and_count(gray: np.ndarray, dark_thresh: int = DARK_THRESH,
                            min_blob_area: int = MIN_BLOB_AREA,
                            max_blob_area_ratio: float = MAX_BLOB_AREA_RATIO,
                            dilate_iters: int = DILATE_ITERS,
                            detect_max_dim: int = DETECT_MAX_DIM) -> tuple[np.ndarray, int]:
    """Binary mask of large dark blobs (tears/background/holes) — never small ink strokes.

    A blob only counts as damage if it's bigger than min_blob_area (rules out
    text/ink strokes, which are small & isolated) AND not so big relative to
    the page that it's more likely to be real dark content than damage.
    Returns (mask, number_of_blobs_kept), mask always at gray's original resolution.

    Speed: connected-components cost scales with pixel count, but damage
    blobs are large by construction, so detection can run on a downscaled
    copy without missing anything a full-res pass would catch — this is the
    same "work small, apply at full-res" trick inpaint mode already uses.
    """
    h, w = gray.shape
    longest = max(h, w)
    scale = 1.0
    if detect_max_dim and longest > detect_max_dim:
        scale = detect_max_dim / longest
        small_w, small_h = max(1, int(round(w * scale))), max(1, int(round(h * scale)))
        detect_gray = cv2.resize(gray, (small_w, small_h), interpolation=cv2.INTER_AREA)
    else:
        detect_gray = gray

    dh, dw = detect_gray.shape
    total_px = dh * dw
    # min_blob_area is defined in full-res pixels; scale it down to match the
    # detection resolution (area scales with scale^2, not scale)
    scaled_min_area = min_blob_area * (scale ** 2)

    dark = (detect_gray < dark_thresh).astype(np.uint8)
    num, labels, stats, _ = cv2.connectedComponentsWithStats(dark, connectivity=8)

    small_mask = np.zeros((dh, dw), np.uint8)
    kept = 0
    for i in range(1, num):
        area = stats[i, cv2.CC_STAT_AREA]
        if area <= scaled_min_area:
            continue
        if (area / total_px) > max_blob_area_ratio:
            continue
        small_mask[labels == i] = 255
        kept += 1

    if kept == 0:
        return np.zeros((h, w), np.uint8), 0

    if scale != 1.0:
        mask = cv2.resize(small_mask, (w, h), interpolation=cv2.INTER_NEAREST)
    else:
        mask = small_mask

    if dilate_iters > 0:
        mask = cv2.dilate(mask, np.ones((5, 5), np.uint8), iterations=dilate_iters)
    return mask, kept


def build_damage_mask(gray: np.ndarray) -> np.ndarray:
    """Module-default mask builder, used by the clean_array/clean_file CLI path."""
    mask, _ = _damage_mask_and_count(gray)
    return mask


def clean_array(img: np.ndarray, fill_mode: str = FILL_MODE) -> tuple[np.ndarray, dict]:
    """Core op: returns (cleaned_bgr_image, stats_dict). No file I/O here."""
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    h, w = gray.shape
    mask = build_damage_mask(gray)
    mask_bool = mask > 0

    if not mask_bool.any():
        return img.copy(), {"mask_pct": 0.0, "fill_mode": fill_mode}

    out = img.copy()

    if fill_mode == "white":
        out[mask_bool] = WHITE_BGR  # one assignment — this is the entire op

    elif fill_mode == "inpaint":
        small_w, small_h = max(1, w // DOWNSAMPLE_SCALE), max(1, h // DOWNSAMPLE_SCALE)
        small_img = cv2.resize(img, (small_w, small_h), interpolation=cv2.INTER_AREA)
        small_mask = cv2.resize(mask, (small_w, small_h), interpolation=cv2.INTER_NEAREST)
        small_mask = cv2.dilate(small_mask, np.ones((3, 3), np.uint8), iterations=1)
        small_result = cv2.inpaint(small_img, small_mask, INPAINT_RADIUS, cv2.INPAINT_TELEA)
        upsampled = cv2.resize(small_result, (w, h), interpolation=cv2.INTER_LINEAR)
        out[mask_bool] = upsampled[mask_bool]

    else:
        raise ValueError(f"unknown fill_mode: {fill_mode!r} (use 'white' or 'inpaint')")

    stats = {"mask_pct": round(100 * mask_bool.mean(), 2), "fill_mode": fill_mode}
    return out, stats


def clean_file(in_path: Path, out_path: Path, fill_mode: str = FILL_MODE) -> dict:
    """Loads, cleans, and saves one image — preserving original DPI + pixel dimensions."""
    t0 = time.perf_counter()

    pil_orig = Image.open(in_path)
    orig_dpi = pil_orig.info.get('dpi')
    orig_size = pil_orig.size

    img = cv2.imread(str(in_path))
    if img is None:
        return {"file": str(in_path), "error": "could not read image"}

    cleaned, stats = clean_array(img, fill_mode=fill_mode)

    out_path.parent.mkdir(parents=True, exist_ok=True)

    if stats["mask_pct"] == 0.0 and Path(in_path).resolve() != Path(out_path).resolve():
        # No damage found — copy the original bytes verbatim instead of paying
        # for an RGB convert + JPEG re-encode that would only recompress an
        # image that never needed to change.
        shutil.copy2(in_path, out_path)
        out_size = orig_size
    else:
        rgb = cv2.cvtColor(cleaned, cv2.COLOR_BGR2RGB)
        out_img = Image.fromarray(rgb)
        save_kwargs = {"quality": 95}
        if orig_dpi:
            save_kwargs["dpi"] = orig_dpi
        out_img.save(out_path, **save_kwargs)
        out_size = out_img.size

    assert out_size == orig_size, "pixel dimensions changed — should never happen"

    stats.update({
        "file": str(in_path),
        "out": str(out_path),
        "size": orig_size,
        "dpi": orig_dpi,
        "seconds": round(time.perf_counter() - t0, 3),
    })
    return stats


def _worker(args):
    in_path, out_path, fill_mode = args
    try:
        return clean_file(in_path, out_path, fill_mode=fill_mode)
    except Exception as e:  # keep a bad file from killing the whole batch
        return {"file": str(in_path), "error": str(e)}


def run_batch(input_dir: Path, output_dir: Path, workers: int, fill_mode: str = FILL_MODE):
    files = sorted(p for p in input_dir.iterdir() if p.suffix.lower() in VALID_EXTS)
    if not files:
        print(f"No images found in {input_dir}")
        return

    jobs = [(f, output_dir / f.name, fill_mode) for f in files]
    print(f"{len(jobs)} images, {workers} worker process(es), fill_mode={fill_mode}...")

    t0 = time.perf_counter()
    results = []
    with mp.Pool(workers) as pool:
        for i, r in enumerate(pool.imap_unordered(_worker, jobs), 1):
            results.append(r)
            tag = "ERROR" if "error" in r else f"{r['seconds']}s  mask={r.get('mask_pct','-')}%"
            print(f"[{i}/{len(jobs)}] {Path(r['file']).name}  {tag}")

    elapsed = time.perf_counter() - t0
    errors = [r for r in results if "error" in r]
    print(f"\nDone: {len(jobs)} images in {elapsed:.1f}s "
          f"({elapsed/len(jobs):.2f}s/image avg, {workers} workers)")
    if errors:
        print(f"{len(errors)} file(s) failed:")
        for e in errors:
            print(f"  {e['file']}: {e['error']}")


# =====================================================================
# App-facing API (used by app.py / app2.py / utils/helpers.py).
# Same blob-detection as clean_array() above, wrapped to match the
# interface the Flask app already depends on: PIL-based reading (handles
# more formats/color modes than cv2.imread), DPI preservation, and a
# (success, status, detail) return contract with 'filled'/'unchanged'/'error'.
# =====================================================================

def fill_damage(image_path, output_path, dark_threshold=DARK_THRESH,
                 max_blob_ratio=MAX_BLOB_AREA_RATIO):
    """
    Apply white fill to black damage blobs.
    Returns (success, status, detail) where status is 'filled', 'unchanged', or 'error'.
    """
    try:
        with Image.open(image_path) as pil_img:
            dpi = pil_img.info.get('dpi', (300, 300))
            orig_size = pil_img.size  # (w, h) — geometry must never change here
            frame = pil_img.convert('RGB')
            img_np = np.array(frame)  # (h, w, 3) RGB
            img_bgr = cv2.cvtColor(img_np, cv2.COLOR_RGB2BGR)
            gray = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2GRAY)

            mask, kept = _damage_mask_and_count(
                gray, dark_thresh=dark_threshold, max_blob_area_ratio=max_blob_ratio
            )

            if kept == 0:
                # source and output are the same path when this stage is chained
                # after rotation/crop (their backup already exists, so this stage
                # reads and writes img_path in place) — nothing to copy in that case.
                if Path(image_path).resolve() != Path(output_path).resolve():
                    shutil.copy2(image_path, output_path)  # byte-identical, no decode/encode cost
                return True, "unchanged", "no fillable blobs"

            result_bgr = img_bgr.copy()
            result_bgr[mask == 255] = WHITE_BGR
            result_rgb = cv2.cvtColor(result_bgr, cv2.COLOR_BGR2RGB)
            result_pil = Image.fromarray(result_rgb)

            # Safety net: this stage must only paint masked pixels white, never
            # touch geometry. If a rotation/crop stage ran before this one, its
            # output size is what "correct" means here -- fail loudly rather
            # than silently write something resized.
            if result_pil.size != orig_size:
                return False, "error", (
                    f"internal error: output size {result_pil.size} != input size "
                    f"{orig_size} -- refusing to write, image left untouched"
                )

            result_pil.save(output_path, dpi=dpi, quality=100, subsampling=0)

            return True, "filled", f"filled {kept} blob(s) with solid plain white"
    except Exception as e:
        return False, "error", str(e)


def generate_preview(batch_dir, threshold=DARK_THRESH, sample_size=6):
    """Read-only preview: returns before/after thumbnails for a sample."""
    batch_dir = Path(batch_dir)
    images = list_images(batch_dir)
    sample = images[:max(0, sample_size)]
    previews = []

    temp_dir = batch_dir / "__autofill_temp__"
    temp_dir.mkdir(exist_ok=True)

    try:
        for p in sample:
            try:
                with Image.open(p) as im:
                    im.seek(0)
                    frame = im.convert('RGB') if im.mode != 'RGB' else im.copy()
                    before_b64 = make_thumb_b64(frame)

                out_path = temp_dir / (p.stem + ".jpg")
                success, status, detail = fill_damage(str(p), str(out_path), threshold)
                if not success:
                    previews.append({'filename': p.name, 'status': 'error', 'error': detail})
                    continue
                if out_path.exists():
                    filled_img = Image.open(out_path)
                    after_b64 = make_thumb_b64(filled_img)
                    previews.append({
                        'filename': p.name,
                        'status': status,
                        'detail': detail,
                        'before': before_b64,
                        'after': after_b64,
                    })
                else:
                    previews.append({'filename': p.name, 'status': 'error', 'error': 'Output file not created'})
            except Exception as e:
                previews.append({'filename': p.name, 'status': 'error', 'error': str(e)})
    finally:
        try:
            shutil.rmtree(temp_dir, ignore_errors=True)
        except Exception:
            pass

    return {
        'batch_directory': str(batch_dir),
        'total_images': len(images),
        'sample_count': len(sample),
        'previews': previews,
    }


def process_batch_with_backup(batch_dir, threshold=DARK_THRESH,
                              progress_cb=None, cancel_check=None,
                              skip_backup=False):
    """
    Backup then fill damage for each image in batch_dir.
    Accelerated with multi-threaded ThreadPoolExecutor parallel execution.
    """
    import concurrent.futures
    import os
    batch_dir = Path(batch_dir)
    backup_dir = batch_dir / BACKUP_DIR_NAME

    if not skip_backup:
        backup_dir.mkdir(parents=True, exist_ok=True)

    image_files = list_images(batch_dir)
    total = len(image_files)

    stats = {
        "total_images": total,
        "moved_to_backup": 0,
        "already_backed_up": 0,
        "filled_success": 0,
        "filled_unchanged": 0,
        "filled_failed": 0,
        "backup_dir": str(backup_dir),
        "errors": [],
    }

    if total == 0:
        return stats

    def _process_one(item):
        idx, img_path = item
        if cancel_check and cancel_check():
            return idx, False, "cancelled", "Cancelled by user", None, False, False
        rel = img_path.relative_to(batch_dir)
        is_moved = False
        is_backed_up = False
        try:
            if skip_backup:
                source_path = img_path
            else:
                backup_path = backup_target_path(backup_dir, rel)
                backup_path.parent.mkdir(parents=True, exist_ok=True)
                if backup_path.exists():
                    source_path = img_path
                    is_backed_up = True
                else:
                    shutil.move(str(img_path), str(backup_path))
                    source_path = backup_path
                    is_moved = True

            success, status, detail = fill_damage(str(source_path), str(img_path), threshold)
            return idx, success, status, detail, rel, is_moved, is_backed_up
        except Exception as e:
            return idx, False, "error", str(e), rel, False, False

    max_workers = min(32, max(4, (os.cpu_count() or 4) * 2))
    completed_count = 0

    with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as executor:
        futures = [executor.submit(_process_one, (i, p)) for i, p in enumerate(image_files, start=1)]
        for f in concurrent.futures.as_completed(futures):
            idx, success, status, detail, rel, is_moved, is_backed_up = f.result()
            completed_count += 1
            if is_moved:
                stats["moved_to_backup"] += 1
            if is_backed_up:
                stats["already_backed_up"] += 1

            if progress_cb:
                progress_cb(completed_count, total, str(rel))

            if not success:
                stats["filled_failed"] += 1
                if detail:
                    stats["errors"].append(f"{rel}: {detail}")
            elif status == "unchanged":
                stats["filled_unchanged"] += 1
            else:
                stats["filled_success"] += 1

    return stats


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("input", help="input image file or directory")
    ap.add_argument("output", help="output image file or directory")
    ap.add_argument("--workers", type=int, default=mp.cpu_count(),
                     help=f"parallel processes (default: all cores = {mp.cpu_count()})")
    ap.add_argument("--fill", choices=["white", "inpaint"], default=FILL_MODE,
                     help=f"fill style for damaged regions (default: {FILL_MODE})")
    args = ap.parse_args()

    in_path, out_path = Path(args.input), Path(args.output)

    if in_path.is_dir():
        run_batch(in_path, out_path, args.workers, fill_mode=args.fill)
    else:
        result = clean_file(in_path, out_path, fill_mode=args.fill)
        print(result)


if __name__ == "__main__":
    main()