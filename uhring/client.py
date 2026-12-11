"""Bluetooth connection to the ring (via bleak) and the incremental sync logic."""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass, field
from typing import Callable, Protocol

from . import protocol as p

log = logging.getLogger(__name__)


class Transport(Protocol):
    async def request(self, payload: bytes, opcode: int, *, until: Callable[[list[bytes]], bool] | None = None,
                      idle_timeout: float = 2.0) -> list[bytes]: ...


# --- Bluetooth -------------------------------------------------------------

async def scan(timeout: float = 15.0):
    """Return nearby Ultrahuman rings as (BLEDevice, rssi) pairs."""
    from bleak import BleakScanner

    found = await BleakScanner.discover(timeout=timeout, return_adv=True)
    rings = [(d, adv.rssi) for d, adv in found.values() if (d.name or adv.local_name or "").startswith(p.NAME_PREFIX)]
    return sorted(rings, key=lambda x: -x[1])


class RingConnection:
    """Async context manager wrapping a bleak connection to one ring."""

    def __init__(self, address: str | None = None, scan_timeout: float = 15.0, attempts: int = 5):
        self.address = address
        self.scan_timeout = scan_timeout
        self.attempts = attempts
        self.client = None
        self._queue: asyncio.Queue[bytes] = asyncio.Queue()

    async def __aenter__(self) -> "RingConnection":
        from bleak import BleakClient, BleakScanner

        last_error: Exception | None = None
        for attempt in range(1, self.attempts + 1):
            try:
                if self.address:
                    device = await BleakScanner.find_device_by_address(self.address, timeout=self.scan_timeout)
                else:
                    rings = await scan(self.scan_timeout)
                    device = rings[0][0] if rings else None
                if device is None:
                    raise LookupError("ring not seen in scan")
                log.info("Connecting to %s (%s), attempt %d", device.name, device.address, attempt)
                self.client = BleakClient(device, timeout=20.0)
                await self.client.connect()
                await self.client.start_notify(p.COMMAND_NOTIFY_CHAR, self._on_notify)
                return self
            except Exception as e:  # noqa: BLE001 - retry any scan/connect failure
                last_error = e
                print(f"  attempt {attempt}/{self.attempts} failed: {type(e).__name__}: {e}", flush=True)
                if self.client is not None:
                    try:
                        await self.client.disconnect()
                    except Exception:  # noqa: BLE001
                        pass
                    self.client = None
                await asyncio.sleep(3)
        raise RuntimeError(
            "Could not connect to an Ultrahuman ring. Put it on its charger right next to the Mac (it advertises "
            "constantly while charging) and make sure your phone's Bluetooth is off."
        ) from last_error

    async def __aexit__(self, *exc) -> None:
        if self.client and self.client.is_connected:
            try:
                await self.client.stop_notify(p.COMMAND_NOTIFY_CHAR)
            finally:
                await self.client.disconnect()

    def _on_notify(self, _char, data: bytearray) -> None:
        self._queue.put_nowait(bytes(data))

    async def read_device_info(self) -> dict:
        info = {}
        for name, uuid in p.DEVICE_INFO_CHARS.items():
            try:
                info[name] = (await self.client.read_gatt_char(uuid)).decode(errors="replace").strip("\x00 ")
            except Exception as e:  # noqa: BLE001 - optional characteristic
                log.debug("could not read %s: %s", name, e)
        try:
            state = p.parse_device_state(bytes(await self.client.read_gatt_char(p.STATE_CHAR)))
            if state:
                info["battery"] = state.battery
                info["charging"] = state.charging
                info["state_raw"] = state.raw
        except Exception as e:  # noqa: BLE001
            log.debug("could not read device state: %s", e)
        return info

    async def request(self, payload: bytes, opcode: int, *, until=None, idle_timeout: float = 2.0) -> list[bytes]:
        if not payload or payload[0] not in p.READ_ONLY_OPCODES:
            raise p.ProtocolError("refusing to send a non-read-only command")
        while not self._queue.empty():
            self._queue.get_nowait()
        # The command characteristic only supports write-with-response on firmware
        # 02.01.76.03; a write-without-response is silently ignored.
        await self.client.write_gatt_char(p.COMMAND_WRITE_CHAR, payload, response=True)
        frames: list[bytes] = []
        while True:
            try:
                frame = await asyncio.wait_for(self._queue.get(), timeout=idle_timeout)
            except asyncio.TimeoutError:
                break
            log.debug("<- %s", frame.hex())
            if frame and frame[0] == opcode:
                frames.append(frame)
                if until and until(frames):
                    break
        return frames


async def probe(address: str | None = None, scan_timeout: float = 15.0, wait: float = 3.0) -> list[str]:
    """Read-only diagnosis for rings that don't answer commands.

    Lists every service/characteristic, subscribes to every notify/indicate
    characteristic, then sends the harmless 0x05 (get time) and 0x08 (latest
    index) both as write-without-response and write-with-response, logging
    anything that comes back on any characteristic.
    """
    from bleak import BleakClient, BleakScanner

    out: list[str] = []

    def say(s: str) -> None:
        out.append(s)
        print(s, flush=True)

    if address:
        device = await BleakScanner.find_device_by_address(address, timeout=scan_timeout)
    else:
        rings = await scan(scan_timeout)
        device = rings[0][0] if rings else None
    if device is None:
        raise RuntimeError("No Ultrahuman ring found (keep it right next to the Mac, phone Bluetooth off).")
    say(f"device {device.name} {device.address}")
    async with BleakClient(device) as c:
        say(f"mtu {getattr(c, 'mtu_size', '?')}")
        notifiable = []
        for svc in c.services:
            say(f"service {svc.uuid} ({svc.description})")
            for ch in svc.characteristics:
                line = f"  char {ch.uuid} [{','.join(ch.properties)}] handle={ch.handle}"
                if "read" in ch.properties:
                    try:
                        line += f" value={bytes(await c.read_gatt_char(ch)).hex()}"
                    except Exception as e:  # noqa: BLE001
                        line += f" read-error={type(e).__name__}: {e}"
                say(line)
                if {"notify", "indicate"} & set(ch.properties):
                    notifiable.append(ch)

        def handler(ch):
            return lambda _c, data: say(f"  <- {ch.uuid}: {bytes(data).hex()}")

        for ch in notifiable:
            try:
                await c.start_notify(ch, handler(ch))
                say(f"subscribed {ch.uuid}")
            except Exception as e:  # noqa: BLE001
                say(f"subscribe-error {ch.uuid}: {type(e).__name__}: {e}")

        await asyncio.sleep(wait)  # anything unsolicited?
        for opcode in (p.OP_GET_TIME, p.OP_GET_LATEST_INDEX):
            for with_response in (False, True):
                payload = p.build_request(opcode)
                say(f"-> {payload.hex()} response={with_response}")
                try:
                    await c.write_gatt_char(p.COMMAND_WRITE_CHAR, payload, response=with_response)
                except Exception as e:  # noqa: BLE001
                    say(f"  write-error {type(e).__name__}: {e}")
                await asyncio.sleep(wait)
    say("done")
    return out


# --- Sync logic (transport-agnostic, unit-tested with a fake ring) ---------

@dataclass
class SyncResult:
    earliest: int | None = None
    latest: int | None = None
    start: int | None = None
    records: list[p.Record] = field(default_factory=list)
    bad_frames: list[bytes] = field(default_factory=list)
    ring_time: int | None = None
    reset_detected: bool = False


async def get_index(t: Transport, opcode: int) -> int | None:
    frames = await t.request(bytes([opcode]), opcode, until=lambda f: True)
    if not frames:
        raise RuntimeError(f"No reply to command 0x{opcode:02x}")
    r = p.parse_index_response(frames[0], opcode)
    return r.value if r.result == p.RESULT_OK else None


async def sync(t: Transport, last_index: int | None, *, max_requests: int = 5000,
               progress: Callable[[int, int], None] | None = None) -> SyncResult:
    res = SyncResult()
    frames = await t.request(bytes([p.OP_GET_TIME]), p.OP_GET_TIME, until=lambda f: True)
    if frames:
        res.ring_time = p.parse_time_response(frames[0]).value

    res.earliest = await get_index(t, p.OP_GET_EARLIEST_INDEX)
    res.latest = await get_index(t, p.OP_GET_LATEST_INDEX)
    if res.earliest is None or res.latest is None:
        return res  # ring has no data

    if last_index is not None and last_index > res.latest:
        # Index went backwards: the ring was reset and renumbered its records.
        res.reset_detected = True
        last_index = None
    start = res.earliest if last_index is None else max(res.earliest, last_index + 1)
    res.start = start
    if start > res.latest:
        return res

    seen: set[int] = set()
    cursor = start
    for _ in range(max_requests):
        if cursor > res.latest:
            break
        target = res.latest

        def done(fs, target=target):
            for f in fs[-1:]:
                try:
                    r = p.parse_recordings_response(f)
                except p.ProtocolError:
                    return False
                if r.result != p.RESULT_OK or any(rec.index >= target for rec in r.records):
                    return True
            return False

        frames = await t.request(p.get_recordings_request(cursor), p.OP_GET_RECORDINGS, until=done)
        got_new = False
        stop = False
        for f in frames:
            try:
                r = p.parse_recordings_response(f)
            except p.ProtocolError as e:
                log.warning("%s", e)
                res.bad_frames.append(f)
                continue
            if r.result != p.RESULT_OK:
                stop = True
                continue
            for rec in r.records:
                if rec.index not in seen:
                    seen.add(rec.index)
                    res.records.append(rec)
                    got_new = True
        if progress:
            progress(len(res.records), res.latest - start + 1)
        if stop or not got_new:
            break
        cursor = max(seen) + 1
    res.records.sort(key=lambda r: (r.ts, r.index))
    return res


def describe(info: dict) -> str:
    return json.dumps(info, sort_keys=True)
