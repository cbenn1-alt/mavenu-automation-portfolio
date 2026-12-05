"""Print a synthetic missed-call CSV for the loopback presenter walkthrough."""
import csv
import sys
from datetime import datetime, time, timedelta, timezone


def write_fixture(stream, *, now=None):
    now = datetime.now(timezone.utc) if now is None else now
    if now.utcoffset() is None:
        raise ValueError("fixture clock must include a time zone")
    day = now.astimezone(timezone.utc).date() - timedelta(days=1)
    while day.weekday() >= 5:
        day -= timedelta(days=1)

    writer = csv.writer(stream, lineterminator="\n")
    writer.writerow(("timestamp", "caller_id", "ring_count", "duration_seconds", "transcript"))
    for hour, minute, suffix, rings, transcript in (
        (21, 15, "0142", 9, "No heat in the house since last night"),
        (14, 5, "0199", 3, "Looking for a quote on a new furnace"),
        (9, 40, "0117", 11, ""),
    ):
        stamp = datetime.combine(day, time(hour, minute), timezone.utc)
        writer.writerow((stamp.isoformat(), "701555" + suffix, rings, 0, transcript))


if __name__ == "__main__":
    write_fixture(sys.stdout)
