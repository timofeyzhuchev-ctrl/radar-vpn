"""Run PYTHONPATH=. python tests/integration/profile_restart.py from the repo root.

Only the isolated Redis processes are killed. The provider and VPN are simulated.
"""

import asyncio
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import tempfile
from unittest.mock import AsyncMock, patch

import redis.asyncio as redis


async def exercise(directory):
    from backend import individual, secure

    from test_individual import receipt, check

    start = individual.now()
    token = secrets.token_hex(36)
    owner = individual.digest(token)
    key = individual.PREFIX + owner
    actions = []
    credential = secrets.token_hex(16)

    async def issue(url, secret, body):
        actions.append(url.rsplit("/", 1)[1])
        if len(actions) == 2:
            raise asyncio.CancelledError()
        return receipt(body, credential)

    async def step(db, offset):
        async def request(action):
            return await individual.access(
                "Bearer " + token, {"action": action, "confirm": action == "claim"}
            )

        with (
            patch.multiple(secure, remote=db, shared=True),
            patch.object(individual, "now", return_value=start + offset),
            patch.object(individual, "request", side_effect=issue),
            patch.object(individual, "trace", AsyncMock(return_value=("before", "US"))),
            patch.object(individual, "probe", side_effect=check),
        ):
            if offset == 0:
                assert (await request("claim"))["phase"] == "active"
                assert credential.encode() not in await db.get(key)
            elif offset == 90:
                # A previous process issued the lease. Interrupt the refresh
                # after the new snapshot has been committed, before a reply.
                assert individual.view(
                    json.loads(secure.box().decrypt(await db.get(key)))
                )["phase"] == "active"
                try:
                    await individual.locked(
                        db, key, owner, individual.providers(), "status", ""
                    )
                except asyncio.CancelledError:
                    pass
                else:
                    raise AssertionError("expected a cancelled status check")
            elif offset == 91:
                for action in ("claim", "status"):
                    assert await request(action) == {"phase": "unavailable", "servers": []}
                assert actions == ["claim", "status"]
            else:
                restored = await request("status")
                assert restored["phase"] == "active"
                assert restored["servers"][0]["node"]["auth"] == credential
                assert actions == ["claim", "status", "status"]

    for offset in (0, 90, 91, 180):
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        proc = subprocess.Popen(
            [
                "redis-server", "--bind", "127.0.0.1", "--port", str(port),
                "--dir", directory, "--save", "",
                "--appendonly", "yes", "--appendfsync", "always",
            ],
            stdout=subprocess.DEVNULL,
        )
        try:
            async with redis.Redis(host='127.0.0.1', port=port, socket_timeout=2) as db:
                for _ in range(100):
                    if proc.poll() is not None:
                        raise RuntimeError("local Redis failed to start")
                    try:
                        if await db.ping():
                            break
                    except (redis.ConnectionError, redis.BusyLoadingError):
                        await asyncio.sleep(0.03)
                await asyncio.wait_for(step(db, offset), 10)
        finally:
            proc.kill()
            proc.wait(timeout=5)
    print("Redis AOF: 3 restarts, cancelled refresh, stale routes withheld, one claim, status recovery OK")


if __name__ == "__main__":
    for name in list(os.environ):
        if name.startswith(("RADAR_", "TG_", "GEMINI_")):
            del os.environ[name]
    os.environ.update(DATA_SECRET=secrets.token_hex(32), DB_PATH=":memory:")
    # Import only after dropping real configuration.
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from test_individual import partner

    os.environ["RADAR_FREE_PARTNERS"] = json.dumps([partner()])
    with tempfile.TemporaryDirectory() as tmp:
        asyncio.run(exercise(tmp))
