"""Bounded parsers for supported Clash and sing-box transports. Never execute imported rules."""

import json, base64, re
from collections import Counter
from urllib.parse import quote, unquote, urlencode, parse_qsl, urlsplit
import yaml
from .protocols import parse, identity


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


# Match only individual URI records. Never follow a URL found inside a file.
LINK = re.compile(r"""([A-Za-z][\w+.-]{0,30})://[^<>"\s]*""")
SCHEMES = {"vless", "vmess", "trojan", "ss", "hy2", "hysteria2"}
STRUCTURED_LIMIT = 1_500_000


def records(text, limit=3500, *, ru_hints=None):
    return inspect_feed(text, limit, ru_hints=ru_hints)[0]


def inspect_feed(text, limit=3500, *, ru_hints=None, personal=False):
    """The actual importer and its counts. No endpoint fields in the summary."""
    result = {}
    unsupported = set()
    report = dict(format="unknown", encoded=False, rejected=0, unsupported=0,
                  excluded=0, duplicates=0, truncated=False)

    def finish():
        skipped = sum(report[k] for k in ("rejected", "unsupported", "excluded"))
        report.update(
            accepted=len(result),
            unsupportedKinds=sorted(unsupported),
            protocols=dict(Counter(n["proto"] for n in result.values())),
            status=("partial" if skipped or report["truncated"] else "parsed")
            if result else "blocked" if report["excluded"] else "unreadable",
        )
        return result, report

    def add(row, entry=None):
        if len(result) >= limit:
            report["truncated"] = True
            return False
        if entry is not None:
            if not isinstance(entry, dict):
                report["rejected"] += 1
                return True
            if entry.get("paid") or entry.get("private") or entry.get("free") is False:
                report["excluded"] += 1
                return True
            kind = entry.get("type")
            if kind not in ("vless","vmess","trojan","ss","shadowsocks","hy2","hysteria2"):
                unsupported.add(kind if kind in ("tuic", "wireguard", "hysteria", "socks") else "other")
                report["unsupported"] += 1
                return True
        elif not isinstance(row, str) or "://" not in row or len(row) >= 4096:
            report["rejected"] += 1
            return True
        elif row.partition("://")[0] not in SCHEMES:
            kind = row.partition("://")[0].lower()
            unsupported.add(kind if kind in ("tuic","wireguard","wg","hysteria","socks") else "other")
            report["unsupported"] += 1
            return True
        try:
            uri = convert(entry) if entry is not None else row
            if uri.startswith(("vless://", "trojan://")):
                query = dict(parse_qsl(urlsplit(uri).query))
                if query.get("type", "tcp") not in ("tcp", "raw", "ws", "grpc"):
                    report["unsupported"] += 1
                    unsupported.add("transport")
                    return True
                if query.get("flow") and (not uri.startswith("vless://") or query["flow"] not in (
                    "xtls-rprx-vision", "xtls-rprx-vision-udp443"
                )):
                    report["unsupported"] += 1
                    unsupported.add("flow")
                    return True
            node = parse(uri)
            key = identity(node)
        except Exception:
            report["rejected"] += 1
            return True
        if key in result:
            report["duplicates"] += 1
        result[key] = node
        if (ru_hints is not None and node["proto"] == "vless"
                and node.get("network") in ("tcp", "raw")):
            labels = (
                (entry.get("name"), entry.get("tag"), entry.get("country"))
                if entry is not None else (row.partition("#")[2],)
            )
            if any(isinstance(s, str) and RU_LABEL.search(unquote(s[:512])) for s in labels):
                ru_hints.add(key)
        return True

    text = text.lstrip("\ufeff \t\r\n")
    if "://" not in text and len(text) >= 12 and re.fullmatch(r"[A-Za-z0-9+/=_\s-]+", text):
        try:
            data = "".join(text.split()).encode("ascii")
            text = base64.b64decode(data + b"=" * (-len(data) % 4),
                                    altchars=b"-_", validate=True).decode("utf-8-sig").lstrip()
            report["encoded"] = True
        except (ValueError, UnicodeError):
            pass
    if re.search(r"(?m)^client\s*$", text) and (personal or "<ca>" in text):
        from .openvpn import profiles
        report["format"] = "openvpn"
        if not personal:
            report["excluded"] = 1
            return finish()
        result.update(profiles(text))
        if not result:
            report["rejected"] += 1
        return finish()
    if text.startswith("[Interface]"):
        report.update(format="wireguard", unsupported=1)
        return finish()
    # Telegram captions often start with a bracketed country before a URI list.
    array = re.match(r'^\[\s*(?:"|\{|\])', text)
    if text.startswith("{") or array or re.search(r"(?m)^proxies\s*:", text):
        if len(text) > STRUCTURED_LIMIT:
            report.update(format="oversize", truncated=True)
            return finish()
        try:
            if text.startswith(("{", "[")):
                report["format"] = "json"
                doc = json.loads(text)
            else:
                report["format"] = "clash"
                if re.search(r"(?m)(^|\s)[&*!]", text):
                    raise ValueError()
                doc = yaml.safe_load(text)
            if isinstance(doc, list):
                report["format"] = "uri-array"
                entries = doc
            elif "servers" in doc:
                report["format"] = "manifest"
                if doc.get("free_public") is not True or doc.get("redistribution") is not True:
                    report["excluded"] += 1
                    return finish()
                entries = doc["servers"]
            elif "outbounds" in doc:
                entries = doc["outbounds"]
                report["format"] = "outbounds"
            elif "proxies" in doc:
                report["format"] = "clash"
                entries = doc["proxies"]
            else:
                report["unsupported"] += 1
                return finish()
            if not isinstance(entries, list):
                raise ValueError()
        except Exception:
            report["rejected"] += 1
            return finish()
        report["truncated"] = len(entries) > 3500
        for entry in entries[:3500]:
            if report["format"] == "manifest" and (
                not isinstance(entry, dict) or entry.get("free") is not True
            ):
                report["excluded"] += 1
                continue
            if report["format"] == "uri-array":
                if not add(entry):
                    break
            elif not add(None, entry):
                break
        return finish()
    if text.lower().startswith(("<!doctype html", "<html")):
        report.update(format="html", unsupported=1)
        return finish()
    for match in LINK.finditer(text):
        if match[1].lower() in ("https", "http"):
            continue
        report["format"] = "uri"
        if not add(match[0]):
            break
    return finish()
