"""Private trial acquisition and testing. No access to the public server pool."""

import asyncio, time, re, ssl, httpx
from urllib.parse import urlsplit
from . import trials, secure, adapters, discovery
from .telegram_source import rules, messages
from .probe import trace, probe
from .protocols import identity
from .openvpn import profiles
from . import seven, bot_formats


def private_records(doc, limit=64):
    result = {}
    # Treat each attachment as a separate document, even when its caption has a URL.
    for part in getattr(doc, "parts", (doc,))[:128]:
        result.update(profiles(part) or adapters.records(part, limit - len(result)))
        if len(result) >= limit:
            break
    return dict(list(result.items())[:limit])


def feeds(src, doc, allowed):
    if src == seven.SOURCE:
        if isinstance(doc, seven.Delivery) and doc.feed:
            return [doc.feed]
        return seven.links(doc)
    scoped = bot_formats.scoped(doc, rules.get(src, {}).get("feedPrefix", ""))
    return list(dict.fromkeys(scoped or allowed(doc)))


def pinned_feed(src, url):
    return src == seven.SOURCE or bool(
        bot_formats.scoped(url, rules.get(src, {}).get("feedPrefix", ""))
    )


def quota(text):
    d = {
        k.lower(): int(v)
        for k, v in re.findall(
            r"\b(expire|total|upload|download|remaining)=(\d{1,16})\b", text, re.I
        )
    }
    expires = d.get("expire", 0)
    remaining = d.get("remaining", -1)
    if d.get("total"):
        remaining = max(0, d["total"] - d.get("upload", 0) - d.get("download", 0))
    return expires, remaining


async def acquire(src, activate, allowed):
    diagnosis = set()
    doc = await asyncio.wait_for(messages(src, activate, diagnosis), 45)
    if trials.state.get("source") != src:
        return {}
    records = await asyncio.to_thread(private_records, doc, 64)
    exp, left = quota(doc.lower())
    links = feeds(src, doc, allowed)
    link = links[0] if len(links) == 1 else None
    if len(links) > 1:
        diagnosis.add("ambiguous")
    if link:
        extra, exp2, left2 = await download(link, pinned_feed(src, link))
        records.update(extra)
        if exp2:
            exp = min(exp or exp2, exp2)
        if left2 >= 0:
            left = min(left, left2) if left >= 0 else left2
    return dict(
        nodes=list(records.values())[:64],
        expires=exp,
        remaining=left,
        link=link,
        reason=(
            ""
            if records
            else next(
                (
                    k
                    for k in (
                        "captcha",
                        "membership",
                        "consent",
                        "payment",
                        "ambiguous",
                        "attachment",
                        "link",
                        *sorted(k for k in diagnosis if k.startswith("handoff_")),
                        "telegram_app",
                        "telegram_link",
                        "embedded",
                        "provider_url",
                        "menu_trial",
                        "menu_web",
                        "menu_other",
                        "menu",
                        "text",
                    )
                    if k in diagnosis
                ),
                "no_response",
            )
        ),
    )


def private_format(doc):
    """Bounded classification only. Never log message content or endpoint fields."""
    import logging
    from .protocols import decode
    from urllib.parse import parse_qs, unquote_plus

    text = doc.strip()
    decoded = False
    if "://" not in text and not text.startswith(("[", "{", "proxies:")):
        try:
            text = decode(text).strip()
            decoded = True
        except (ValueError, UnicodeError):
            pass
    labels = " ".join(
        unquote_plus(t.split("#", 1)[1][:512])
        for t in text.splitlines()[:64]
        if "#" in t
    )
    flags = []
    for name, pattern in (
        (
            "client_hint",
            "приложен|unsupported|not supported|другой клиент|install|скачайте|используйте|обновите",
        ),
        ("device_hint", "hwid|device|устройств"),
        ("quota_hint", "exhausted|законч|трафик|лимит|не актив"),
        ("local_hint", r"@(127\.|0\.0\.0\.0|localhost:)"),
        ("device", "hwid|идентификатор устройства|device.?id|лимит устройств"),
        (
            "client",
            "обновите приложение|unsupported client|не поддерживается|установите happ|неподдерживаем",
        ),
        ("inactive", "просрочен|ист[её]к|expired|неактивн"),
        ("json", r"^\s*[\[{]"),
        ("clash", r"(?m)^proxies:"),
        ("xray", r'"streamSettings"'),
        ("singbox", r'"server_port"'),
        ("html", "<html"),
        ("happ", "happ://"),
        ("base64", r"^[A-Za-z0-9_+/=-]{30,}$"),
    ):
        if re.search(pattern, text + " " + labels, re.I):
            flags.append(name)
    for proto in (
        "vless",
        "vmess",
        "ss",
        "trojan",
        "hysteria2",
        "hy2",
        "tuic",
        "wireguard",
    ):
        n = len(re.findall(r"(?<![a-z])" + proto + "://", text))
        if n:
            flags.append(proto + str(n))
    issues = set()
    for link in re.findall(r'vless://[^<>"\s]+', text)[:64]:
        try:
            u = urlsplit(link)
            q = parse_qs(u.query)
            for key, options in (
                (
                    "type",
                    ("tcp", "raw", "grpc", "ws", "xhttp", "httpupgrade", "splithttp"),
                ),
                ("security", ("tls", "reality", "none")),
            ):
                v = q.get(key, [""])[0]
                issues.add(key + "_" + (v if v in options else "other"))
            if not u.port or not u.hostname:
                issues.add("endpoint")
            if u.hostname and ":" in u.hostname:
                issues.add("ipv6")
            if q.get("security") == ["reality"] and len(q.get("pbk", [""])[0]) != 43:
                issues.add("key_length")
            if not re.fullmatch(r"[a-fA-F0-9-]{32,36}", u.username or ""):
                issues.add("uuid_format")
        except ValueError:
            issues.add("invalid_uri")
    logging.warning(
        "radar trial_shape decoded=%d flags=%s",
        decoded,
        "_".join(flags + sorted(issues)) or "unknown",
    )
    return text if decoded else doc


class DeviceRequired(ValueError):
    """Provider requests device identification before returning subscription nodes."""


def device_check(headers, registered):
    # Remnawave subscription.service.ts sets the generic v2rayTUN flag
    # x-hwid-limit for both missing HWID and exhausted quota. A specific
    # max-devices denial always wins, including conflicting responses.
    def yes(key):
        return headers.get(key, "").lower() == "true"

    missing = yes("x-hwid-not-supported")
    if yes("x-hwid-max-devices-reached") or (
        yes("x-hwid-limit") and not (yes("x-hwid-active") and missing)
    ):
        raise ValueError("device_limit")
    if missing:
        if registered:
            raise ValueError("device_not_accepted")
        raise DeviceRequired("device_required")


async def download(url, private=False, *, owner_device=None, detect_device=False):
    import logging

    opts = {}
    if private:
        url, opts = await seven.pinned(url)
        logging.warning("radar trial_feed_validated")
        if owner_device:
            if not re.fullmatch("[0-9a-f]{64}", owner_device):
                raise ValueError("device_id")
            opts["headers"].update(
                {
                    "x-hwid": owner_device,
                    "x-device-os": "Linux",
                    "x-device-model": "Render server",
                    "User-Agent": "RadarVPN/7.2 (Linux; server)",
                }
            )
    async with httpx.AsyncClient(
        timeout=9, follow_redirects=False, trust_env=False
    ) as c:
        async with c.stream("GET", url, **opts) as r:
            if private:
                logging.warning("radar trial_feed_http_%d", r.status_code)
                if detect_device or owner_device:
                    logging.warning(
                        "radar trial_device requested=%d active=%d limited=%d",
                        r.headers.get("x-hwid-not-supported") == "true",
                        r.headers.get("x-hwid-active") == "true",
                        r.headers.get("x-hwid-max-devices-reached") == "true",
                    )
                    device_check(r.headers, bool(owner_device))
            r.raise_for_status()
            exp, left = quota(r.headers.get("subscription-userinfo", "").lower())
            buf = bytearray()
            async for chunk in r.aiter_bytes():
                if len(buf) + len(chunk) > 1500000:
                    raise ValueError("size")
                buf.extend(chunk)
    if private:
        kind = (
            "html"
            if b"<html" in buf[:500].lower()
            else (
                "json"
                if buf[:1] in (b"[", b"{")
                else "links" if b"://" in buf else "encoded"
            )
        )
        logging.warning("radar trial_format_%s", kind)
    doc = buf.decode("utf-8-sig")
    records = await asyncio.to_thread(private_records, doc, 64)
    if private and not records:
        expanded = await asyncio.to_thread(private_format, doc)
        if expanded != doc and expanded.lstrip().startswith(("{", "proxies:")):
            records = await asyncio.to_thread(private_records, expanded, 64)
    return records, exp, left


async def refresh_feed(snapshot, log):
    """Retry a timed-out GET once. This path cannot reserve or activate an offer."""
    link = snapshot["link"]
    private = pinned_feed(snapshot["source"], link)
    try:
        return await download(link, private)
    except (httpx.ConnectTimeout, httpx.ReadTimeout):
        log("trial_feed_retry")
        await asyncio.sleep(2)
        current = trials.state
        if (
            current.get("generation") != snapshot["generation"]
            or current.get("link") != link
            or current.get("phase") not in ("held", "checking")
            or not rules.get(snapshot["source"], {}).get("auto")
            or trials.expired(current)
        ):
            return None
        return await download(link, private)


async def validate(gen, log=None):
    snapshot = trials.state
    if snapshot.get("generation") != gen:
        return
    if trials.expired(snapshot):
        await trials.finish(gen, phase="expired", reports=[], nodes=[])
        return
    known = {x.get("id") for x in snapshot.get("reports", []) if x.get("id")}
    nodes = sorted(snapshot.get("nodes", []), key=lambda n: identity(n) not in known)
    if not nodes:
        await trials.finish(gen, phase="paused", reports=[])
        return
    async with httpx.AsyncClient(timeout=8) as c:
        direct, _ = await trace(c)
    reports = []
    tested = 0
    want = snapshot.get("country")
    for node in nodes:
        if trials.state.get("generation") != gen or trials.expired(snapshot):
            break
        tested += 1
        try:
            report = await asyncio.wait_for(
                probe(node, direct), 42 if node.get("proto") == "openvpn" else 24
            )
        except Exception as exc:
            if log:
                reason = (
                    str(exc)
                    if type(exc) == ValueError
                    and str(exc)
                    in (
                        "ip",
                        "dns",
                        "youtube",
                        "download",
                        "udp_dns",
                        "core",
                        "startup",
                    )
                    else type(exc).__name__
                )
                log("trial_probe_" + reason)
            continue
        if trials.expired(snapshot):
            await trials.finish(gen, phase="expired", nodes=[], reports=[], link=None)
            return
        if log:
            log("trial_verified_" + str(len(reports) + 1))
        report.update(
            id=identity(node),
            expires=snapshot.get("expires", 0),
            remaining=snapshot.get("remaining", -1),
        )
        # A requested replacement must match the chosen exit before committing.
        if snapshot.get("extra") and want and report.get("country") != want:
            continue
        reports.append(report)
        # A working server freezes the trial. More nodes from this subscription can still be tested.
        await trials.finish(gen, phase="held", reports=reports.copy(), tested=tested)
        if len(reports) >= 6 and (
            not want or any(x["country"] == want for x in reports)
        ):
            break
    await trials.finish(
        gen, phase=("held" if reports else "paused"), reports=reports, tested=tested
    )


async def cycle(sources, allowed, log, persist):
    if trials.state.get("phase") == "unavailable" and secure.remote is not None:
        async with trials.guard:
            if trials.state.get("phase") == "unavailable":
                await trials.load()
    follow = bool(secure.session and await seven.continue_once())
    menu = bool(secure.session and await trials.resume_menu())
    if secure.session and not menu and await trials.inspect_pending():
        log("trial_menu_inspect")
    if secure.session and await trials.resume_delivery():
        log("trial_read_only")
    async with trials.guard:
        old = trials.state
        if (
            old["phase"] == "paused"
            and old.get("reason") != "feed_denied"
            and old.get("nodes")
            and old.get("enabled")
            and not trials.expired(old)
            and old.get("retries", 0) < 2
            and (old.get("source") in sources or old.get("source") == "personal")
        ):
            await trials.commit(
                dict(old, phase="checking", retries=old.get("retries", 0) + 1)
            )
            log("trial_retest_existing")
    s = trials.state
    gen = s.get("generation", 0)
    if s["phase"] not in ("seeking", "held", "checking"):
        return
    if trials.expired(s):
        await trials.finish(gen, phase="expired", reports=[], nodes=[])
        return
    if s["phase"] == "seeking":
        if not secure.session or not s["enabled"] or time.time() - s["since"] > 240:
            await trials.finish(gen, phase="paused")
            return

        # An old chat or changed grant must not monopolise every search round.
        # Only remember skips in this generation and only BEFORE a reservation.
        skipped = set(s.get("skipped", []))

        def options():
            return [
                src
                for src in sources
                if (not s.get("only") or s["only"] == src)
                and src.startswith("bot:")
                and rules.get(src, {}).get("auto")
                and src.casefold() not in skipped
                and trials.eligible(src)
            ]

        if s.get("only") and not options():
            await trials.finish(gen, phase="paused")
            return
        if not options():
            async with discovery.lock:
                pass
            if not options():
                await discovery.search(sources, log, True)
                await trials.finish(gen, round=s.get("round", 0) + 1)
            await persist()
        for src in options():
            if (
                trials.state.get("generation") != gen
                or not trials.eligible(src)
                or time.time() < secure.cooldown
            ):
                break
            try:
                data = await acquire(src, True, allowed)
            except Exception as exc:
                log(
                    "trial_delivery_"
                    + (
                        str(exc)
                        if str(exc)
                        in (
                            "identity",
                            "conditions",
                            "prior_contact",
                            "already_reserved",
                            "not_requested",
                        )
                        else type(exc).__name__
                    )
                )
                if s.get("only") and trials.state["phase"] == "seeking":
                    await trials.finish(gen, phase="paused")
                    return
                if trials.state["phase"] != "seeking":
                    break
                if str(exc) in {
                    "identity",
                    "conditions",
                    "prior_contact",
                    "already_reserved",
                    "permission",
                    "telegram_entity",
                    "telegram_bot",
                    "command",
                }:
                    skipped.add(src.casefold())
                continue
            if trials.state["phase"] != "seeking":
                log("trial_reserved")
                await trials.finish(gen, **data)
                break
            # Empty delivery before reserve means no command could be sent (prior contact
            # or previously claimed provider id). Never fall through after reserve.
            if not data:
                skipped.add(src.casefold())
        if trials.state["phase"] == "seeking" and trials.state.get("generation") == gen:
            if skipped != set(s.get("skipped", [])):
                await trials.finish(gen, skipped=sorted(skipped)[:20])
            if time.time() - s["since"] > 180 or trials.state.get("round", 0) >= 4:
                log("trial_no_match")
                await trials.finish(gen, phase="paused")
            return
    s = trials.state
    if s.get("generation") != gen:
        return
    if s.get("source") == "personal":
        # Personal files have no bot or feed to query. Never use Telegram for them.
        await validate(gen, log)
        return
    if s.get("source") not in sources or not rules.get(s.get("source"), {}).get("auto"):
        await trials.finish(gen, phase="paused", nodes=[], reports=[])
        return
    if s["phase"] == "checking" and not s.get("nodes") and not s.get("link"):
        # Resume only by reading the known bot. Never send another command after an uncertain result.
        if not s.get("enabled"):
            await trials.finish(gen, phase="paused")
            return
        data = await acquire(
            s["source"],
            "membership" if follow and s["source"] == seven.SOURCE else menu,
            allowed,
        )
        if menu:
            log(
                "trial_menu_clicked"
                if trials.state.get("clicked")
                else "trial_menu_skipped"
            )
        await trials.finish(gen, **data)
    elif s.get("link") and s["phase"] in ("held", "checking"):
        src = s["source"]
        if not (
            seven.valid_feed(s["link"])
            if src == seven.SOURCE
            else s["link"] in feeds(src, s["link"], allowed)
        ):
            await trials.finish(gen, phase="paused", reports=[])
            return
        try:
            result = await refresh_feed(s, log)
            if result is None or trials.state.get("generation") != gen:
                return
            nodes, exp, left = result
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 410:
                await trials.finish(
                    gen, phase="expired", nodes=[], reports=[], link=None
                )
                return
            if exc.response.status_code in (401, 403, 404):
                await trials.finish(
                    gen, phase="paused", nodes=[], reports=[], reason="feed_denied"
                )
                return
            raise
        if not nodes and left != 0 and not (exp and exp <= time.time()):
            # Malformed/maintenance pages must not erase a prior subscription.
            log("trial_feed_empty")
            await validate(gen, log)
            return
        await trials.finish(
            gen,
            nodes=list(nodes.values()),
            reason="",
            reports=[
                dict(
                    r,
                    expires=exp or s.get("expires", 0),
                    remaining=left if left >= 0 else s.get("remaining", -1),
                )
                for r in s.get("reports", [])
                if r.get("id") in nodes and time.time() - r.get("checked", 0) < 360
            ],
            expires=exp or s.get("expires", 0),
            remaining=left if left >= 0 else s.get("remaining", -1),
        )
    log("trial_nodes_" + str(len(trials.state.get("nodes", []))))
    await validate(gen, log)
    log("trial_" + trials.state["phase"])
    if trials.state.get("reason"):
        log("trial_reason_" + trials.state["reason"])


def lost_reports(s, now):
    return s.get("phase") == "held" and not any(
        0 <= now - x.get("checked", 0) < 360 for x in s.get("reports", [])
    )


async def worker(*args):
    while True:
        started = time.monotonic()
        trials.wake.clear()
        try:
            async with asyncio.timeout(220):
                await cycle(*args)
        except Exception as exc:
            args[2]("trial_check_" + type(exc).__name__)
            if trials.state["phase"] in ("seeking", "checking") or lost_reports(
                trials.state, time.time()
            ):
                try:
                    await trials.finish(
                        trials.state["generation"], phase="paused", reports=[]
                    )
                except Exception:
                    pass
        try:
            await asyncio.wait_for(
                trials.wake.wait(),
                (
                    35
                    if trials.state["phase"] == "seeking"
                    or (
                        trials.state["phase"] == "paused"
                        and trials.state.get("source")
                        and not trials.state.get("late_read")
                        and not trials.state.get("nodes")
                        and time.time() - trials.state.get("since", 0) < 300
                    )
                    else max(60, 240 - int(time.monotonic() - started))
                ),
            )
        except TimeoutError:
            pass
