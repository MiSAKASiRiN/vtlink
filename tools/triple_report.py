"""Offline accounting for the fixed 30 s VT13 three-stream bench."""
import json
from pathlib import Path
import statistics
import struct
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from vtlink.duplex import DOWN_COUNT, UP_COUNT, WINDOW, report


def read_board(data, run):
    """Decode the aligned little-endian 16916-byte Bench record, never a live address."""
    if len(data) != 16916:
        raise ValueError("expected an aligned 16916-byte bench record")
    fields = ("id start rx duplicate bad late up fail retry first_tx last_tx last_rx sm raw "
              "sdk_rx sdk_drop sdk_tx sdk_busy sdk_error samples descriptors lastRx lastTx")
    board = dict(zip(fields.split(), struct.unpack_from("<23I", data)))
    if not run or board["id"] != run:
        raise ValueError("stale receipt or board reset")
    got = struct.unpack_from("<2250H", data, 92)
    received = [i for i, t in enumerate(got) if t]
    if board["rx"] != len(received) or board["rx"] != board["sm"] + board["raw"]:
        raise ValueError("inconsistent downlink counts")
    meta = "rows overflow neutral total gear_other last_ms tx_gap max_tx_gap"
    board.update(zip(meta.split(), struct.unpack_from("<8I", data, 4592)))
    if board["overflow"] or board["rows"] > 2400:
        raise ValueError("keyboard log overflow")
    if board["up"] != UP_COUNT or board["last_ms"] < 34000:
        raise ValueError("incomplete test: read the receipt after the guard interval")
    rows = [(struct.unpack_from("<H", data, 4624 + 2*j)[0],
             struct.unpack_from("<H", data, 9424 + 2*j)[0], data[14224+j])
            for j in range(board["rows"])]
    return board, received, rows


def keyboard_stats(rows, count):
    seen, matched = {}, set()
    reports = invalid = 0
    for ms, key, flags in rows:
        i = key - 32769
        if not 0 <= i < count:
            continue
        reports += 1
        seen.setdefault(i, ms)
        if flags & 120 == 120:
            matched.add(i)
        else:
            invalid += 1
    ticks = list(seen.values())
    gaps = [b-a for a, b in zip(ticks, ticks[1:])]
    tags = [-1, *sorted(seen), count]
    return dict(keyboard_sent=count, keyboard_reports=reports, keyboard_unique=len(seen),
                keyboard_complete=len(matched), keyboard_mismatches=invalid,
                keyboard_repeats=reports-len(seen), keyboard_hz=round(len(seen)/30, 3),
                max_skipped=max(b-a-1 for a, b in zip(tags, tags[1:])),
                median_interval_ms=statistics.median(gaps) if gaps else None,
                max_interval_ms=max(gaps, default=None),
                vt_hz=round(sum(2000 <= row[0] < 32000 for row in rows)/30, 3))


def summarize(prefix):
    """Read PREFIX.usb, PREFIX.json and the independent PREFIX.ram receipt."""
    def path(ext):
        return Path(str(prefix) + "." + ext)

    m = json.loads(path("json").read_text())
    if m["errors"]:
        raise ValueError("reader or decoder errors: " + str(m["errors"]))
    hz = m["hz"]
    w, keys = m["writes"], m.get("kw", m["writes"])
    if hz not in (60, 75) or len(keys) != hz*30 or len(w) != DOWN_COUNT:
        raise ValueError("incomplete host schedule")
    if any(b <= a for times in (w, keys) for a, b in zip(times, times[1:])):
        raise ValueError("non-monotonic host times")
    board, indices, rows = read_board(path("ram").read_bytes(), m["run"])
    stats = report(path("usb").read_bytes(), m["run"], dict(run=m["run"], received=indices))
    if stats["uplink_total"] == 0:
        raise ValueError("no matching UP27 frames")
    start = m["start"]
    video = sum(n for t, n in m["video"] if start <= t < start + 30_000_000_000)
    pics = [(n, size) for t, n, size in m.get("pics", []) if start <= t < start + 30_000_000_000]
    return dict(keyboard_target_hz=hz, **keyboard_stats(rows, len(keys)),
                host_keyboard_hz=round((len(keys)-1)*1e9/(keys[-1]-keys[0]), 3),
                host_keyboard_max_gap_ms=round(max(b-a for a, b in zip(keys, keys[1:]))/1e6, 3),
                host_downlink_hz=round((len(w)-1)*1e9/(w[-1]-w[0]), 3),
                uplink_sent=len(WINDOW), uplink_received=stats["uplink_window_received"],
                uplink_missing=stats["uplink_missing"], uplink_duplicates=stats["duplicates"],
                uplink_tx_gap_count=board["tx_gap"], invalid_duml_bytes=stats["invalid_duml_bytes"],
                invalid_test_frames=stats["invalid_test_frames"], downlink_sent=len(w),
                downlink_received=len(indices), downlink_missing=stats["downlink_missing"],
                downlink_duplicates=board["duplicate"], downlink_invalid=board["bad"],
                video_bytes=video, decoded_frames=sum(n for n, _ in pics),
                resolution=pics[0][1] if pics else None, neutral_tail=board["neutral"],
                gear_changes_from_disabled=board["gear_other"])
