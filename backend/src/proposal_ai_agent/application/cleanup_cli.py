"""CLI entry for retention cleanup."""

from __future__ import annotations

import argparse
import json

from proposal_ai_agent.application.persistence.db import ensure_database, initialize_database
from proposal_ai_agent.application.services.cleanup_service import run_cleanup


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="BDIL application storage cleanup")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        default=False,
        help="Report actions without deleting (default when --execute is absent)",
    )
    parser.add_argument(
        "--execute",
        action="store_true",
        default=False,
        help="Perform deletions",
    )
    args = parser.parse_args(argv)
    initialize_database()
    ensure_database()
    dry_run = not args.execute
    if args.dry_run:
        dry_run = True
    plan = run_cleanup(dry_run=dry_run)
    print(json.dumps(plan.as_dict(), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
