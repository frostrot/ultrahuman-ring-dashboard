import struct
from uhring import client, protocol as p
from uhring.store import Store
from tests.test_protocol import make_record, frame


class FakeRing:
    """Simulates the ring: returns up to 7 records per frame, up to `burst` frames per request."""

    def __init__(self, earliest, latest, burst=3):
        self.earliest, self.latest, self.burst = earliest, latest, burst
        self.sent = []

    async def request(self, payload, opcode, *, until=None, idle_timeout=2.0):
        self.sent.append(payload)
        assert payload[0] in p.READ_ONLY_OPCODES
        if opcode == p.OP_GET_TIME:
            return [bytes([5, 0, 1]) + struct.pack("<I", 1765400000) + b"\0\0"]
        if opcode in (p.OP_GET_EARLIEST_INDEX, p.OP_GET_LATEST_INDEX):
            v = self.earliest if opcode == p.OP_GET_EARLIEST_INDEX else self.latest
            return [bytes([opcode, 0, 1]) + struct.pack("<H", v) + b"\0\0"]
        start = struct.unpack_from("<H", payload, 1)[0]
        if start > self.latest:
            return [bytes([4, 0xEE, 0, 0, 0])]
        frames = []
        i = start
        while i <= self.latest and len(frames) < self.burst:
            recs = [make_record(j, 1_700_000_000 + j * 300) for j in range(i, min(i + 7, self.latest + 1))]
            frames.append(frame(recs))
            i += len(recs)
            if until and until(frames):
                break
        return frames


async def test_full_sync_gets_everything():
    ring = FakeRing(452, 1651)
    res = await client.sync(ring, None)
    assert [r.index for r in res.records] == list(range(452, 1652))


async def test_incremental_sync_only_new():
    ring = FakeRing(452, 1651)
    res = await client.sync(ring, 1600)
    assert res.start == 1601 and len(res.records) == 51


async def test_up_to_date_sends_no_record_request():
    ring = FakeRing(452, 1651)
    res = await client.sync(ring, 1651)
    assert res.records == [] and all(s[0] != p.OP_GET_RECORDINGS for s in ring.sent)


async def test_reset_detected():
    ring = FakeRing(1, 40)
    res = await client.sync(ring, 1651)
    assert res.reset_detected and len(res.records) == 40


async def test_store_roundtrip_dedupes(tmp_path):
    ring = FakeRing(1, 20)
    res = await client.sync(ring, None)
    s = Store(tmp_path / "r.db")
    assert s.save_records("SN1", res.records) == 20
    assert s.save_records("SN1", res.records) == 0
    s.set_sync_state("SN1", 20, "{}")
    assert s.last_index("SN1") == 20
