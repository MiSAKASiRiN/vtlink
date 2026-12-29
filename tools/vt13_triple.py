"""Fixed VT13 keyboard + DP27/UP27 bench. Use only with an isolated, disarmed test peer."""
import argparse
from contextlib import ExitStack
import json
import os
from pathlib import Path
import secrets
import struct
import sys
import threading
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from vtlink import DumlParser, InputState, vt13_keyboard, vt13_keyframe
from vtlink.duplex import START, DOWN_COUNT, downlink, uplink
from tools.triple_report import summarize

clock = time.monotonic_ns


def keyboard(i=None):
    state = InputState() if i is None else InputState(
        keys=32769+i, mouse_x=i % 61-30, mouse_y=i*7 % 59-29,
        mouse_z=i % 3-1, middle=(i//15) % 2)
    return b"".join(vt13_keyboard(state))


def schedule(run, hz, split):
    if hz not in (60, 75) or (not split and hz != 75):
        raise ValueError("60 Hz requires split scheduling")
    slots = []
    for i in range(DOWN_COUNT):
        offset = i * 1_000_000_000 // 75
        data = downlink(run, i, 2000 + offset//1_000_000)
        slots.append((offset, "data", data if split else keyboard(i) + data))
    if split:
        for i in range(hz*30):
            slots.append((5_500_000 + i * 1_000_000_000 // hz, "key", keyboard(i)))
        slots.sort()
    return slots


def ready_frame(frame, run):
    if (frame["sender"], frame["receiver"], frame["set"], frame["id"]) != (119, 170, 9, 98):
        return False
    p = frame["payload"]
    if len(p) != 309 or p[7:11] != b"UP27":
        return False
    session, index, tick = struct.unpack_from("<III", p, 11)
    return session == run and 83 <= index <= 93 and p == uplink(run, index, tick)


def make_timer():
    if sys.platform == "darwin":
        import ctypes as ct
        lib = ct.CDLL("/usr/lib/libSystem.B.dylib")
        lib.mach_absolute_time.restype = ct.c_uint64
        lib.mach_wait_until.argtypes = [ct.c_uint64]
        scale = (ct.c_uint32 * 2)()
        if lib.mach_timebase_info(scale) != 0:
            raise OSError("mach_timebase_info failed")
        numer, denom = scale
        def sleep_ns(ns):
            lib.mach_wait_until(lib.mach_absolute_time() + ns * denom // numer)
    else:
        def sleep_ns(ns):
            time.sleep(ns / 1e9)

    def wait(deadline):
        remaining = deadline - clock()
        if remaining > 800_000:
            sleep_ns(remaining - 750_000)
        while clock() < deadline:
            pass
    return wait


def send(port, data):
    if port.write(data) != len(data):
        raise OSError("short serial write")


def stream_video(dev, decode, stop, meta):
    import usb.core
    if decode:
        from vtlink.hevc import SyncDecoder
        decoder = SyncDecoder()
    while not stop.is_set():
        try:
            block = dev.read(0x81, 65536, timeout=250)
        except usb.core.USBTimeoutError:
            continue
        meta["video"].append((clock(), len(block)))
        if decode:
            frames, reset = decoder.feed(bytes(block))
            if reset:
                raise RuntimeError("HEVC decoder lost sync")
            if frames:
                meta["pics"].append((clock(), len(frames), decoder.last_resolution))


def capture(port, prefix, run, hz, split, video, dev=None):
    """Use a fresh output prefix. Keep no video frames, only counts and timestamps."""
    slots = schedule(run, hz, split)
    wait = make_timer()
    stop, ready = threading.Event(), threading.Event()
    meta = dict(run=run, hz=hz, writes=[], kw=[], errors=[], pics=[], video=[],
                layout="split" if split else "batch", video_mode=video)
    threads = []

    def start_reader(fn, *args):
        def target():
            try:
                fn(*args)
            except Exception as exc:
                meta["errors"].append(str(exc))
                stop.set()
        thread = threading.Thread(target=target)
        threads.append(thread)
        thread.start()

    def reader(out):
        parser = DumlParser()
        while not stop.is_set():
            data = port.read(1 + port.in_waiting)
            out.write(data)
            if not ready.is_set() and any(ready_frame(f, run) for f in parser.feed(data)):
                ready.set()

    with prefix.with_suffix(".usb").open("xb") as out:
        start_reader(reader, out)
        try:
            if video != "off":
                start_reader(stream_video, dev, video == "decode", stop, meta)
            time.sleep(.4)
            if video == "decode":
                try:
                    send(port, vt13_keyframe(True))
                    time.sleep(.15)
                finally:
                    send(port, vt13_keyframe(False))
            begin = clock()
            for k in range(3):
                send(port, downlink(run, START, k*60))
                time.sleep(.06)
            if not ready.wait(1.72) or stop.is_set():
                raise RuntimeError("no matching live test peer or reader failed")
            base = begin + 2_000_000_000
            for offset, kind, data in slots:
                wait(base + offset)
                if stop.is_set() or clock() - base - offset > 100_000_000:
                    raise RuntimeError("reader failed or scheduler over 100 ms late")
                send(port, data)
                meta["kw" if kind == "key" else "writes"].append(clock())
        finally:
            try:
                if ready.is_set():
                    for _ in range(30):
                        send(port, keyboard())
                        time.sleep(.016)
                    time.sleep(3.5)
            finally:
                stop.set()
                for thread in threads:
                    thread.join()
                if not split:
                    meta["kw"] = meta["writes"]
                meta["start"] = next(iter(meta["writes"]), None)
                prefix.with_suffix(".json").write_text(json.dumps(meta))
    if meta["errors"] or (video == "decode" and not meta["pics"]) or (video != "off" and not meta["video"]):
        raise RuntimeError(f"failed capture or missing video: {meta['errors']}")


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="action", required=True)
    live = sub.add_parser("capture", help="send real keyboard and custom reports on an isolated bench")
    live.add_argument("--port", required=True)
    live.add_argument("--output", type=Path, required=True, help="new directory")
    live.add_argument("--disarmed-bench", action="store_true", required=True)
    live.add_argument("--keyboard-hz", type=int, choices=[60, 75], default=75)
    live.add_argument("--layout", choices=["batch", "split"], default="split")
    live.add_argument("--video", choices=["off", "drain", "decode"], default="off")
    replay = sub.add_parser("replay", help="offline .usb + .json + .ram")
    replay.add_argument("prefix", type=Path)
    args = ap.parse_args()
    if args.action == "replay":
        print(json.dumps(summarize(args.prefix), indent=2))
        return
    if args.keyboard_hz != 75 and args.layout == "batch":
        ap.error("60 Hz requires split scheduling")
    import serial
    args.output.mkdir(parents=True, exist_ok=False)
    with ExitStack() as stack:
        dev = None
        if args.video != "off":
            import usb.core
            import usb.util
            dev, = usb.core.find(find_all=True, idVendor=0x2ca3, idProduct=0x1020)
            stack.callback(usb.util.dispose_resources, dev)
            if dev.get_active_configuration().bConfigurationValue != 1:
                ap.error("unexpected VT13 USB configuration")
            usb.util.claim_interface(dev, 0)
            stack.callback(usb.util.release_interface, dev, 0)
        port = serial.Serial(None, 961200, timeout=.005, write_timeout=.15,
                             exclusive=True if os.name == "posix" else None)
        port.dtr = port.rts = False
        port.port = args.port
        stack.enter_context(port)
        capture(port, args.output/"trial", secrets.randbits(29)+1,
                args.keyboard_hz, args.layout == "split", args.video, dev)
    print("Capture complete. Export the matching peer receipt as trial.ram before replay.")


if __name__ == "__main__":
    main()
