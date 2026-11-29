"""Retention policy enforcement for run artifacts (Stage 2).

Prunes heavy per-run directories (workspace/, artifacts/, review/) older than
keep_days. events.jsonl is kept unless --purge-events is given, so lightweight
forensic history survives while bulk content is reclaimed.

Usage:
    python scripts/prune_runs.py            # dry run: list what would be pruned
    python scripts/prune_runs.py --apply
"""

from __future__ import annotations

import argparse
import shutil
import time
from pathlib import Path

HEAVY_SUBDIRS = ("workspace", "artifacts", "review", "base")


def _age_days(path: Path) -> float:
    return max(0.0, (time.time() - path.stat().st_mtime) / 86400)


def find_stale(run_root: Path, keep_days: int) -> list[Path]:
    stale: list[Path] = []
    if not run_root.is_dir():
        return stale
    for run_dir in run_root.iterdir():
        marker = run_dir / "events.jsonl"
        reference = marker if marker.exists() else run_dir
        if not reference.exists():
            continue
        if _age_days(reference) > keep_days:
            stale.append(run_dir)
    return sorted(stale)


def prune_run(run_dir: Path, purge_events: bool) -> list[str]:
    removed: list[str] = []
    for sub in HEAVY_SUBDIRS:
        target = run_dir / sub
        if target.exists():
            shutil.rmtree(target)
            removed.append(f"{sub}/")
    patch_files = list(run_dir.glob("patch-round*.diff"))
    for p in patch_files:
        p.unlink()
        removed.append(p.name)
    if purge_events and (run_dir / "events.jsonl").exists():
        (run_dir / "events.jsonl").unlink()
        removed.append("events.jsonl")
    if not any(run_dir.iterdir()):
        run_dir.rmdir()
        removed.append("<dir>")
    return removed


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-root", default="runs")
    parser.add_argument("--keep-days", type=int, default=None,
                        help="override retention.keep_days from settings.yaml")
    parser.add_argument("--purge-events", action="store_true",
                        help="also delete events.jsonl (full forensic loss)")
    parser.add_argument("--apply", action="store_true",
                        help="actually delete; without this flag only a dry run is printed")
    args = parser.parse_args()

    from sia.config import load_settings

    settings = load_settings()
    keep_days = args.keep_days if args.keep_days is not None else settings.retention.keep_days
    purge = args.purge_events or settings.retention.purge_events

    stale = find_stale(Path(args.run_root), keep_days)
    print(f"retention: keep_days={keep_days} purge_events={purge} apply={args.apply}")
    print(f"stale runs: {len(stale)}")
    exit_code = 0
    for run_dir in stale:
        if not args.apply:
            print(f"  [dry] would prune {run_dir.name}")
            continue
        try:
            removed = prune_run(run_dir, purge_events=purge)
            print(f"  pruned {run_dir.name}: {', '.join(removed) or '(nothing)'}")
        except OSError as err:
            print(f"  ERROR pruning {run_dir.name}: {err}")
            exit_code = 1
    if not args.apply:
        print("dry run - re-run with --apply to delete.")
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
