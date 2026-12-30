import base64, json, re, uuid, ipaddress, socket, asyncio, hashlib
from urllib.parse import urlsplit, parse_qsl, unquote


def decode(s):
    return base64.urlsafe_b64decode("".join(s.split()) + "===").decode("utf-8-sig")


def rows(text):
    if "://" not in text:
        try:
            text = decode(text)
        except Exception:
            return
    for x in re.findall(r'(?:vless|vmess|trojan|ss|hysteria2|hy2)://[^<>"\s]+', text):
        if len(x) < 4096:
            yield x


def goodip(value):
    ip = ipaddress.ip_address(value)
    if ip.version != 4 or not ip.is_global or ip.is_multicast or ip.is_reserved:
        raise ValueError("non-public")
    return str(ip)


async def resolve(h):
    if not re.fullmatch("[a-zA-Z0-9.-]{1,253}", h):
        raise ValueError()
    a = await asyncio.wait_for(
        asyncio.get_running_loop().getaddrinfo(h, 443, family=socket.AF_INET), 4
    )
    return goodip(a[0][4][0])


def parse(line):
    proto = line.split(":")[0]
    host = ""
    p = {}
    if proto == "vmess":
        v = json.loads(decode(line[8:].split("#")[0]))
        host = v["add"]
        port = int(v["port"])
        auth = v["id"]
        p = dict(
            type=v.get("net", "tcp"),
            security=v.get("tls"),
            sni=v.get("sni") or v.get("host") or host,
            host=v.get("host", ""),
            path=v.get("path", "/"),
            serviceName=v.get("path", ""),
        )
    else:
        if proto == "ss" and "@" not in line:
            line = "ss://" + decode(line[5:].split("#")[0])
        u = urlsplit(line)
        host = u.hostname
        port = u.port
        auth = unquote(u.netloc.rsplit("@", 1)[0])
        p = dict(parse_qsl(u.query))
        if "@" not in u.netloc:
            raise ValueError()
    if (
        not host
        or not port
        or not 0 < port <= 65535
        or not auth
        or not re.fullmatch("[a-zA-Z0-9.-]{1,253}", host)
    ):
        raise ValueError()
    if any(ord(c) < 32 for s in [*p.values(), auth] if s for c in s):
        raise ValueError()
    if proto == "ss":
        method, password = (auth if ":" in auth else decode(auth)).split(":", 1)
        if (
            method not in ["aes-128-gcm", "aes-256-gcm", "chacha20-ietf-poly1305"]
            or not password
            or p.get("plugin")
        ):
            raise ValueError()
        return dict(
            proto="shadowsocks", host=host, port=port, auth=password, method=method
        )
    if proto in ("vmess", "vless"):
        auth = str(uuid.UUID(auth))
    if proto == "hy2":
        proto = "hysteria2"
    if proto not in ("vmess", "vless", "trojan", "hysteria2"):
        raise ValueError()
    sec = p.get("security") or ("tls" if proto in ("trojan", "hysteria2") else "")
    net = "hysteria" if proto == "hysteria2" else p.get("type", "tcp")
    if (
        net not in ("raw", "tcp", "ws", "grpc", "hysteria")
        or sec not in ("tls", "reality")
        or p.get("obfs")
    ):
        raise ValueError()
    name = p.get("sni") or p.get("host") or host
    if not re.fullmatch("[a-zA-Z0-9.-]{1,253}", name):
        raise ValueError()
    x = dict(
        proto=proto,
        host=host,
        port=port,
        auth=auth,
        security=sec,
        network=net,
        sni=name,
    )
    if sec == "reality":
        if (
            proto != "vless"
            or not re.fullmatch("[a-zA-Z0-9_-]{43}", p.get("pbk", ""))
            or not re.fullmatch("(?:[a-fA-F0-9]{2}){0,8}", p.get("sid", ""))
        ):
            raise ValueError()
        x.update(pbk=p["pbk"], sid=p.get("sid", ""))
    if proto == "vless" and p.get("flow") in ("xtls-rprx-vision", "xtls-rprx-vision-udp443"):
        x["flow"] = p["flow"]
    if net == "ws":
        x.update(path=p.get("path") or "/", wsHost=p.get("host") or name)
    if net == "grpc":
        x.update(service=p.get("serviceName", ""))
    return x


def identity(n):
    return hashlib.sha256(json.dumps(n, sort_keys=True).encode()).hexdigest()[:32]


def outbound(n, ip):
    proto = n["proto"]
    target = dict(address=goodip(ip), port=n["port"])
    a = n["auth"]
    if proto == "shadowsocks":
        return dict(
            protocol=proto,
            settings=dict(target, method=n["method"], password=a),
        )
    sec = n["security"]
    net = n["network"]
    t = dict(serverName=n["sni"])
    if net != "hysteria":
        t["fingerprint"] = "chrome"
    if sec == "reality":
        t.update(publicKey=n["pbk"], shortId=n["sid"])
    stream = {"security": sec, "network": net, sec + "Settings": t}
    if net == "ws":
        stream["wsSettings"] = dict(host=n["wsHost"], path=n["path"])
    if net == "grpc":
        stream["grpcSettings"] = dict(serviceName=n["service"])
    if proto == "hysteria2":
        proto = "hysteria"
        settings = dict(target, version=2)
        stream["hysteriaSettings"] = dict(version=2, auth=a)
    elif proto == "trojan":
        settings = dict(target, password=a)
    else:
        user = dict(id=a)
        if proto == "vmess":
            user["security"] = "auto"
        else:
            user.update(encryption="none", flow=n.get("flow", ""))
        settings = dict(target, **user)
    return dict(protocol=proto, settings=settings, streamSettings=stream)
