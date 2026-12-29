import json
from pathlib import Path
import struct
import tempfile
import unittest

from tools.triple_report import keyboard_stats, read_board, summarize
from tools.vt13_triple import keyboard, ready_frame, schedule
from vtlink import DumlParser
from vtlink.duplex import uplink
from vtlink.protocol import duml


def receipt():
    raw = bytearray(16916)
    struct.pack_into("<I", raw, 0, 7)
    struct.pack_into("<I", raw, 24, 1700)
    struct.pack_into("<I", raw, 4612, 36000)
    return raw


class TripleTests(unittest.TestCase):
    def test_marker_and_release(self):
        left, right = DumlParser().feed(keyboard(15))
        self.assertEqual((left["receiver"], right["receiver"]), (6, 14))
        self.assertEqual(left["payload"], right["payload"])
        self.assertEqual(left["payload"][7], 16)
        self.assertEqual(left["payload"][8], 16)
        self.assertEqual(left["payload"][11], 128)
        self.assertTrue(all(f["payload"] == bytes(13) for f in DumlParser().feed(keyboard())))

    def test_schedule(self):
        batch = schedule(7, 75, False)
        self.assertEqual(len(batch), 2250)
        self.assertEqual(len(batch[1][2]), 145)
        split = schedule(7, 60, True)
        self.assertEqual(len(split), 4050)
        self.assertEqual(split[1][:2], (5500000, "key"))
        self.assertLess(split[-1][0], 30_000_000_000)
        with self.assertRaises(ValueError):
            schedule(7, 60, False)

    def test_ready_requires_full_matching_frame(self):
        wire = duml(98, uplink(7, 85, 100), sender=119, receiver=170)
        f, = DumlParser().feed(wire)
        self.assertTrue(ready_frame(f, 7))
        self.assertFalse(ready_frame(f, 8))
        f["payload"] = f["payload"][:-1]
        self.assertFalse(ready_frame(f, 7))

    def test_receipt_bounds(self):
        raw = receipt()
        read_board(raw, 7)
        for off in (0, 8, 24, 4596, 4612):
            bad = raw.copy()
            struct.pack_into("<I", bad, off, 1)
            with self.assertRaises(ValueError):
                read_board(bad, 7)
        with self.assertRaises(ValueError):
            read_board(raw[:-1], 7)

    def test_distinct_keys(self):
        s = keyboard_stats([(2000, 32769, 120), (2015, 32769, 120),
                            (2030, 32771, 0), (2045, 0, 0)], 3)
        self.assertEqual((s["keyboard_unique"], s["keyboard_repeats"],
                          s["keyboard_complete"], s["max_skipped"]), (2, 1, 1, 1))
        self.assertEqual(s["max_interval_ms"], 30)

    def test_replay(self):
        with tempfile.TemporaryDirectory() as folder:
            p = Path(folder)/"run"
            p.with_suffix(".usb").write_bytes(duml(98, uplink(7, 100, 2000), sender=119, receiver=170))
            p.with_suffix(".ram").write_bytes(receipt())
            p.with_suffix(".json").write_text(json.dumps(dict(run=7, writes=list(range(2250)),
                video=[], start=0, hz=75, errors=[])))
            result = summarize(p)
            self.assertEqual(result["uplink_received"], 1)
            self.assertEqual(result["downlink_received"], 0)
            self.assertEqual(result["keyboard_unique"], 0)
