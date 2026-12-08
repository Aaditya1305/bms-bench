import struct
import unittest
import zlib
from datetime import datetime, timezone

from logmon import ble
from logmon.config import Config
from logmon.engine import Engine
from logmon.live import BridgeSession, LiveSession, open_port, session_type_for


def make_frame():
    frame = bytearray(ble.BINARY_FRAME_SIZE)
    frame[:4] = ble.BINARY_MAGIC
    struct.pack_into("<HHIIQQIQ", frame, 4, 232, 0xD, 0x1234, 9, 123456, 1700000000000, 7, 123400)
    struct.pack_into("<BBBBIiiIIi", frame, 44, 4, 2, 1, 0, 50, 10, 20, 99, 7, 8000)
    struct.pack_into("<BBHHH", frame, 72, 44, 6, 123, 250, 7500)
    struct.pack_into("<BbbbIII", frame, 80, 7, 5, -67, -2, 3, 4, 5)
    battery = (123400, 4012, -125, -120, 7550, 1500, 2000, 2100, 2050, 1980,
               2345, 4100, 1200, 0, 100, 2)
    struct.pack_into("<H", frame, 96, 0x23F)
    struct.pack_into("<QiiiIIIIIIiiHhII", frame, 98, *battery)
    struct.pack_into("<H", frame, 162, 0)
    struct.pack_into("<I", frame, 228, zlib.crc32(frame[:228]) & 0xFFFFFFFF)
    return bytes(frame)


class BinaryDecoderTest(unittest.TestCase):
    def test_direct_ble_uses_the_binary_bridge_session(self):
        self.assertIs(session_type_for("ble:AA:BB:CC:DD:EE:FF"), BridgeSession)
        self.assertIs(session_type_for("/dev/ttyACM0"), LiveSession)
        self.assertIs(session_type_for("/dev/ttyUSB0", bridge=True), BridgeSession)

    def test_binary_session_opens_ble_or_serial_through_shared_transport(self):
        engine = Engine(Config(), None)
        session = BridgeSession(Config(), engine, "ble:AA:BB:CC:DD:EE:FF")
        self.assertIs(session.opener, open_port)

    def test_fragmented_frame_decodes(self):
        frame = make_frame()
        decoder = ble.StreamDecoder()
        self.assertEqual(decoder.feed(b"noise" + frame[:31]), [])
        packets = decoder.feed(frame[31:])
        self.assertEqual(len(packets), 1)
        packet = packets[0]
        self.assertEqual(packet["boot_id"], 0x1234)
        self.assertEqual(packet["modem_rssi"], -67)
        self.assertEqual(packet["bat1"]["vcell_mv"], 4012)
        self.assertEqual(packet["bat1"]["soc_x100"], 7550)
        self.assertEqual(packet["bat2"]["available"], 0)
        self.assertEqual(packet["_frame"], frame)

    def test_engine_publishes_sample_and_health(self):
        packet = ble.StreamDecoder().feed(make_frame())[0]
        engine = Engine(Config(), None)
        engine.feed_bridge_frame(packet, 12.5, datetime.now(timezone.utc))
        sample = engine.samples[-1]
        self.assertEqual(sample["b1_vcell_mv"], 4012)
        self.assertEqual(sample["b1_soc_pct"], 75.5)
        self.assertEqual(sample["b1_temp_c"], 23.45)
        self.assertIsNone(sample["b2_vcell_mv"])
        self.assertEqual(engine.last_health["rssi"], -67)
        self.assertEqual(engine.counts["committed"], 1)
        self.assertEqual(engine.counts["bridge_frames"], 1)

        # Repeated live packets may carry the same most-recent battery sample.
        engine.feed_bridge_frame(packet, 13.5, datetime.now(timezone.utc))
        self.assertEqual(engine.counts["committed"], 1)
        self.assertEqual(engine.counts["bridge_frames"], 2)

    def test_bad_crc_resynchronizes(self):
        bad = bytearray(make_frame())
        bad[100] ^= 0x80
        decoder = ble.StreamDecoder()
        packets = decoder.feed(bytes(bad) + make_frame())
        self.assertEqual(len(packets), 1)
        self.assertEqual(decoder.bad_crc, 1)

    def test_damaged_callback_has_crc_payload(self):
        damaged = []
        bad = bytearray(make_frame())
        bad[100] ^= 0x80
        decoder = ble.StreamDecoder(damaged.append)
        decoder.feed(bytes(bad))
        self.assertEqual(len(damaged), 1)
        self.assertEqual(damaged[0]["status"], "crc_bad")
        self.assertEqual(damaged[0]["frame"], bytes(bad))

    def test_partial_frame_reported_only_when_finished(self):
        damaged = []
        decoder = ble.StreamDecoder(damaged.append)
        decoder.feed(make_frame()[:80])
        self.assertEqual(damaged, [])
        decoder.finish()
        self.assertEqual(damaged[0]["status"], "truncated")
        self.assertEqual(len(damaged[0]["frame"]), 80)

    def test_bridge_session_queues_only_every_tenth_bad_payload(self):
        bad = bytearray(make_frame())
        bad[100] ^= 0x80
        engine = Engine(Config(), None)
        session = BridgeSession(Config(), engine, "unused")
        for _ in range(9):
            session.decoder.feed(bytes(bad))
        self.assertTrue(session.q.empty())
        session.decoder.feed(bytes(bad))
        event, _mono, _wall = session.q.get_nowait()
        self.assertEqual(event["bad_index"], 10)
        self.assertEqual(event["frame"], bytes(bad))
        self.assertEqual(engine.counts["bridge_bad_frames"], 10)


if __name__ == "__main__":
    unittest.main()
