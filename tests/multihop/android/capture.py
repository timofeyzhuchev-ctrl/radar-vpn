"""Verify test probes never reached the emulator NIC. No packet data is printed."""
import ipaddress
import struct
import sys

DESTINATIONS = {ipaddress.ip_address(s).packed for s in
                ("192.0.2.44", "192.0.2.53", "2001:db8::44", "2001:db8::53")}
HOST = ipaddress.ip_address("10.0.2.2").packed
CONTROLS = (b"RADAR-LAB-NIC-begin", b"RADAR-LAB-NIC-end")


def frames(stream):
    header = stream.read(24)
    signatures = {bytes.fromhex(magic): order for magic, order in
                  (("d4c3b2a1", "<"), ("a1b2c3d4", ">"), ("4d3cb2a1", "<"), ("a1b23c4d", ">"))}
    order = signatures.get(header[:4])
    if not order or len(header) != 24:
        raise ValueError("invalid capture header")
    link = struct.unpack_from(order + "I", header, 20)[0]
    if link not in (1, 12, 101):
        raise ValueError("unsupported capture link type %d" % link)
    size = 0
    while record := stream.read(16):
        if len(record) != 16:
            raise ValueError("partial frame header")
        n, original = struct.unpack_from(order + "II", record, 8)
        size += 16 + n
        if not 0 < n <= 262144 or n != original or size > 128 * 1024 * 1024:
            raise ValueError("truncated or oversized capture")
        frame = stream.read(n)
        if len(frame) != n:
            raise ValueError("partial frame")
        if link == 1:
            if len(frame) < 14:
                raise ValueError("short Ethernet frame")
            if frame[12:14] not in (b"\x08\x00", b"\x86\xdd"):
                continue
            frame = frame[14:]
        if not frame or frame[0] >> 4 not in (4, 6):
            raise ValueError("unknown IP frame")
        v4 = frame[0] >> 4 == 4
        if len(frame) < (20 if v4 else 40):
            raise ValueError("short IP header")
        yield (frame[16:20] if v4 else frame[24:40]), frame


def verify(stream):
    markers = 0
    for dst, packet in frames(stream):
        if dst == HOST and packet[9] == 17:
            offset = (packet[0] & 15) * 4
            payload = packet[offset+8:offset+int.from_bytes(packet[offset+4:offset+6], "big")]
            if payload in CONTROLS:
                if markers == 2 or payload != CONTROLS[markers]:
                    raise ValueError("invalid marker sequence")
                markers += 1
        if markers == 1 and (dst in DESTINATIONS or b"\x05radar\x04test\0" in packet
                             or b"Host: radar.test" in packet):
            raise ValueError("observer probe reached emulator NIC")
    if markers != 2:
        raise ValueError("capture missing positive controls")


if __name__ == "__main__":
    with open(sys.argv[1], "rb") as handle:
        verify(handle)
    print("NIC controls verified, no observer IP or plaintext test probes on emulator NIC")
