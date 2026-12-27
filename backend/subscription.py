"""Private trial acquisition and testing. No access to the public server pool."""

import asyncio, time, re, ssl, httpx
from urllib.parse import urlsplit
from . import trials, secure, adapters, discovery
from .telegram_source import rules, messages
from .probe import trace, probe
from .protocols import identity
from .openvpn import profiles
from . import seven


def private_records(doc, limit=64):
    return profiles(doc) or adapters.records(doc, limit)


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
    link = next(iter(seven.links(doc) if src == seven.SOURCE else allowed(doc)), None)
    if src == seven.SOURCE and isinstance(doc, seven.Delivery) and doc.feed:
        link = doc.feed
    if link:
        extra, exp2, left2 = await download(link, src == seven.SOURCE)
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


async def download(url, private=False):
    import logging

    opts = {}
    if private:
        url, opts = await seven.pinned(url)
        logging.warning("radar trial_feed_validated")
    async with httpx.AsyncClient(
        timeout=9, follow_redirects=False, trust_env=False
    ) as c:
        async with c.stream("GET", url, **opts) as r:
            if private:
                logging.warning("radar trial_feed_http_%d", r.status_code)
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
    return (
        await asyncio.to_thread(private_records, buf.decode("utf-8-sig"), 64),
        exp,
        left,
    )


async def validate(gen, log=None):
    snapshot = trials.state
    if trials.expired(snapshot):
        await trials.finish(gen, phase="expired", reports=[], nodes=[])
        return
    nodes = snapshot.get("nodes", [])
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
        if log:
            log("trial_verified_" + str(len(reports) + 1))
        report.update(
            id=identity(node),
            expires=snapshot.get("expires", 0),
            remaining=snapshot.get("remaining", -1),
        )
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
            and old.get("nodes")
            and old.get("enabled")
            and not trials.expired(old)
            and old.get("retries", 0) < 2
            and old.get("source") in sources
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

        def options():
            return [
                src
                for src in sources
                if (not s.get("only") or s["only"] == src)
                and src.startswith("bot:")
                and rules.get(src, {}).get("auto")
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
                continue
            if trials.state["phase"] != "seeking":
                log("trial_reserved")
                await trials.finish(gen, **data)
                break
        if trials.state["phase"] == "seeking":
            if time.time() - s["since"] > 180 or trials.state.get("round", 0) >= 4:
                log("trial_no_match")
                await trials.finish(gen, phase="paused")
            return
    s = trials.state
    if s.get("generation") != gen:
        return
    if s.get("source") not in sources or not rules.get(s.get("source"), {}).get("auto"):
        await trials.finish(gen, phase="paused", nodes=[], reports=[])
        return
    if s["phase"] == "checking" and not s.get("nodes"):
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
    elif s.get("link") and s["phase"] == "held":
        if not (
            seven.valid_feed(s["link"])
            if s.get("source") == seven.SOURCE
            else allowed(s["link"])
        ):
            await trials.finish(gen, phase="paused", reports=[])
            return
        nodes, exp, left = await download(s["link"], s.get("source") == seven.SOURCE)
        await trials.finish(
            gen,
            nodes=list(nodes.values()),
            expires=exp or s.get("expires", 0),
            remaining=left if left >= 0 else s.get("remaining", -1),
        )
    log("trial_nodes_" + str(len(trials.state.get("nodes", []))))
    await validate(gen, log)
    log("trial_" + trials.state["phase"])
    if trials.state.get("reason"):
        log("trial_reason_" + trials.state["reason"])


async def worker(*args):
    while True:
        trials.wake.clear()
        try:
            async with asyncio.timeout(220):
                await cycle(*args)
        except Exception as exc:
            args[2]("trial_check_" + type(exc).__name__)
            if trials.state["phase"] in ("seeking", "checking"):
                try:
                    await trials.finish(trials.state["generation"], phase="paused")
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
                    else 240
                ),
            )
        except TimeoutError:
            pass
