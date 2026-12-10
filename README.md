# Ultrahuman ring dashboard

Read an **Ultrahuman Air** ring directly over Bluetooth from a Mac, with no Ultrahuman app or cloud involved, and keep every record in a local SQLite database. A dashboard and derived insights come next.

The protocol comes from [Gadgetbridge's Ultrahuman notes](https://gadgetbridge.org/internals/specifics/ultrahuman-protocol/) (verified there on firmware 02.00.07.46).

## What the ring gives us

About every 5 minutes (every ~2 s in workout mode) the ring stores a record with:
heart rate, HRV, SpO2, max/min skin temperature, steps, activity level (1–150), stress (1–255) and a measurement type (normal, exercise, breathing, not on finger). There are no sleep stages; we derive our own.

## Safety

The tool only sends **read** commands (`0x04` get records, `0x05` get time, `0x07`/`0x08` earliest/latest index). It refuses everything else in code, including `0x98` (reset: erases all data on the ring) and `0x70` (airplane mode: Bluetooth stays off until you charge the ring). Every record's original 32 bytes are stored too, so we can re-decode later if a field turns out to mean something different.

## Setup (macOS)

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -e '.[dev]'
```

The first Bluetooth command will make macOS ask whether Terminal (or your editor) may use Bluetooth. Allow it in **System Settings → Privacy & Security → Bluetooth**.

The ring most likely accepts one connection at a time, so **turn your phone's Bluetooth off** (or force-quit the Ultrahuman app) while syncing.

## Use

```bash
uhring scan            # list nearby rings
uhring info            # model, serial, firmware, battery
uhring sync            # fetch new records into ~/.uhring/ring.db
uhring sync --full     # refetch everything the ring still holds
uhring stats           # daily summary
uhring export out.csv  # all records as CSV
uhring -v sync         # print raw Bluetooth traffic (useful for debugging)
```

Syncs are incremental: the last fetched record index is remembered per ring. If the ring's numbering goes backwards (after a reset), the tool notices and fetches everything again.

## Tests

```bash
pytest
```

The tests cover the documented byte examples and run a full sync against a simulated ring.

## Roadmap

1. Ring reader (this)
2. Research and pick derived insights
3. Local dashboard
4. Scheduled syncs and daily tagging
