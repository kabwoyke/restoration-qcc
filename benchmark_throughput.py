#!/usr/bin/env python3
"""
benchmark_throughput.py — measure real per-image cost on a sample of your
actual images, then compute how many workers/machines you need to hit a
target images/sec rate for the full run.

USAGE:
  python3 benchmark_throughput.py /path/to/sample_dir --target-rate 2.5

  --target-rate: images/sec you need sustained (see sizing math below).
                 For 12,000,000 images in 70 days running 24/7:
                   12_000_000 / (70*24*3600) ~= 1.98 img/sec minimum.
                 Add headroom for restarts/slow images/maintenance --
                 2.5-3.0 img/sec is a safer target for that scenario.

Pick a sample of 200-500 images from the REAL dataset (not synthetic) --
ideally a random sample so damaged/undamaged ratio matches reality, since
that ratio drives how often the fast copy2 path vs. the fill+encode path
gets hit.
"""
import argparse
import time
from pathlib import Path

import scanner


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("sample_dir", help="folder of real sample images")
    ap.add_argument("--target-rate", type=float, default=2.5, help="images/sec you need sustained")
    ap.add_argument("--out-dir", default="/tmp/benchmark_out", help="scratch output folder")
    args = ap.parse_args()

    sample_dir = Path(args.sample_dir)
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    files = sorted(p for p in sample_dir.iterdir() if p.suffix.lower() in scanner.VALID_EXTS)
    if not files:
        print(f"No images found in {sample_dir}")
        return
    n = len(files)
    print(f"Benchmarking {n} images from {sample_dir} (single core, no pool overhead)...")

    t0 = time.perf_counter()
    filled, unchanged, errors = 0, 0, 0
    for f in files:
        ok, status, detail = scanner.fill_damage(str(f), str(out_dir / f.name))
        if not ok:
            errors += 1
        elif status == "filled":
            filled += 1
        else:
            unchanged += 1
    elapsed = time.perf_counter() - t0

    sec_per_image = elapsed / n
    print(f"\n{n} images in {elapsed:.1f}s -> {sec_per_image*1000:.1f}ms/image (single core)")
    print(f"  filled: {filled}, unchanged (fast-path): {unchanged}, errors: {errors}")

    target = args.target_rate
    workers_needed = target * sec_per_image
    print(f"\nTo sustain {target} images/sec (your requested target):")
    print(f"  ~{workers_needed:.1f} worker cores needed (round up)")
    for cores_per_machine in (4, 8, 16, 32, 64):
        machines = -(-workers_needed // cores_per_machine)  # ceil
        print(f"    at {cores_per_machine} cores/machine -> {int(machines)} machine(s)")

    print(f"\nNote: this measured single-core cost. Actual parallel throughput on one "
          f"machine won't scale perfectly linearly past its core count (I/O, memory "
          f"bandwidth) -- treat these numbers as a starting estimate, then confirm with "
          f"a real multi-worker run: python3 scanner.py {sample_dir} {out_dir}_pool --workers N")


if __name__ == "__main__":
    main()
