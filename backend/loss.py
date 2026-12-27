"""Short UDP DNS response-loss estimate through the same Xray outbound."""

import asyncio, os, socket, struct


async def dns_loss(port, password=None):
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    try:
        method = 2 if password else 0
        writer.write(bytes([5, 1, method]))
        await writer.drain()
        if await reader.readexactly(2) != bytes([5, method]):
            return None
        if password:
            writer.write(
                b"\x01\x05radar" + bytes([len(password)]) + password.encode("ascii")
            )
            await writer.drain()
            if await reader.readexactly(2) != bytes([1, 0]):
                return None
        writer.write(b"\x05\x03\x00\x01" + bytes(6))
        await writer.drain()
        reply = await reader.readexactly(10)
        if reply[:4] != b"\x05\x00\x00\x01" or reply[4:8] not in (
            b"\x7f\x00\x00\x01",
            bytes(4),
        ):
            return None
        relay = ("127.0.0.1", int.from_bytes(reply[8:10], "big"))
        if relay[1] < 1024:
            return None
        loop = asyncio.get_running_loop()
        prefix = bytes((0, 0, 0, 1, 1, 1, 1, 1, 0, 53))
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.setblocking(False)
            s.connect(relay)
            pending = set()
            for i in range(3):
                ident = os.urandom(2)
                while ident in pending:
                    ident = os.urandom(2)
                pending.add(ident)
                q = (
                    ident
                    + struct.pack("!5H", 256, 1, 0, 0, 0)
                    + b"\x03www\x07youtube\x03com\x00\x00\x01\x00\x01"
                )
                await loop.sock_sendall(s, prefix + q)
                await asyncio.sleep(0.15)
            end = loop.time() + 1.75
            while pending and loop.time() < end:
                try:
                    packet = await asyncio.wait_for(
                        loop.sock_recv(s, 2048), end - loop.time()
                    )
                except TimeoutError:
                    break
                if (
                    len(packet) >= 22
                    and packet[:10] == prefix
                    and packet[12] & 128
                    and packet[13] & 15 == 0
                    and packet[16:18] != b"\0\0"
                ):
                    pending.discard(packet[10:12])
            return round(len(pending) / 3, 3)
    finally:
        writer.close()
        await writer.wait_closed()
