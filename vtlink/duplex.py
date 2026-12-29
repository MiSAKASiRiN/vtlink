"""DP27/UP27 test vectors and offline accounting. No device I/O."""
import struct

from .business import business_frame
from .protocol import DumlParser, vt13_custom

START = 0xFFFFFFFF
DOWN_COUNT = 2250
UP_COUNT = 1700
WINDOW = range(100, 1600)


def _payload(run, index):
    """Alternate 60 raw bytes and SM with 50 user bytes. START is raw."""
    if not (0 < run <= 0xFFFFFFFF and (index == START or 0 <= index < DOWN_COUNT)):
        raise ValueError("invalid run or downlink index")
    sm = index != START and index % 2
    data = struct.pack("<4sII", b"DP27", run, index)
    data += bytes((index * 13 + j * 17 + run) & 255 for j in range(12, 50 if sm else 60))
    if sm:
        data = struct.pack("<2sBBBBI", b"SM", 1, 0x74, 0x43, 50, index) + data
    return data


def downlink(run, index, timestamp_ms):
    """Build a DUML test packet, including A5 sequence rollover."""
    return vt13_custom(_payload(run, index), a5_sequence=index & 255, transport_sequence=index & 65535,
                       timestamp_ms=timestamp_ms & 65535)


def check_downlink(frame):
    """Check a parsed VT03 A5 tuple and return (run, index) or None."""
    command, data, sequence, _ = frame
    if command != 0x0311 or len(data) != 60:
        return None
    offset = 10 if data.startswith(b"SM") else 0
    tag, run, index = struct.unpack_from("<4sII", data, offset)
    if tag != b"DP27" or not run or (index >= DOWN_COUNT and index != START):
        return None
    if sequence != (index & 255) or data != _payload(run, index):
        return None
    return run, index


def uplink(run, index, tick_ms):
    """Return a full reference A5 frame for a dedicated VT03 bench peer."""
    if not (0 < run <= 0xFFFFFFFF and 0 <= index < UP_COUNT):
        raise ValueError("invalid run or uplink index")
    data = struct.pack("<4sIII", b"UP27", run, index, tick_ms)
    data += bytes((index * 29 + j * 31 + run) & 255 for j in range(16, 300))
    return business_frame(0x0310, data, index)


def report(capture, run, receipt=None):
    """Count distinct verified packets. A host write cannot prove peer delivery."""
    if not 0 < run <= 0xFFFFFFFF:
        raise ValueError("invalid run")
    parser = DumlParser()
    received = {}
    duplicates = invalid = 0
    for frame in parser.feed(capture):
        if (frame["sender"], frame["receiver"], frame["set"], frame["id"]) != (119, 170, 9, 98):
            continue
        p = frame["payload"]
        if p[:1] != b"\xa5" or p[7:11] != b"UP27":
            continue
        if len(p) != 309:
            invalid += 1
            continue
        session, index, tick = struct.unpack_from("<III", p, 11)
        if session != run:
            continue
        if index >= UP_COUNT or p != uplink(run, index, tick):
            invalid += 1
        elif index in received:
            duplicates += 1
        else:
            received[index] = tick
    missing = sorted(set(WINDOW) - received.keys())
    rate = None
    if len(received) >= 2:
        first, last = min(received), max(received)
        elapsed = (received[last] - received[first]) & 0xFFFFFFFF
        if elapsed:
            rate = 1000 * (last - first) / elapsed
    result = dict(run=run, uplink_window_expected=len(WINDOW),
                  uplink_window_received=len(WINDOW) - len(missing),
                  uplink_missing=missing, uplink_total=len(received),
                  source_hz=rate, duplicates=duplicates, invalid_test_frames=invalid,
                  invalid_duml_bytes=parser.invalid, trailing_bytes=len(parser.buffer),
                  downlink_received=None)
    if receipt is not None:
        if receipt["run"] != run:
            raise ValueError("receipt belongs to another run")
        indices = receipt["received"]
        if not isinstance(indices, list) or any(type(i) is not int or not 0 <= i < DOWN_COUNT for i in indices):
            raise ValueError("invalid receipt")
        unique = set(indices)
        result.update(downlink_received=len(unique), downlink_duplicates=len(indices) - len(unique),
                      downlink_missing=sorted(set(range(DOWN_COUNT)) - unique))
    return result
