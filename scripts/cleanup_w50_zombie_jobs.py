#!/usr/bin/env python3
"""One-off W50 cleanup CLI for historical zombie / dirty-runtime-field job records (IMP-010).

Thin shell around ``covey.app.stale.scan_zombie_jobs`` and ``apply_zombie_cleanup``.
Runs strictly read-only dry-run unless ``--apply`` is explicitly passed.
Never executed automatically during tests or deploy; operator runs manually at rollout.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from covey.app.stale import ZOMBIE_DEFAULT_OLDER_THAN_HOURS, apply_zombie_cleanup, scan_zombie_jobs


def _parse_job_ids(raw: str | None) -> set[int] | None:
    if not raw or not raw.strip():
        return None
    out: set[int] = set()
    for part in raw.split(","):
        text = part.strip().lstrip("#")
        if text:
            out.add(int(text))
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="One-off W50 cleanup for historical zombie/dirty job records (dry-run by default)."
    )
    parser.add_argument(
        "--state-dir",
        default=os.environ.get("COVEY_DATA_HOME", ""),
        help="Bridge state directory containing jobs/ (defaults to $COVEY_DATA_HOME).",
    )
    parser.add_argument(
        "--older-than-hours",
        type=float,
        default=ZOMBIE_DEFAULT_OLDER_THAN_HOURS,
        help="Minimum age in hours before a dead-runner waiting_user running record is considered stranded (default: 18).",
    )
    parser.add_argument(
        "--job-ids",
        default="",
        help="Optional comma-separated job IDs to restrict scan/cleanup (e.g. 1391,2804,2808,2667,1365,2999).",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Persist changes to disk. Without --apply, runs strictly read-only dry-run.",
    )
    parser.add_argument("--json", action="store_true", help="Emit JSON summary to stdout.")
    args = parser.parse_args(argv)

    if not args.state_dir:
        parser.error("--state-dir or $COVEY_DATA_HOME is required")
    state_dir = Path(args.state_dir)
    job_ids = _parse_job_ids(args.job_ids)
    candidates = scan_zombie_jobs(state_dir, older_than_hours=args.older_than_hours, job_ids=job_ids)
    result: dict[str, Any] = {
        "state_dir": str(state_dir),
        "mode": "apply" if args.apply else "dry-run",
        "stranded_running_count": sum(1 for c in candidates if c["kind"] == "stranded_running"),
        "dirty_settled_count": sum(1 for c in candidates if c["kind"] == "dirty_settled"),
        "candidates": candidates,
    }
    if args.apply and candidates:
        result["apply_result"] = apply_zombie_cleanup(state_dir, candidates)
    elif args.apply:
        result["apply_result"] = {
            "applied": True,
            "cleaned_stranded_running": [],
            "cleaned_dirty_settled": [],
            "skipped": [],
        }

    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(
            f"[{result['mode']}] state_dir={state_dir} "
            f"stranded_running={result['stranded_running_count']} "
            f"dirty_settled={result['dirty_settled_count']}"
        )
        for item in candidates:
            print(
                f"  - {item['kind']} job=#{item['job_id']} key={item['key']} "
                f"status={item['status']}->{item['target_status']} age={item['age_hours']}h "
                f"process_alive={item['process_alive']} command_since={item['command_since']}"
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
