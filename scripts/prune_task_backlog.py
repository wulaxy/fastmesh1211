#!/usr/bin/env python3
"""One-off maintenance: prune the historical task backlog.

The service keeps at most MAX_TASKS_IN_MEMORY (500) tasks in memory
and now deletes evicted task artifacts, but older installs left
thousands of orphaned files in data/tasks.  This script keeps the
newest N *.json records (same ordering as tasks._load_persisted_tasks)
plus their companion files (*.events.jsonl / *.stdout.txt /
*.stderr.txt) and removes the rest.  Run with the service stopped,
after taking a backup.

    python scripts/prune_task_backlog.py --tasks-dir D:/tool/FastMesh/data/tasks
    python scripts/prune_task_backlog.py --tasks-dir ... --dry-run
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

KEEP_SUFFIXES = (".json", ".events.jsonl", ".stdout.txt", ".stderr.txt")


def task_id_of(path: Path) -> str | None:
    name = path.name
    for suffix in (".stdout.txt", ".stderr.txt", ".events.jsonl", ".json"):
        if name.endswith(suffix):
            return name[: -len(suffix)]
    return None


def plan(tasks_dir: Path, keep: int) -> tuple[list[Path], list[Path], int]:
    json_files = []
    for p in tasks_dir.glob("*.json"):
        try:
            json_files.append((p.stat().st_mtime_ns, p.stat().st_size, p))
        except OSError:
            continue
    json_files.sort(key=lambda row: (row[0], row[1]))
    kept = json_files[-keep:] if keep > 0 else []
    kept_ids = {p.stem for _, _, p in kept}
    keep_paths = {p.name for _, _, p in kept}
    for task_id in kept_ids:
        for suffix in KEEP_SUFFIXES:
            if (tasks_dir / f"{task_id}{suffix}").exists():
                keep_paths.add(f"{task_id}{suffix}")
    all_files = [p for p in tasks_dir.iterdir() if p.is_file()]
    to_delete, to_keep = [], []
    for p in sorted(all_files):
        if p.name in keep_paths:
            to_keep.append(p)
        else:
            to_delete.append(p)
    return to_keep, to_delete, len(json_files)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tasks-dir", required=True)
    ap.add_argument("--keep", type=int, default=500)
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)
    root = Path(args.tasks_dir)
    if not root.is_dir():
        print(f"not a directory: {root}", file=sys.stderr)
        return 2
    keep, delete, json_total = plan(root, args.keep)
    freed = sum(p.stat().st_size for p in delete)
    print(f"tasks={json_total} keep_tasks={args.keep} "
          f"keep_files={len(keep)} delete_files={len(delete)} "
          f"freed_bytes={freed}")
    if args.dry_run:
        return 0
    removed = 0
    for p in delete:
        try:
            p.unlink()
            removed += 1
        except OSError as exc:
            print(f"skip {p.name}: {exc}", file=sys.stderr)
    print(f"deleted={removed}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
