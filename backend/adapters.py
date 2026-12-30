"""Bounded parsers for supported Clash and sing-box transports. Never execute imported rules."""

import json, base64, re
from urllib.parse import quote, unquote, urlencode
import yaml
from .protocols import rows, parse, identity


def convert(item):
    proto = {"shadowsocks": "ss", "hy2": "hysteria2"}.get(
        item.get("type"), item.get("type")
    )
    host = item["server"]
    port = int(item.get("server_port", item.get("port")))
    if not 0 < port < 65536 or not re.fullmatch("[a-zA-Z0-9.-]+", host):
        raise ValueError()
    url = f"{host}:{port}"
    if proto == "ss":
        if item.get("plugin"):
            raise ValueError()
        pair = (item.get("cipher") or item["method"]) + ":" + item["password"]
        return (
            "ss://"
            + base64.urlsafe_b64encode(pair.encode()).decode().rstrip("=")
            + "@"
            + url
        )
    if proto not in ("vless", "trojan", "hysteria2", "vmess"):
        raise ValueError()
    tls = item.get("tls", {})
    if not isinstance(tls, dict):
        tls = dict(enabled=tls)
    if item.get("skip-cert-verify") or tls.get("insecure") or item.get("obfs"):
        raise ValueError()
    reality = item.get("reality-opts") or tls.get("reality") or {}
    transport = item.get("transport") or {}
    network = transport.get("type", item.get("network", "tcp"))
    ws = item.get("ws-opts", {}) or transport
    config = dict(
        type=network,
        security="tls",
        sni=tls.get("server_name") or item.get("servername") or item.get("sni") or host,
        host=(ws.get("headers") or {}).get("Host", host),
        path=ws.get("path", "/"),
        flow=item.get("flow", ""),
        serviceName=(item.get("grpc-opts") or {}).get(
            "grpc-service-name", transport.get("service_name", "")
        ),
    )
    if reality and reality.get("enabled", True):
        config.update(
            security="reality",
            pbk=reality.get("public_key") or reality.get("public-key"),
            sid=reality.get("short_id", reality.get("short-id", "")),
        )
    elif proto in ("vmess", "vless") and not tls.get("enabled"):
        raise ValueError()
    secret = item.get("uuid") or item["password"]
    if proto == "vmess":
        body = dict(
            add=host,
            port=port,
            id=secret,
            net=network,
            tls="tls",
            sni=config["sni"],
            host=config["host"],
            path=config["path"],
        )
        return "vmess://" + base64.b64encode(json.dumps(body).encode()).decode()
    return proto + "://" + quote(secret, safe="") + "@" + url + "?" + urlencode(config)


RU_LABEL = re.compile(
    r"🇷🇺|\b(?:ru|rus|russia|russian federation|россия|москва|moscow)\b", re.I
)


def records(text, limit=3500, *, ru_hints=None):
    result = {}

    def add(row, entry=None):
        try:
            node = parse(row)
            key = identity(node)
            result[key] = node
            # Labels can only change probe order. Never persist a label or use it as GeoIP.
            if (
                ru_hints is not None
                and node["proto"] == "vless"
                and node.get("network") in ("tcp", "raw")
            ):
                labels = (
                    (entry.get("name"), entry.get("tag"), entry.get("country"))
                    if entry is not None else (row.partition("#")[2],)
                )
                if any(isinstance(s, str) and RU_LABEL.search(unquote(s[:512])) for s in labels):
                    ru_hints.add(key)
        except Exception:
            pass

    if text.lstrip().startswith("{") and len(text) > 1500000 and '"servers"' in text:
        return {}
    if text.lstrip().startswith("{") and len(text) <= 1500000:
        try:
            manifest = json.loads(text)
            if "servers" in manifest:
                if (
                    manifest.get("free_public") is not True
                    or manifest.get("redistribution") is not True
                ):
                    return {}
                if not isinstance(manifest["servers"], list):
                    return {}
                for entry in manifest["servers"][:3500]:
                    if (
                        not isinstance(entry, dict)
                        or entry.get("free") is not True
                        or entry.get("paid")
                        or entry.get("private")
                    ):
                        continue
                    try:
                        add(convert(entry), entry)
                    except Exception:
                        continue
                    if len(result) >= limit:
                        break
                return result
        except Exception:
            if '"servers"' in text:
                return {}
    for row in rows(text):
        add(row)
        if len(result) >= limit:
            return result
    if len(text) > 1500000:
        return result
    try:
        if text.lstrip().startswith("{"):
            doc = json.loads(text)
        elif re.search(r"(?m)^proxies\s*:", text) and not re.search(
            r"(?m)(^|\s)[&*!]", text
        ):
            doc = yaml.safe_load(text)
        else:
            return result
        for entry in (doc.get("outbounds") or doc["proxies"])[:3500]:
            try:
                add(convert(entry), entry)
            except Exception:
                continue
            if len(result) >= limit:
                break
    except Exception:
        pass
    return result
