# -*- coding: utf-8 -*-
"""Известные поисковые роботы: UA-шаблоны и человекочитаемые имена.

Список используется и в fail2ban-фильтре (ignoreregex), и в статистике
(пометка «робот» рядом с IP). Проверка только по User-Agent: подделка UA
позволяет обойти автобан, но WAF такие запросы всё равно блокирует.
"""
import functools
import re

GOOD_BOT_UA = (
    "googlebot|google-inspectiontool|storebot-google|googleother"
    "|bingbot|bingpreview|adidxbot|duckduckbot|yandexbot|yandeximages"
    "|baiduspider|applebot|sogou|exabot|ia_archiver|slurp|qwantify"
    "|seznambot|facebookexternalhit|twitterbot|linkedinbot"
    "|pinterestbot|telegrambot|whatsapp|discordbot"
    "|gptbot|claudebot|claude-web|perplexitybot|ccbot|bytespider"
    "|amazonbot|petalbot"
)
GOOD_BOT_RE = re.compile(r"(?i)(?P<bot>%s)" % GOOD_BOT_UA)

_BOT_NAMES = {
    "googlebot": "Googlebot",
    "google-inspectiontool": "Google Inspect",
    "storebot-google": "Storebot-Google",
    "googleother": "GoogleOther",
    "bingbot": "Bingbot",
    "bingpreview": "BingPreview",
    "adidxbot": "AdIdxBot",
    "duckduckbot": "DuckDuckBot",
    "yandexbot": "YandexBot",
    "yandeximages": "YandexImages",
    "baiduspider": "Baiduspider",
    "applebot": "Applebot",
    "sogou": "Sogou",
    "exabot": "Exabot",
    "ia_archiver": "IA Archiver",
    "slurp": "Slurp",
    "qwantify": "Qwantify",
    "seznambot": "SeznamBot",
    "facebookexternalhit": "Facebook",
    "twitterbot": "Twitterbot",
    "linkedinbot": "LinkedInBot",
    "pinterestbot": "Pinterest",
    "telegrambot": "Telegram",
    "whatsapp": "WhatsApp",
    "discordbot": "Discord",
    "gptbot": "GPTBot",
    "claudebot": "ClaudeBot",
    "claude-web": "Claude-Web",
    "perplexitybot": "PerplexityBot",
    "ccbot": "CCBot",
    "bytespider": "Bytespider",
    "amazonbot": "Amazonbot",
    "petalbot": "PetalBot",
}


@functools.lru_cache(maxsize=512)
def bot_name(ua):
    """Имя поискового робота по User-Agent или пустая строка."""
    m = GOOD_BOT_RE.search(ua or "")
    if not m:
        return ""
    token = m.group("bot").lower()
    return _BOT_NAMES.get(token, token.capitalize())
