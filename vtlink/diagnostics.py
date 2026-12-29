"""Pure VT03/VT13 helpers. Frame arguments are validated DumlParser results."""
import struct

from .business import crc
from .vt12_commands import duml

_MODULES = {"vt03": 0x09, "vt13": 0x0E}


def vt13_version_query(module, sequence=0):
    """Read one radio's component version via the VT13 Protocol port."""
    return duml(1, command_set=0, sequence=sequence, receiver=_address(module), sender=0xAA)


def _address(module):
    if module not in _MODULES:
        raise ValueError("module must be vt03 or vt13")
    return _MODULES[module]


def vt13_version_reply(frame, module, sequence=0):
    """Return None for unrelated frames. Do not infer release package numbers."""
    if (frame["sender"], frame["receiver"], frame["set"], frame["id"], frame["sequence"]) != (
            _address(module), 0xAA, 0, 1, sequence) or not frame["flags"] & 0x80:
        return None
    p = frame["payload"]
    if len(p) != 30 or p[0]:
        raise ValueError("invalid or failed VT version response")

    def version(data):
        return ".".join(f"{v:02d}" for v in reversed(data))

    return dict(module=module, hardware=p[2:18].split(b"\0", 1)[0].decode("ascii", "replace"),
                loader=version(p[18:22]), application=version(p[22:26]),
                application_hex=p[22:26][::-1].hex())


def vt13_monitor(frame):
    """Decode observed 3F/F6 layouts. Counters are not delivery receipts."""
    if (frame["sender"], frame["receiver"], frame["set"], frame["id"]) != (0x77, 0xAA, 0x3F, 0xF6):
        return None
    p = frame["payload"]
    if len(p) == 10:
        fields = ("0302", "0309", "0310", "rc", "keyboard")
    elif len(p) == 12:
        fields = ("0302", "0309", "0310", "0311", "rc", "keyboard")
    else:
        return None
    return dict(zip(fields, struct.unpack("<" + "H" * len(fields), p)))


def decode_aa_type0(segment):
    """Validate one complete AA/type-0 segment and return its opaque inner bytes."""
    if len(segment) < 7 or segment[0] != 0xAA or segment[4] != 0:
        raise ValueError("expected one AA/type-0 segment")
    size = int.from_bytes(segment[1:3], "little")
    if size > 1003 or len(segment) != size + 7:
        raise ValueError("invalid AA/type-0 length")
    if crc(segment[:3], 0x77, 0x8C) != segment[3]:
        raise ValueError("invalid AA/type-0 CRC8")
    if crc(segment[:-2], 0x1862, 0x8408) != int.from_bytes(segment[-2:], "little"):
        raise ValueError("invalid AA/type-0 CRC16")
    return bytes(segment[5:-2])
