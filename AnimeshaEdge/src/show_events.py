"""Print the recent event log.

    python -m src.show_events          # last 20 sightings
    python -m src.show_events 50
"""

from __future__ import annotations

import argparse
import sys

from .events import EventLog


def main() -> int:
    parser = argparse.ArgumentParser(description="Show recent sightings.")
    parser.add_argument("limit", nargs="?", type=int, default=20, help="rows to show (default 20)")
    parser.add_argument("--db", default="data/events.db")
    args = parser.parse_args()

    log = EventLog(args.db)
    rows = log.recent(args.limit)
    if not rows:
        print("No events recorded yet -- run ./start.sh and stand in front of the camera.")
        log.close()
        return 0

    print(f"{'timestamp':<21} {'camera':<15} {'name':<22} {'score':<7} saved face")
    print("-" * 88)
    for ts, camera_id, name, similarity, image_path in rows:
        print(f"{ts:<21} {camera_id:<15} {name:<22} {similarity:<7.3f} {image_path or '-'}")
    log.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
