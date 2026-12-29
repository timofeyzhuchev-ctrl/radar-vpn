"""Accept only public repository search terms, never URLs, secrets or commands."""

import re

DEFAULT = (
    "free vless subscription",
    "free sing-box subscription",
    "free xray configs",
    "free clash subscription",
    "public hysteria2 subscription",
    "public vpn server list",
    "free shadowsocks nodes",
    "free wireguard provider api",
    "free ikev2 provider",
    "free openvpn servers",
    "public vmess subscription",
    "free trojan configs",
)
VOCAB = frozenset(
    (
        "free public open community vpn proxy subscription subscriptions vless xray v2ray "
        "sing-box clash hysteria2 hy2 shadowsocks wireguard ikev2 openvpn vmess trojan "
        "servers server list nodes configs configurations provider providers api github "
        "aggregator feed feeds daily updated yaml json links mirrors directory catalog "
        "official trial trials integration developer documentation authorized redistribution client "
        "auto verified checked active working global collection reality tcp vision russia russian multihop"
    ).split()
)


def validated(values):
    if not isinstance(values, list) or len(values) > 12:
        raise ValueError("terms")
    result = []
    for term in values:
        if not isinstance(term, str) or not re.fullmatch(r"[a-zA-Z0-9 -]{4,64}", term):
            raise ValueError("term")
        words = term.lower().split()
        if not (
            2 <= len(words) <= 6
            and set(words) <= VOCAB
            and set(words) & {"free", "public"}
        ):
            raise ValueError("term")
        normalized = " ".join(words)
        if normalized not in result:
            result.append(normalized)
    return result
