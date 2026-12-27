"""Telegram handoffs. Never log URLs or infer permission from referral parameters."""

import re
from urllib.parse import urlsplit, parse_qsl


def classify(url, username):
    try:
        u = urlsplit(url)
        if (
            u.scheme != "https"
            or u.netloc not in ("t.me", "telegram.me", "telegram.dog")
            or u.fragment
            or len(url) > 1024
        ):
            return "restricted"
        path = u.path.strip("/")
        if re.fullmatch(r"[A-Za-z0-9_]{4,32}/[0-9]+", path):
            return "post"
        if not re.fullmatch(r"[A-Za-z0-9_]{4,32}", path):
            return "special"
        args = parse_qsl(u.query, keep_blank_values=True, max_num_fields=4)
        if any(k == "startapp" for k, v in args):
            return "app"
        same = path.casefold() == (username or "").casefold()
        if not args:
            return "same_home" if same else "other_home"
        if len(args) != 1 or args[0][0] != "start":
            return "special"
        payload = args[0][1]
        if not re.fullmatch("[a-zA-Z0-9_-]{1,64}", payload):
            return "restricted"
        category = "opaque"
        if payload in (
            "trial",
            "free_trial",
            "get_free",
            "free",
            "test",
            "activate_trial",
        ):
            category = "trial"
        elif re.search("ref|invite|promo|partner", payload, re.I):
            category = "referral"
        elif re.search("payment|buy|pay|captcha|verify|login|order", payload, re.I):
            return "restricted"
        return ("same_" if same else "other_") + category
    except ValueError:
        return "restricted"
