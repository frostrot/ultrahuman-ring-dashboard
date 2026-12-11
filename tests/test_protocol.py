import struct
import pytest
from uhring import protocol as p


def make_record(idx, ts, hr=60, hrv=45, spo2=97, mtype=1, tmax=34.5, tmin=34.1, act=10, steps=12, stress=30):
    return struct.pack("<IBBBBIffIHHHH", ts, hr, hrv, spo2, mtype, ts, tmax, tmin, ts, act, steps, stress, idx)


def frame(records, header4=False, checksum=True):
    head = bytes([0x04, 0x00]) + (b"\x01" if header4 else b"") + bytes([len(records)])
    return head + b"".join(records) + (b"\xab\xcd" if checksum else b"")


def test_documented_index_examples():
    assert p.parse_index_response(bytes.fromhex("070001c401bed7"), 0x07).value == 452
    assert p.parse_index_response(bytes.fromhex("0800017306c320"), 0x08).value == 1651


def test_documented_time_example():
    assert p.parse_time_response(bytes.fromhex("050001d8d2ac67a6e6")).value == 0x67ACD2D8


def test_get_recordings_request_matches_doc():
    assert p.get_recordings_request(1).hex() == "040100"


@pytest.mark.parametrize("op", [0x02, 0x70, 0x98, 0xD1, 0xD2])
def test_dangerous_opcodes_refused(op):
    with pytest.raises(p.ProtocolError):
        p.build_request(op)


def test_parse_record_fields():
    r = p.parse_record(make_record(1651, 1739379416, hr=0, steps=5))
    assert r.index == 1651 and r.ts == 1739379416
    assert r.hr is None and r.hrv == 45 and r.spo2 == 97 and r.steps == 5
    assert r.skin_temp_max == pytest.approx(34.5)


def test_not_on_finger_drops_temperature():
    r = p.parse_record(make_record(1, 100, mtype=100))
    assert r.skin_temp_max is None and r.skin_temp_min is None


@pytest.mark.parametrize("header4", [False, True])
@pytest.mark.parametrize("checksum", [False, True])
def test_parse_recordings_both_layouts(header4, checksum):
    recs = [make_record(i, 1000 + i * 300) for i in range(1, 8)]
    r = p.parse_recordings_response(frame(recs, header4, checksum))
    assert [x.index for x in r.records] == list(range(1, 8))


def test_no_data_and_garbage():
    assert p.parse_recordings_response(bytes([0x04, 0xEE, 0, 0, 0])).records == []
    with pytest.raises(p.ProtocolError):
        p.parse_recordings_response(bytes([0x04, 0x00, 0x02]) + b"\x00" * 10)


def test_device_state():
    s = p.parse_device_state(bytes([87, 0, 0, 0, 0, 1, 31]))
    assert s.battery == 87 and s.charging and s.device_temp_c == 31
    assert p.parse_device_state(bytes(7)) is None


# Captured from a real Ultrahuman Air, firmware 02.01.76.03 (Dec 2026): one 32-byte
# record from the cached value of the 86f65002 characteristic.
REAL_RECORD = bytes.fromhex(
    "51a01b6b5d60810251a01b6bf6280442f628044251a01b6b000000004701d328"
)
# Same capture, a record whose timestamp A is a small counter rather than unix time.
REAL_RECORD_COUNTER_TS = bytes.fromhex(
    "955e00003760810241a01b6bf6280442f628044241a01b6b000000004701cd28"
)


def test_real_firmware_record():
    r = p.parse_record(REAL_RECORD)
    assert r.index == 0x28D3 and r.ts == 0x6B1BA051
    assert r.hr == 0x5D and r.skin_temp_max == pytest.approx(33.04, abs=0.01)
    assert r.stress == 0x0147


def test_counter_timestamp_falls_back_to_b():
    r = p.parse_record(REAL_RECORD_COUNTER_TS)
    assert r.ts_a == 0x5E95 and r.ts == 0x6B1BA041
