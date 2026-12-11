"""Command line: uhring scan | info | sync | export | stats"""

from __future__ import annotations

import argparse
import asyncio
import csv
import json
import logging
import sys
from datetime import datetime, timezone

from . import client
from .store import DEFAULT_DB, Store


def _fmt(ts):
    return datetime.fromtimestamp(ts, tz=timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M") if ts else "-"


async def cmd_scan(args):
    rings = await client.scan(args.timeout)
    if not rings:
        print("No Ultrahuman rings found.")
        return 1
    for d, rssi in rings:
        print(f"{d.name}\t{d.address}\tRSSI {rssi}")
    return 0


async def cmd_info(args):
    async with client.RingConnection(args.address) as ring:
        info = await ring.read_device_info()
        print(json.dumps(info, indent=2))
    return 0


async def cmd_probe(args):
    lines = await client.probe(args.address)
    if args.out:
        with open(args.out, "w") as f:
            f.write("\n".join(lines) + "\n")
        print(f"Wrote {args.out}")
    return 0


async def cmd_sync(args):
    store = Store(args.db)
    async with client.RingConnection(args.address) as ring:
        info = await ring.read_device_info()
        serial = info.get("serial") or ring.client.address
        print(f"Connected: {info.get('model', '?')} serial {serial}, firmware {info.get('firmware', '?')}, "
              f"battery {info.get('battery', '?')}%")
        last = None if args.full else store.last_index(serial)

        def progress(n, total):
            print(f"\r  fetched {n}/{total} records", end="", flush=True)

        res = await client.sync(ring, last, progress=progress)
        print()
    for f in res.bad_frames:
        store.save_raw_frame(serial, f, "unparsed recordings frame")
    if res.reset_detected:
        print("Note: the ring's record numbering went backwards (it was reset). Fetched everything it holds.")
    if res.ring_time:
        print(f"Ring clock: {_fmt(res.ring_time)} (your Mac: {datetime.now().strftime('%Y-%m-%d %H:%M')})")
    if res.latest is None:
        print("The ring reports no stored records.")
        return 0
    added = store.save_records(serial, res.records)
    newest = max((r.index for r in res.records), default=last)
    store.set_sync_state(serial, newest if newest is not None else last, client.describe(info))
    lo, hi = store.time_range()
    print(f"Ring holds indexes {res.earliest}..{res.latest}. Saved {added} new records "
          f"({len(res.bad_frames)} frames could not be decoded and were kept raw).")
    print(f"Database {store.path}: {store.count()} records, {_fmt(lo)} to {_fmt(hi)}")
    store.close()
    return 0


def cmd_export(args):
    store = Store(args.db)
    cur = store.db.execute("SELECT * FROM records ORDER BY ts")
    cols = [c[0] for c in cur.description]
    out = open(args.out, "w", newline="") if args.out != "-" else sys.stdout
    w = csv.writer(out)
    w.writerow(cols + ["local_time"])
    for row in cur:
        w.writerow(list(row) + [_fmt(row[cols.index("ts")])])
    if out is not sys.stdout:
        out.close()
        print(f"Wrote {args.out}")
    return 0


def cmd_stats(args):
    store = Store(args.db)
    q = store.db.execute(
        "SELECT date(ts, 'unixepoch', 'localtime') d, COUNT(*), MIN(hr), ROUND(AVG(hr)), ROUND(AVG(hrv)), "
        "ROUND(AVG(spo2)), ROUND(AVG(skin_temp_max), 2), SUM(steps) FROM records "
        "WHERE measurement_type != 100 GROUP BY d ORDER BY d DESC LIMIT ?",
        (args.days,),
    )
    print("date        records  minHR  avgHR  avgHRV  SpO2  skinT  steps")
    for d, n, mn, hr, hrv, spo2, t, steps in q:
        print(f"{d}  {n:7}  {mn or '-':>5}  {hr or '-':>5}  {hrv or '-':>6}  {spo2 or '-':>4}  {t or '-':>5}  {steps or 0:>5}")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(prog="uhring", description="Read your Ultrahuman Air ring directly over Bluetooth.")
    ap.add_argument("-v", "--verbose", action="store_true", help="log raw Bluetooth traffic")
    ap.add_argument("--db", default=str(DEFAULT_DB), help=f"SQLite file (default {DEFAULT_DB})")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("scan", help="list nearby rings")
    s.add_argument("--timeout", type=float, default=8.0)
    for name in ("info", "sync"):
        s = sub.add_parser(name, help={"info": "show model, firmware, battery", "sync": "fetch new records"}[name])
        s.add_argument("--address", help="ring address/UUID from 'uhring scan' (default: nearest ring)")
        if name == "sync":
            s.add_argument("--full", action="store_true", help="refetch everything the ring holds")
    s = sub.add_parser("probe", help="read-only diagnosis: list services, try harmless commands, log replies")
    s.add_argument("--address")
    s.add_argument("--out", help="also save the log to this file")
    s = sub.add_parser("export", help="export records to CSV")
    s.add_argument("out", nargs="?", default="-")
    s = sub.add_parser("stats", help="daily summary of stored records")
    s.add_argument("--days", type=int, default=14)
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.WARNING, format="%(levelname)s %(message)s")
    if args.verbose:
        logging.getLogger("bleak").setLevel(logging.INFO)
    if args.cmd in ("scan", "info", "sync", "probe"):
        return asyncio.run({"scan": cmd_scan, "info": cmd_info, "sync": cmd_sync, "probe": cmd_probe}[args.cmd](args))
    return {"export": cmd_export, "stats": cmd_stats}[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
