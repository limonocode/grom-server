"""Run the UTC snapshot worker or an isolated restore drill."""

import argparse
import os
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

from . import daily_snapshot, restore, snapshot


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["daily", "once", "restore"])
    parser.add_argument("source", type=Path)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    os.umask(0o077)
    if args.command == "restore":
        restore(
            args.source,
            args.destination,
            vault=Path(os.environ["GB_KEY_DIR"]),
            master_key=bytes.fromhex(os.environ["GB_MASTER_KEY"]),
        )
        print(
            "Isolated copy verified. Reconcile accounts and held reminders before use."
        )
    elif args.command == "once":
        snapshot(args.source, args.destination)
        print("Snapshot verified.")
    else:
        while True:
            today = datetime.now(UTC).date()
            daily_snapshot(args.source, args.destination, today)
            print(f"Snapshot verified for {today.isoformat()} UTC.", flush=True)
            midnight = datetime.combine(
                today + timedelta(days=1), datetime.min.time(), UTC
            )
            time.sleep(max(1, (midnight - datetime.now(UTC)).total_seconds()))


if __name__ == "__main__":
    main()
