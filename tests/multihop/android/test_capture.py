import io
import ipaddress
import struct
import unittest

from capture import CONTROLS, verify


def packet(dst="10.0.2.2", payload=b""):
    address = ipaddress.ip_address(dst)
    if address.version == 4:
        ip = b"\x08\0\x45" + bytes(8) + b"\x11" + bytes(6)
    else:
        ip = b"\x86\xdd\x60" + bytes(23)
    return bytes(12) + ip + address.packed + struct.pack(">4H", 10001, 10002, len(payload)+8, 0) + payload


def trace(*packets):
    data = struct.pack("<IHHIIII", 0xa1b2c3d4, 2, 4, 0, 0, 65535, 1)
    for p in packets:
        data += struct.pack("<IIII", 0, 0, len(p), len(p)) + p
    return data


BEGIN, END = [packet(payload=p) for p in CONTROLS]


class CaptureTest(unittest.TestCase):
    def test_valid(self):
        verify(io.BytesIO(trace(BEGIN, packet("2001:db8::11"), END)))

    def test_missing_or_reversed(self):
        for controls in [(), (END,), (BEGIN,), (END, BEGIN), (BEGIN, END, END)]:
            with self.assertRaises(ValueError):
                verify(io.BytesIO(trace(*controls)))

    def test_truncated(self):
        data = trace(BEGIN, END)
        for blob in [b"", data[:-1], data+b"\0"]:
            with self.assertRaises(ValueError):
                verify(io.BytesIO(blob))

    def test_direct_attempt_even_without_reply(self):
        for addr in ["192.0.2.44", "2001:db8::44", "192.0.2.53", "2001:db8::53"]:
            with self.assertRaisesRegex(ValueError, "probe"):
                verify(io.BytesIO(trace(BEGIN, packet(addr), END)))

    def test_plaintext_even_to_other_resolver(self):
        for payload in (b"\x05radar\x04test\0", b"Host: radar.test"):
            with self.assertRaisesRegex(ValueError, "probe"):
                verify(io.BytesIO(trace(BEGIN, packet(payload=payload), END)))
