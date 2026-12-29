import struct
import unittest

from vtlink import (DumlParser, UplinkDecoder, decode_aa_type0, vt13_custom,
                    vt13_monitor, vt13_version_query, vt13_version_reply)
from vtlink.duplex import START, check_downlink, downlink, report, uplink
from vtlink.protocol import A5Parser, duml


def frame(cmd, data, command_set=9, **kwargs):
    raw = duml(cmd, data, command_set=command_set, sender=0x77, receiver=0xaa, **kwargs)
    return DumlParser().feed(raw)[0]


class VT13Tests(unittest.TestCase):
    def test_60_wire(self):
        packet = vt13_custom(bytearray(range(60)), a5_sequence=254,
                             transport_sequence=0x1234, timestamp_ms=0x5678)
        self.assertEqual(packet, bytes.fromhex(
            '555d0444aa770000400963aa49006d02a53c00fecd1103000102030405060708090a0b0c0d0e0f'
            '101112131415161718191a1b1c1d1e1f202122232425262728292a2b2c2d2e2f303132333435'
            '363738393a3b3fac785634120735f80c'))
        outer, = DumlParser().feed(packet)
        messages, kind = UplinkDecoder().feed(outer['payload'])
        self.assertEqual(kind, 'type2')
        self.assertEqual(messages[0]['command_id'], 0x0311)
        self.assertEqual(bytes.fromhex(messages[0]['payload_hex']), bytes(range(60)))

    def test_300_fragmented(self):
        packet = uplink(3, 256, 5000)
        inner = UplinkDecoder()
        self.assertEqual(inner.feed_a5(packet[:256]), [])
        msg, = inner.feed_a5(packet[256:])
        self.assertEqual((msg['command_id'], msg['payload_bytes'], msg['sequence']), (0x310, 300, 0))

    def test_aa0(self):
        data = bytes.fromhex('aa15001a005a000102030405060708090a0b0c0d0e0f101112131b25')
        self.assertEqual(decode_aa_type0(data), data[5:-2])
        for i in range(len(data)):
            bad = bytearray(data)
            bad[i] ^= 1
            with self.assertRaises(ValueError):
                decode_aa_type0(bad)
        for bad in (b'', data[:-1], data + data, b'\xaa\x00\x00\x00\x02\x00\x00'):
            with self.assertRaises(ValueError):
                decode_aa_type0(bad)

    def test_monitor_layouts(self):
        for n in (5, 6):
            record = frame(0xf6, struct.pack('<' + 'H' * n, *range(n)), 0x3f)
            values = vt13_monitor(record)
            self.assertEqual(values['0310'], 2)
            self.assertEqual(values['rc'], n-2)
            self.assertEqual(values.get('0311'), 3 if n == 6 else None)
            record['receiver'] = 1
            self.assertIsNone(vt13_monitor(record))
        self.assertIsNone(vt13_monitor(frame(0xf6, bytes(11), 0x3f)))

    def test_version_match(self):
        for module, addr in [('vt03', 9), ('vt13', 14)]:
            q, = DumlParser().feed(vt13_version_query(module, 32768))
            self.assertEqual((q['set'], q['id'], q['receiver'], q['payload']), (0, 1, addr, b''))
            body = struct.pack('<2x16sII4x', b'test', 0x01020304, 0x5f001029)
            wire = duml(1, body, 0xaa, 32768, 0, addr, 0x90)
            response, = DumlParser().feed(wire)
            self.assertEqual(vt13_version_reply(response, module, 32768)['application'], '95.00.16.41')
            self.assertIsNone(vt13_version_reply(response, module, 123))
            response['payload'] = body[:-1]
            with self.assertRaises(ValueError):
                vt13_version_reply(response, module, 32768)
        with self.assertRaises(ValueError):
            vt13_version_query('other')

    def test_duplex_frames(self):
        for index in [START, 0, 1, 255, 256, 2249]:
            packet, = DumlParser().feed(downlink(42, index, 5))
            a5, = A5Parser().feed(packet['payload'][5:-6])
            self.assertEqual(check_downlink(a5), (42, index))
            cmd, data, seq, raw = a5
            self.assertIsNone(check_downlink((cmd, data[:-1]+bytes([data[-1]^1]), seq, raw)))

    def test_duplex_accounting(self):
        def wrap(i, run=3):
            return frame(0x62, uplink(run, i, i * 20))['raw']
        bad = bytearray(uplink(3, 104, 2000))
        bad[-1] ^= 1
        sample = wrap(99) + wrap(100)*2 + wrap(101, 4) + wrap(102) + frame(0x62, bad)['raw']
        result = report(sample, 3)
        self.assertIsNone(result['downlink_received'])
        self.assertEqual(result['uplink_window_received'], 2)
        self.assertEqual(result['source_hz'], 50)
        self.assertEqual(result['invalid_test_frames'], 1)
        self.assertEqual(result['duplicates'], 1)
        result = report(sample, 3, dict(run=3, received=[2, 2, 0]))
        self.assertEqual(result['downlink_received'], 2)
        self.assertEqual(result['downlink_duplicates'], 1)
        with self.assertRaises(ValueError):
            report(sample, 3, dict(run=4, received=[]))
