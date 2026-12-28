"""Run inside an isolated strongSwan client namespace. This program never obtains VPN passwords.
Use a pre-provisioned strongSwan connection, a direct reference IP recorded before connection
and a control-plane route to the RADAR API. The secret is only sent to the official hub.
"""

import asyncio
import ipaddress
import os
import re
import socket
import subprocess
import httpx
from .probe import measure


async def main():
    key = os.environ["IKEV2_ID"]
    token = os.environ["IKEV2_PROBE_TOKEN"]
    direct = ipaddress.ip_address(os.environ["IKEV2_BASELINE"])
    report = {"id": key, "ok": False}
    try:
        if not re.fullmatch("[a-z0-9-]{1,36}", key):
            raise ValueError()
        state = subprocess.check_output(
            ["swanctl", "--list-sas", "--ike", key],
            stderr=subprocess.DEVNULL,
            timeout=5,
            text=True,
        )
        if not re.search(r"ESTABLISHED, IKEv2", state) or "INSTALLED" not in state:
            raise ValueError()
        await asyncio.wait_for(
            asyncio.get_running_loop().getaddrinfo(
                "www.youtube.com", 443, family=socket.AF_INET
            ),
            5,
        )
        async with httpx.AsyncClient(trust_env=False, timeout=6) as c:
            report.update(await asyncio.wait_for(measure(c, direct), 30))
        report.update(
            ikev2=True,
            ipChanged=True,
            dns=True,
            ok=True,
            expires=int(os.getenv("IKEV2_EXPIRES", "0")),
        )
    except Exception:
        report["ok"] = False
    async with httpx.AsyncClient(trust_env=False, timeout=12) as c:
        r = await c.post(
            "https://radar-vpn-hub.onrender.com/admin/ikev2/report",
            json=report,
            headers={"Authorization": "Bearer " + token},
        )
        r.raise_for_status()
    print("verified" if report["ok"] else "withdrawn")


if __name__ == "__main__":
    asyncio.run(main())
