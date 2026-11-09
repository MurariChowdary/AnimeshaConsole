"""Who has been in front of the camera recently.

    ./start.sh who        # last 5 minutes
    ./start.sh who 60     # last hour

Reads the event log only -- it does not touch the camera, so it answers for a
window that has already passed.
"""

from __future__ import annotations

import argparse
import sys
from collections import defaultdict
from datetime import datetime, timedelta

from .events import EventLog
from .pipeline import UNKNOWN
from .strangers import is_stranger_label


def main() -> int:
    parser = argparse.ArgumentParser(description="Who was seen in the last N minutes.")
    parser.add_argument("minutes", nargs="?", type=float, default=5, help="window in minutes (default 5)")
    parser.add_argument("--db", default="data/events.db")
    args = parser.parse_args()

    log = EventLog(args.db)
    rows = log.since(args.minutes)
    since = datetime.now() - timedelta(minutes=args.minutes)

    window = f"last {args.minutes:g} minute(s), since {since:%H:%M:%S}"
    if not rows:
        print(f"\nNobody seen in the {window}.")
        log.close()
        return 0

    # Every camera shares one stranger register, so Unknown-005 is the same
    # visitor whichever camera saw them -- group by name alone, or a customer
    # who walked from one camera to the next would be counted twice.
    people: dict[str, list[tuple]] = defaultdict(list)
    for ts, _camera, name, similarity, _image in rows:
        people[name].append((ts, similarity))

    # A generated id (Unknown-003) is a distinct person we cannot name, which
    # is different from both a named person and an unattributed "Unknown" row.
    named = sorted(
        (n for n in people if n != UNKNOWN and not is_stranger_label(n)),
        key=lambda n: people[n][-1][0],
        reverse=True,
    )
    distinct_strangers = sorted(
        (n for n in people if is_stranger_label(n)),
        key=lambda n: people[n][-1][0],
        reverse=True,
    )
    strangers = people.get(UNKNOWN, [])

    print(f"\nSeen in the {window}:\n")
    print(f"{'who':<32}{'sightings':>10}   {'first':<10}{'last':<10}{'best score':>10}")
    print("-" * 74)
    for name in named + distinct_strangers:
        seen = people[name]
        first, last = seen[0][0][11:19], seen[-1][0][11:19]
        print(f"{name:<32}{len(seen):>10}   {first:<10}{last:<10}{max(s for _, s in seen):>10.2f}")

    if strangers:
        first, last = strangers[0][0][11:19], strangers[-1][0][11:19]
        print(f"{'Unknown':<32}{len(strangers):>10}   {first:<10}{last:<10}{max(s for _, s in strangers):>10.2f}")

    print()
    parts = [f"{len(named)} named"]
    if distinct_strangers:
        parts.append(f"{len(distinct_strangers)} unnamed but distinct")
    if strangers:
        parts.append(f"{len(strangers)} unattributed sighting(s)")
    print(" · ".join(parts) + f"   =>  {len(named) + len(distinct_strangers)} distinct people seen")

    if distinct_strangers:
        print("\nUnknown-NNN is one specific person the camera can tell apart but")
        print("cannot name. Put names to them: ./start.sh review")
    if strangers:
        # Rows logged before stranger ids existed, or with --no-stranger-ids.
        print("\nPlain 'Unknown' rows predate stranger ids -- those could be")
        print("one person seen repeatedly or several different people.")
    log.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
