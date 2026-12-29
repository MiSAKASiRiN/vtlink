"""VT13 Protocol CDC diagnostics. Replay is offline. Never opens Debug or video."""
import argparse
import json
import os
from pathlib import Path
import secrets
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from vtlink import A5Parser, DumlParser, vt13_version_query, vt13_version_reply
from vtlink.duplex import DOWN_COUNT, START, check_downlink, downlink, report, uplink, UP_COUNT


def versions(port):
    parser = DumlParser()
    result = {}
    for module in ("vt13", "vt03"):
        seq = secrets.randbelow(65536)
        write(port, vt13_version_query(module, seq))
        deadline = time.monotonic() + 1.5
        while module not in result and time.monotonic() < deadline:
            for frame in parser.feed(port.read(1 + port.in_waiting)):
                version = vt13_version_reply(frame, module, seq)
                if version is not None:
                    result[module] = version
    return result


def write(port, packet):
    if port.write(packet) != len(packet):
        raise OSError("short serial write")


def peer(port, path):
    """Standalone 921600 UART bench adapter. Respond only to a valid test trigger."""
    parser = A5Parser()
    run = None
    received = []
    sent = 0
    deadline = time.monotonic_ns() + 60_000_000_000
    with path.open("x") as output:
        while time.monotonic_ns() < deadline:
            for frame in parser.feed(port.read(1 + port.in_waiting)):
                packet = check_downlink(frame)
                if packet is None:
                    continue
                session, index = packet
                if index == START and run is None:
                    run = session
                    start = time.monotonic_ns()
                    deadline = start + 36_000_000_000
                if session == run and index != START:
                    received.append(index)
            now = time.monotonic_ns()
            if run is not None and sent < UP_COUNT and now >= start + sent * 20_000_000:
                write(port, uplink(run, sent, (now // 1_000_000) & 0xFFFFFFFF))
                sent += 1
        result = dict(run=run, received=received, uplink_writes=sent)
        json.dump(result, output)
    return dict(run=run, received=len(set(received)), uplink_writes=sent)


def capture(port, folder):
    folder.mkdir(parents=True, exist_ok=False)
    run = secrets.randbits(29) + 1
    print(f"DP27 run {run}", file=sys.stderr, flush=True)
    writes = []
    # Precompute before triggering the independent 34-second uplink.
    packets = [downlink(run, i, 2000 + i * 1000 // 75) for i in range(DOWN_COUNT)]
    start = time.monotonic_ns()
    with (folder / "rx.usb").open("wb") as out:
        def drain_until(deadline):
            while time.monotonic_ns() < deadline:
                n = port.in_waiting
                if n:
                    out.write(port.read(n))
                else:
                    time.sleep(0.0003)

        try:
            for i in range(3):
                drain_until(start + i * 60_000_000)
                write(port, downlink(run, START, 60 * i))
            for i, packet in enumerate(packets):
                drain_until(start + 2_000_000_000 + i * 1_000_000_000 // 75)
                write(port, packet)
                writes.append(time.monotonic_ns() - start)
            drain_until(start + 36_000_000_000)
        finally:
            (folder / "tx.json").write_text(json.dumps(dict(run=run, writes_ns=writes)))
    return replay(folder, None)


def replay(folder, receipt):
    meta = json.loads((folder / "tx.json").read_text())
    writes = meta["writes_ns"]
    result = report((folder / "rx.usb").read_bytes(), meta["run"],
                    json.loads(receipt.read_text()) if receipt else None)
    result["downlink_writes"] = len(writes)
    if len(writes) >= 2:
        result["host_hz"] = (len(writes) - 1) * 1e9 / (writes[-1] - writes[0])
        result["max_write_gap_ms"] = max(b - a for a, b in zip(writes, writes[1:])) / 1e6
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    version = sub.add_parser("versions", help="query both modules, no firmware changes")
    version.add_argument("--port", required=True)
    bench = sub.add_parser("duplex", help="36 s fixed traffic for an isolated DP27 test peer")
    bench.add_argument("--port", required=True)
    bench.add_argument("--output", type=Path, required=True)
    adapter = sub.add_parser("peer", help="standalone VT03 UART test peer, no MCU attached")
    adapter.add_argument("--port", required=True)
    adapter.add_argument("--receipt", type=Path, required=True)
    offline = sub.add_parser("replay", help="no hardware, optional peer receipt")
    offline.add_argument("folder", type=Path)
    offline.add_argument("--receipt", type=Path)
    args = parser.parse_args()
    if args.command == "replay":
        result = replay(args.folder, args.receipt)
    else:
        import serial
        is_peer = args.command == "peer"
        port = serial.Serial(port=None, baudrate=921600 if is_peer else 961200,
                             timeout=.001 if is_peer else .02, write_timeout=.2,
                             exclusive=True if os.name == "posix" else None)
        port.dtr = port.rts = False
        port.port = args.port
        with port:
            if is_peer:
                result = peer(port, args.receipt)
            elif args.command == "versions":
                result = versions(port)
            else:
                result = capture(port, args.output)
    print(json.dumps(result, indent=2))
    if args.command == "peer":
        return int(not result["run"] or result["uplink_writes"] != UP_COUNT)
    if args.command == "versions":
        return 0 if len(result) == 2 else 1
    return int(result["uplink_total"] == 0 or result["downlink_writes"] != DOWN_COUNT)


if __name__ == "__main__":
    raise SystemExit(main())
