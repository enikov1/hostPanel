# -*- coding: utf-8 -*-
"""Определение Cloudflare-прокси по DNS.

Если домен proxied через Cloudflare, его A-записи указывают на адреса
Cloudflare, а не на сервер. Проверка чисто сетевая (DNS), без HTTP, и не
затрагивает сайты: результат только помечает сайт в панели.
"""
import ipaddress
import socket

# официальные диапазоны Cloudflare (IPv4 + IPv6); список стабилен, но
# при изменениях Cloudflare его достаточно дополнить
CF_NETWORKS = [
    "173.245.48.0/20", "103.21.244.0/22", "103.22.200.0/22",
    "103.31.4.0/22", "141.101.64.0/18", "108.162.192.0/18",
    "190.93.240.0/20", "188.114.96.0/20", "197.234.240.0/22",
    "198.41.128.0/17", "162.158.0.0/15", "104.16.0.0/13",
    "104.24.0.0/14", "172.64.0.0/13", "131.0.72.0/22",
    "2400:cb00::/32", "2606:4700::/32", "2803:f800::/32",
    "2405:b500::/32", "2405:8100::/32", "2a06:98c0::/29",
    "2c0f:f248::/32",
]
_NETS = []
for _n in CF_NETWORKS:
    try:
        _NETS.append(ipaddress.ip_network(_n))
    except ValueError:
        pass


def _looks_cloudflare(ip):
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False
    return any(addr in net for net in _NETS)


def is_cloudflare_ip(ip):
    """IP принадлежит официальным диапазонам Cloudflare (edge, не клиент)."""
    return _looks_cloudflare(ip)


def is_cloudflare(domain):
    """True, если A-записи домена принадлежат Cloudflare."""
    domain = (domain or "").strip().lower()
    if not domain:
        return False
    try:
        infos = socket.getaddrinfo(domain, 80, socket.AF_INET)
    except (socket.gaierror, OSError):
        return False
    ips = {info[4][0] for info in infos if info[4]}
    return bool(ips) and all(_looks_cloudflare(ip) for ip in ips)


def detect_sites(sites, limit=20):
    """Проставляет site["cdn"]/["cdn_checked"] для ещё не проверенных.

    Возвращает True, если что-то изменилось (нужно сохранить state).
    """
    changed = False
    checked = 0
    for s in sites:
        if s.get("cdn_checked") or checked >= limit:
            continue
        checked += 1
        cf = is_cloudflare(s.get("domain") or "")
        s["cdn"] = "cloudflare" if cf else ""
        s["cdn_checked"] = True
        changed = True
    return changed
