"""Ultrahuman Air Bluetooth protocol: constants, request builders and response parsers.

Pure functions only (no Bluetooth here), so everything is unit-testable.

Source: Gadgetbridge's protocol notes for the Ultrahuman Air (firmware 02.00.07.46),
https://gadgetbridge.org/internals/specifics/ultrahuman-protocol/
"""

from __future__ import annotations

import struct
from dataclasses import dataclass, asdict
from datetime import datetime, timezone

# --- UUIDs -----------------------------------------------------------------

_BASE = "-f706-58a0-95b2-1fb9261e4dc7"
STATE_SERVICE = "86f61000" + _BASE
STATE_CHAR = "86f61001" + _BASE
COMMAND_SERVICE = "86f65000" + _BASE
COMMAND_WRITE_CHAR = "86f65001" + _BASE
COMMAND_NOTIFY_CHAR = "86f65002" + _BASE

DEVICE_INFO_CHARS = {
    "model": "00002a24-0000-1000-8000-00805f9b34fb",
    "serial": "00002a25-0000-1000-8000-00805f9b34fb",
    "firmware": "00002a26-0000-1000-8000-00805f9b34fb",
    "hardware": "00002a27-0000-1000-8000-00805f9b34fb",
    "manufacturer": "00002a29-0000-1000-8000-00805f9b34fb",
}

NAME_PREFIX = "UH_"

# --- Opcodes ---------------------------------------------------------------

OP_GET_RECORDINGS = 0x04
OP_GET_TIME = 0x05
OP_GET_EARLIEST_INDEX = 0x07
OP_GET_LATEST_INDEX = 0x08

# Opcodes this tool is allowed to send. Everything here only READS from the ring.
# Deliberately excluded:
#   0x02 set time      (changes ring state)
#   0x70 airplane mode (turns Bluetooth off until the ring is charged)
#   0x98 reset         (ERASES all stored data)
#   0xD1/0xD2          (toggle power saving / SpO2 sensing)
READ_ONLY_OPCODES = frozenset(
    {OP_GET_RECORDINGS, OP_GET_TIME, OP_GET_EARLIEST_INDEX, OP_GET_LATEST_INDEX}
)

RESULT_OK = 0x00
RESULT_NO_DATA = 0xEE
RESULT_FAILURE = 0xFF

RECORD_SIZE = 32

MEASUREMENT_TYPES = {1: "normal", 5: "exercise", 6: "breathing", 100: "not_on_finger"}


class ProtocolError(Exception):
    pass


# --- Requests --------------------------------------------------------------

def build_request(opcode: int, payload: bytes = b"") -> bytes:
    if opcode not in READ_ONLY_OPCODES:
        raise ProtocolError(f"Refusing to send opcode 0x{opcode:02x}: not in the read-only allowlist")
    return bytes([opcode]) + payload


def get_recordings_request(start_index: int) -> bytes:
    if not 0 <= start_index <= 0xFFFF:
        raise ProtocolError(f"start index out of range: {start_index}")
    return build_request(OP_GET_RECORDINGS, struct.pack("<H", start_index))


# --- Simple responses ------------------------------------------------------

@dataclass
class SimpleResponse:
    opcode: int
    result: int
    details: int
    value: int


def parse_index_response(data: bytes, expected_opcode: int) -> SimpleResponse:
    """0x07 / 0x08: opcode, result, details, uint16 index, 2-byte checksum."""
    if len(data) < 5 or data[0] != expected_opcode:
        raise ProtocolError(f"unexpected index response: {data.hex()}")
    return SimpleResponse(data[0], data[1], data[2], struct.unpack_from("<H", data, 3)[0])


def parse_time_response(data: bytes) -> SimpleResponse:
    """0x05: opcode, result, details, uint32 unix seconds, 2-byte checksum."""
    if len(data) < 7 or data[0] != OP_GET_TIME:
        raise ProtocolError(f"unexpected time response: {data.hex()}")
    return SimpleResponse(data[0], data[1], data[2], struct.unpack_from("<I", data, 3)[0])


@dataclass
class DeviceState:
    battery: int
    charging: bool
    device_temp_c: int
    raw: str


def parse_device_state(data: bytes) -> DeviceState | None:
    if len(data) < 7 or not any(data):
        return None  # all zeroes = state unknown
    # Byte 5 is the charging flag; the doc lists distinct values but treating
    # non-zero as charging is the safe reading until verified on a real ring.
    return DeviceState(battery=data[0], charging=data[5] != 0, device_temp_c=data[6], raw=data.hex())


# --- Recordings ------------------------------------------------------------

@dataclass
class Record:
    index: int
    ts: int  # best timestamp (unix seconds UTC), see pick_timestamp
    ts_a: int
    ts_b: int
    ts_c: int
    hr: int | None
    hrv: int | None
    spo2: int | None
    measurement_type: int
    skin_temp_max: float | None
    skin_temp_min: float | None
    activity: int | None
    steps: int
    stress: int | None
    raw: str

    @property
    def time(self) -> datetime:
        return datetime.fromtimestamp(self.ts, tz=timezone.utc)

    def as_dict(self) -> dict:
        return asdict(self)


# Plausible range for a record timestamp: 2020-01-01 .. 2100-01-01
_TS_MIN, _TS_MAX = 1577836800, 4102444800


def pick_timestamp(ts_a: int, ts_b: int, ts_c: int) -> int:
    """On firmware 02.01.76.03 timestamp A is sometimes a small counter, not a
    unix time, while B and C are consistent. Prefer B, then C, then A."""
    for t in (ts_b, ts_c, ts_a):
        if _TS_MIN <= t < _TS_MAX:
            return t
    return ts_a


def _none_if_zero(v):
    return v if v else None


def parse_record(chunk: bytes) -> Record:
    if len(chunk) != RECORD_SIZE:
        raise ProtocolError(f"record must be {RECORD_SIZE} bytes, got {len(chunk)}")
    (ts_a, hr, hrv, spo2, mtype, ts_b, tmax, tmin, ts_c, activity, steps, stress, idx) = struct.unpack(
        "<IBBBBIffIHHHH", chunk
    )
    on_finger = mtype != 100
    return Record(
        index=idx,
        ts=pick_timestamp(ts_a, ts_b, ts_c),
        ts_a=ts_a,
        ts_b=ts_b,
        ts_c=ts_c,
        hr=_none_if_zero(hr),
        hrv=_none_if_zero(hrv),
        spo2=_none_if_zero(spo2),
        measurement_type=mtype,
        skin_temp_max=round(tmax, 3) if on_finger and tmax > 0 else None,
        skin_temp_min=round(tmin, 3) if on_finger and tmin > 0 else None,
        activity=_none_if_zero(activity),
        steps=steps,
        stress=_none_if_zero(stress),
        raw=chunk.hex(),
    )


@dataclass
class RecordingsResponse:
    result: int
    records: list[Record]
    header_len: int


def parse_recordings_response(data: bytes) -> RecordingsResponse:
    if len(data) < 3 or data[0] != OP_GET_RECORDINGS:
        raise ProtocolError(f"unexpected recordings response: {data.hex()}")
    result = data[1]
    if result != RESULT_OK:
        return RecordingsResponse(result, [], 0)

    layout = None
    for header_len in (3, 4):
        if len(data) <= header_len - 1:
            continue
        count = data[header_len - 1]
        body = header_len + count * RECORD_SIZE
        if len(data) in (body, body + 2):
            layout = (header_len, count)
            break
    if layout is None:
        raise ProtocolError(f"recordings frame length {len(data)} matches no known layout: {data[:8].hex()}…")
    header_len, count = layout
    records = [
        parse_record(data[header_len + i * RECORD_SIZE: header_len + (i + 1) * RECORD_SIZE]) for i in range(count)
    ]
    return RecordingsResponse(result, records, header_len)
