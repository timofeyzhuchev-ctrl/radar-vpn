"""Bounded Telegram formats. Parsing cannot send messages, click or fetch URLs."""

import re
from urllib.parse import unquote, urlsplit

COMMANDS = (
    "/free_trial",
    "/trial",
    "/get_free",
    "/free",
    "/get_trial",
    "/start_trial",
    "/trial_vpn",
    "/free_vpn",
    "/test_vpn",
    "/get_test",
    "/free_test",
    "/test_free",
    "/trial_access",
    "/get_free_trial",
    "/start_free_trial",
    "/get_trial_vpn",
    "/free_trial_vpn",
    "/activate_free_trial",
    "/try_free",
    "/start",
)

LABEL = re.compile(
    r"(?:(?:получить|взять|начать|активировать|забрать|попробовать) )?"
    r"(?:vpn бесплатно|бесплатн(?:ый|ая|ые) (?:тест|доступ|пробник|vpn|впн|подписка)|"
    r"пробник бесплатно|бесплатно на [1-9]\d? (?:день|дня|дней|суток)|"
    r"[1-9]\d? (?:день|дня|дней|суток|часа|часов) бесплатно|"
    r"(?:пробный|тестовый) (?:доступ|период) бесплатно)"
    r"|(?:try (?:vpn )?for free|(?:get |activate |start |claim )?(?:[1-9]\d?[- ]days? )?free (?:vpn|access|test|trial|vpn trial))"
    r"|(?:(?:включить|получить|активировать|запустить|попробовать) )?(?:тест|vpn|впн|пробник|пробный доступ) (?:на )?[1-9][0-9]? (?:час|часа|часов|день|дня|дней|суток) бесплатно"
    r"|(?:try|activate|claim|get|start) (?:a )?(?:free (?:vpn )?trial (?:for )?[1-9][0-9]? (?:hours?|days?)|[1-9][0-9]?[- ](?:hour|day)s? free (?:vpn )?trial)"
    r"|(?:(?:получить|включить|активировать|забрать|попробовать) )?(?:бесплатный )?(?:пробный vpn|тестовый vpn|пробник|впн|vpn|тестовый доступ|пробную подписку) (?:на )?[1-9][0-9]? (?:ч|час|часа|часов|день|дня|дней|сутки|суток) бесплатно"
    r"|(?:попробовать|протестировать) (?:vpn|впн) бесплатно(?: на [1-9][0-9]? (?:день|дня|дней|часа|часов))?"
    r"|(?:try|test) (?:vpn )?free for [1-9][0-9]? (?:hours?|days?)"
    r"|(?:ücretsiz deneme|kostenlos testen|prueba gratis|essai gratuit|безкоштовний пробний період|спробувати безкоштовно)"
)
RISK = re.compile(
    r"(?:\b(?:pay|paid|payment|buy|renew|card|invoice|price|order|premium|subscribe|checkout|login|captcha|stars|usd|rub|eur|confirm|verify|join)\b|"
    r"автоспис|платёж|введи карту|[₺£¥]|\b(?:billing|autor(enew|enewal)|payment|deposit|bank|purchase|verification|debit|charge|credit|iban|kostenpflichtig|ödeme|pago|paiement)\b|оплат|покуп|купить|автопрод|продлить|подтвер|капч|подпиш|приглас|банковск|тариф|авториз|рубл|(?:^|\W)платн|[₽$€⭐])",
    re.I,
)
SCHEMES = (
    "trojan://",
    "ss://",
    "vless://",
    "vmess://",
    "hysteria2://",
    "hy2://",
    "https://",
)


def unwrap(text):
    """Only unbox data. No launch, app login or redirected HTTP request."""
    if not isinstance(text, str) or len(text) > 98304:
        return ""
    text = text.strip()
    if text.startswith(SCHEMES):
        return text
    prefix = re.match(
        r"(?i)^(?:happ://add/|v2raytun://import/|v2rayng://install-config\?url=|clash://install-config\?url=|sing-box://import-remote-profile\?url=|streisand://import/)(.+)$",
        text,
    )
    if not prefix:
        return ""
    data = prefix[1]
    if not data.startswith(SCHEMES):
        data = unquote(data)
    if data.startswith(SCHEMES) and not re.search(r'[\s<>"\\]', data):
        return data
    return ""


def feed_scope(prefix):
    """An admin can bind one HTTPS directory to one specific bot, never an arbitrary host from chat."""
    try:
        url = urlsplit(prefix)
        return bool(
            len(prefix) <= 256
            and url.scheme == "https"
            and url.netloc == url.hostname
            and re.fullmatch(r"(?:[a-z0-9-]+\.)+[a-z]{2,24}", url.netloc)
            and re.fullmatch(r"/(?:[a-zA-Z0-9_-]+/){1,5}", url.path)
            and not url.query
            and not url.fragment
            and prefix == url.geturl()
            and not re.search(
                "checkout|invoice|login|payment|purchase|auth|buy", prefix, re.I
            )
        )
    except (ValueError, TypeError):
        return False


def scoped(text, prefix):
    from .seven import valid_feed

    if not prefix or not feed_scope(prefix):
        return []
    return list(
        dict.fromkeys(
            url
            for url in re.findall(r'https://[^\s<>"\x27]+', text)
            if url.startswith(prefix)
            and valid_feed(url)
            and re.fullmatch(
                r"[a-zA-Z0-9_~=-]+(?:/[a-zA-Z0-9_~=-]+)*/?(?:\?[a-zA-Z0-9_~=&+-]+)?",
                url[len(prefix) :],
            )
        )
    )[:3]


class Delivery(str):
    def __new__(cls, items):
        parts = tuple(x for x in items if x)
        result = super().__new__(cls, "\n".join(parts))
        result.parts = parts
        return result
