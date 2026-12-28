"""Public IKEv2 inventory. Only a trusted gateway probe can supply a live measurement."""

import os
import json
import time
import hmac
import math
import re
from fastapi import HTTPException

reports = {}
domain = re.compile(
    r"(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}"
)


def gateways():
    try:
        values = json.loads(os.environ.get("IKEV2_GATEWAYS", "{}"))
        return {
            key: dict(id=key, host=n["host"], remote=n["remote"])
            for key, n in values.items()
            if re.fullmatch("[a-z0-9-]{1,36}", key)
            and n.get("free_public") is True
            and n.get("redistribution") is True
            and domain.fullmatch(n["host"])
            and domain.fullmatch(n["remote"])
        }
    except (ValueError, TypeError, AttributeError, KeyError):
        return {}


def accept(body, authorization):
    token = os.environ.get("IKEV2_PROBE_TOKEN", "")
    if len(token) < 32 or not hmac.compare_digest(
        authorization.encode(), ("Bearer " + token).encode()
    ):
        raise HTTPException(403)
    key = body.get("id")
    if not isinstance(key, str) or key not in gateways():
        raise HTTPException(404)
    if body.get("ok") is not True:
        reports.pop(key, None)
        return {"accepted": False}
    try:
        now = int(time.time())
        time_ok = now - 90 <= body["checked"] <= now + 3
        if not (
            time_ok
            and all(body[i] is True for i in ("ikev2", "dns", "ipChanged", "youtube"))
            and re.fullmatch("[A-Z]{2}", body["country"])
            and 0 < body["latency"] < 10000
            and 0 < body["mbps"] < 100000
            and 0 < body["stability"] <= 1
            and (not body.get("expires") or body["expires"] > now)
            and all(
                type(body[k]) in (int, float) and math.isfinite(body[k])
                for k in ["latency", "mbps", "stability", "checked"]
            )
        ):
            raise ValueError()
        reports[key] = {
            **gateways()[key],
            **{
                i: body[i]
                for i in ("country", "mbps", "latency", "stability", "checked")
            },
            "expires": int(body.get("expires") or 0),
        }
    except (TypeError, ValueError, OverflowError, KeyError):
        reports.pop(key, None)
        raise HTTPException(422)
    return {"accepted": True}


def inventory():
    now = time.time()
    allowed = gateways()
    out = [
        d
        for k, d in reports.items()
        if k in allowed
        and d["host"] == allowed[k]["host"]
        and d["remote"] == allowed[k]["remote"]
        and -3 <= now - d["checked"] < 300
        and (not d["expires"] or d["expires"] > now)
    ]
    return sorted(
        out,
        key=lambda d: d["mbps"] ** 0.5 * d["stability"] / (d["latency"] + 45),
        reverse=True,
    )
