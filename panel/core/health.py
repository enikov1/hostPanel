# -*- coding: utf-8 -*-
"""Живучесть сайтов: фоновые HTTP-проверки, uptime %, инциденты,
история занятого места (для графика роста)."""
import datetime as dt
import ipaddress
import os
import secrets
import socket
import threading
import time
import urllib.error
import urllib.request

from ..context import CTX, STATE_LOCK, run, have
from .. import config, utils

# замер места не чаще, чем раз в 6 часов; храним 90 точек (~3 недели)
DISK_PERIOD = 6 * 3600
DISK_KEEP = 90


def _health_data(domain):
    # STATE_LOCK: health-поток и HTTP-потоки иначе могут одновременно
    # менять вложенные словари, а save() в это время сериализует state
    with STATE_LOCK:
        return CTX.store.data.setdefault("health", {}).setdefault(
            domain, {"checks": [], "incidents": []})


def snapshot_disk(site):
    """Записывает точку размера папки сайта в историю (если пора)."""
    with STATE_LOCK:   # мутация state + save — только под общим замком
        h = _health_data(site["domain"])
        hist = h.setdefault("disk", [])
        now = utils.now_str()          # "2026-11-03 12:00:00"
        if hist:
            try:
                last = dt.datetime.strptime(hist[-1]["t"], "%Y-%m-%d %H:%M:%S")
                if (dt.datetime.now() - last).total_seconds() < DISK_PERIOD:
                    return
            except ValueError:
                pass
        docroot = site.get("docroot") or ""
        if not os.path.isabs(docroot):
            docroot = os.path.join(CTX.home, docroot)
        size = utils.dir_size(docroot)
        hist.append({"t": now, "mb": round(size / 1024 / 1024, 1)})
        del hist[:-DISK_KEEP]
        CTX.store.save()


def _server_public_ip():
    """Первый публичный IPv4 сервера (для проверки через внешний адрес)."""
    import ipaddress
    code, out, _ = run(["hostname", "-I"], timeout=10)
    for ip in (out or "").split():
        if ":" in ip:
            continue
        try:
            addr = ipaddress.ip_address(ip)
        except ValueError:
            continue
        if addr.is_private or addr.is_loopback or addr.is_link_local or \
                addr.is_reserved or addr.is_multicast:
            continue
        return ip
    return ""


def _site_check_ip(site):
    """IP, на котором реально слушает сайт.

    Если сайт привязан к конкретному адресу (listen <ip>:80), проверка
    через 127.0.0.1 попадает в default server и даёт 404 — именно из-за
    этого сайт с выбранным IP выглядел «недоступным». Для сайтов без
    привязки проверяем 127.0.0.1 (listen 80 слушает все интерфейсы).
    """
    from . import ips
    bound = ips.bind_ip((site or {}).get("ip"))
    return bound or "127.0.0.1"


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Не ходим по редиректам в проверке живучести.

    Локальный nginx часто отвечает 301/302 на HTTPS. Раньше urlopen шёл
    по этому редиректу на публичный домен (Cloudflare) и мог упасть по
    таймауту/IPv6 — сайт при этом работал, а панель показывала «HTTP —».
    Для доступности достаточно самого факта ответа origin.
    """

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _health_opener():
    # без прокси из окружения и без автоматических редиректов
    return urllib.request.build_opener(
        urllib.request.ProxyHandler({}), _NoRedirect())


def _host_public_ok(host, scheme):
    """SSRF-защита публичной проверки: только http(s), только публичный
    домен. Все адреса, в которые резолвится имя, должны быть глобальными
    (не localhost/private/reserved/link-local/multicast)."""
    if scheme not in ("http", "https") or not utils.valid_domain(host):
        return False
    try:
        infos = socket.getaddrinfo(host, 443 if scheme == "https" else 80,
                                   proto=socket.IPPROTO_TCP)
    except (socket.gaierror, OSError):
        return False
    if not infos:
        return False
    for info in infos:
        try:
            addr = ipaddress.ip_address(info[4][0])
        except (ValueError, IndexError, TypeError):
            return False
        if not addr.is_global:
            return False
    return True


def _public_probe(site, lenient=False):
    """Проверка через публичный домен (то, что видят посетители).

    lenient=True для Cloudflare: 4xx (WAF/челлендж) считаем живым сайтом,
    5xx — падением, кроме Cloudflare-челленджа (cf-mitigated).
    Возвращает None, если запрос не удался (тогда вызывающий проверяет
    origin локально).
    """
    host = (site.get("domain") or "").strip().lower()
    ssl_kind = str((site.get("ssl") or {}).get("kind") or "none")
    schemes = ("https",) if ssl_kind not in ("", "none") else \
        ("http", "https")
    for scheme in schemes:
        if not _host_public_ok(host, scheme):
            continue
        url = "%s://%s/" % (scheme, host)
        req = urllib.request.Request(url, headers={
            "User-Agent": "Mozilla/5.0 (compatible; HostPanelHealth/%s; "
                          "+https://github.com/enikov1/hostPanel)"
                          % config.VERSION,
            "Accept": "*/*",
            "Cache-Control": "no-cache",
        })
        t0 = time.time()
        try:
            resp = _health_opener().open(req, timeout=10)
            code = resp.status
            resp.close()
            return {"ok": (code < 500 if lenient else code < 400),
                    "code": code,
                    "ms": max(1, int((time.time() - t0) * 1000)),
                    "via": "public"}
        except urllib.error.HTTPError as e:
            code = e.code
            try:
                mitig = (e.headers.get("cf-mitigated") or "").lower()
            except Exception:  # noqa: BLE001
                mitig = ""
            try:
                e.close()
            except Exception:  # noqa: BLE001
                pass
            if code in (520, 521, 522, 523, 524, 525, 526, 527, 530):
                ok = False          # Cloudflare не достучался до origin
            elif 500 <= code < 600:
                ok = bool(mitig)    # JS-челлендж Cloudflare — edge жив
            else:
                ok = lenient or code < 400
            return {"ok": ok, "code": code,
                    "ms": max(1, int((time.time() - t0) * 1000)),
                    "via": "public"}
        except Exception:  # noqa: BLE001 — пробуем следующий вариант
            continue
    return None


def _check_via_ip(site, ip):
    """Проверка через публичный IP сервера с Host-заголовком: ловит
    «nginx не слушает / файрвол закрыл порт 80», что не видно при
    проверке через 127.0.0.1. Редиректы не преследуем: 3xx — уже ответ."""
    url = "http://%s/" % ip
    req = urllib.request.Request(
        url, headers={"Host": site["domain"],
                      "User-Agent": "HostPanel/health-external"})
    t0 = time.time()
    try:
        resp = _health_opener().open(req, timeout=10)
        code = resp.status
        resp.close()
        ok = code < 400
    except urllib.error.HTTPError as e:
        code = e.code
        ok = code < 400
        try:
            e.close()
        except Exception:  # noqa: BLE001
            pass
    except Exception:  # noqa: BLE001
        code, ok = 0, False
    return {"ok": ok, "code": code,
            "ms": max(1, int((time.time() - t0) * 1000))}


def _probe_origin(site, check_ip):
    """Проверка локального nginx (origin) без следования редиректам."""
    url = "http://%s/" % check_ip
    req = urllib.request.Request(
        url, headers={"Host": site["domain"], "User-Agent": "HostPanel/health"})
    entry = {"ok": False, "code": 0, "ms": 0, "via": "origin"}
    t0 = time.time()
    try:
        resp = _health_opener().open(req, timeout=10)
        entry["code"] = resp.status
        entry["ok"] = resp.status < 400
        resp.close()
    except urllib.error.HTTPError as e:
        entry["code"] = e.code
        entry["ok"] = e.code < 400  # 301/302 на HTTPS — origin живой
        try:
            e.close()
        except Exception:  # noqa: BLE001
            pass
    except Exception as e:  # noqa: BLE001 — любая сетевая ошибка
        entry["code"] = 0
        entry["ok"] = False
        entry["error"] = "%s: %s" % (type(e).__name__, str(e)[:120])
    entry["ms"] = max(1, int((time.time() - t0) * 1000))
    return entry


def check_site(site):
    """Одна проверка сайта. Считает код ответа и время.
    Отключённый сайт = не работает."""
    h = _health_data(site["domain"])
    entry = {"t": utils.now_str(), "ok": False, "ms": 0, "code": 0}
    if not site.get("enabled"):
        entry["code"] = 0
        _record(h, entry, site)
        return entry
    if CTX.demo:
        import random
        from .demo_reliability import DEMO_RELIABILITY
        rel = DEMO_RELIABILITY.get(site["domain"], 0.99)
        ok = random.random() < rel
        entry.update({"ok": ok, "ms": random.randint(12, 240) if ok else 0,
                      "code": 200 if ok else 502})
        _record(h, entry, site)
        return entry
    check_ip = _site_check_ip(site)
    cdn = site.get("cdn") == "cloudflare"
    # Cloudflare: сначала смотрим то же, что видит посетитель. Origin
    # может быть намеренно закрыт файрволом (только IP Cloudflare).
    if cdn:
        pub = _public_probe(site, lenient=True)
        if pub:
            entry.update(pub)
    if not entry.get("via"):
        entry.update(_probe_origin(site, check_ip))
        # Нет ответа от origin (чужой IP/файрвол) — пробуем публичный
        # домен. Для Cloudflare уже пробовали выше, не дублируем.
        if entry.get("code") == 0 and not cdn:
            pub = _public_probe(site, lenient=False)
            if pub and pub.get("ok"):
                entry.update(pub)
                entry["via"] = "public-fallback"
    # параллельная проверка через публичный IP (не в демо).
    # Для Cloudflare-сайтов прямой IP может быть намеренно закрыт
    # файрволом (доступ только через Cloudflare) — не считаем это сбоем.
    if not CTX.demo and not cdn:
        ip = _server_public_ip()
        if ip and ip != check_ip:
            try:
                entry["ext"] = _check_via_ip(site, ip)
            except Exception:  # noqa: BLE001
                entry["ext"] = None
    _record(h, entry, site)
    return entry


def _record(h, entry, site):
    # мутация state + save под общим STATE_LOCK: HealthThread — отдельный
    # поток, без лока json.dump в save() может увидеть мутируемый dict
    notify_msg = None
    with STATE_LOCK:
        h["checks"].append(entry)
        h["checks"] = h["checks"][-2016:]
        if not entry["ok"]:
            if not h["incidents"] or h["incidents"][0].get("end"):
                h["incidents"].insert(0, {"start": entry["t"], "end": "",
                                          "code": entry["code"]})
                notify_msg = ("Сайт %s недоступен (HTTP %s)"
                              % (site["domain"],
                                 entry["code"] or "нет связи"))
                CTX.store.notify(notify_msg, "error")
        else:
            if h["incidents"] and not h["incidents"][0].get("end"):
                h["incidents"][0]["end"] = entry["t"]
                notify_msg = "Сайт %s снова доступен" % site["domain"]
                CTX.store.notify(notify_msg, "ok")
        CTX.store.save()
    if not notify_msg:
        return
    if entry["ok"]:
        _external(notify_msg, "Сайт восстановился.")
    else:
        _external(notify_msg, "Сайт упал. Панель продолжит проверять его "
                              "каждые %d секунд." % int(
                                  CTX.store.data["settings"].get(
                                      "health_interval", 60) or 60))


def _external(title, text):
    """Дублирует инцидент во внешние каналы (e-mail/Telegram)."""
    try:
        from . import notify
        if notify.configured():
            notify.send_event("site_recover" if "восстановился" in title
                              else "site_down",
                              "HostPanel: " + title, text)
    except Exception as e:  # noqa: BLE001 — доставка не должна ломать поток
        utils.log("Notify: %s" % e)


def uptime_pct(domain, hours=24):
    """Процент успешных проверок за период."""
    h = CTX.store.data.get("health", {}).get(domain)
    if not h or not h.get("checks"):
        return None
    since = dt.datetime.now() - dt.timedelta(hours=hours)
    total = ok = 0
    for ch in h["checks"]:
        try:
            t = dt.datetime.strptime(ch["t"][:19], "%Y-%m-%d %H:%M:%S")
        except ValueError:
            continue
        if t < since:
            continue
        total += 1
        if ch.get("ok"):
            ok += 1
    if not total:
        return None
    return round(ok * 100.0 / total, 2)


def site_report(site):
    """Сводка живучести для UI."""
    h = CTX.store.data.get("health", {}).get(site["domain"],
                                             {"checks": [], "incidents": []})
    checks = h.get("checks", [])[-288:]  # сутки при интервале 5 мин
    return {
        "uptime_24h": uptime_pct(site["domain"], 24),
        "uptime_7d": uptime_pct(site["domain"], 24 * 7),
        "last": checks[-1] if checks else None,
        "incidents": (h.get("incidents") or [])[:10],
        "series": [{"t": c["t"][11:16], "ok": 1 if c.get("ok") else 0,
                    "ms": c.get("ms", 0)} for c in checks[-120:]],
        "avg_ms": (sum(c.get("ms", 0) for c in checks) // len(checks))
        if checks else 0,
    }


def _watch_fail2ban():
    """Security-уведомления: новые баны fail2ban (панель и сайты) —
    сравниваем текущий список с прошлым в state."""
    if not CTX.store.data["settings"].get("notify", {}).get(
            "security", {}).get("enabled"):
        return
    if not have("fail2ban-client"):
        return
    from . import f2b
    current = set(f2b.all_banned_ips())
    # ручной бан админ сделал сам — уведомлять его об этом не нужно
    manual = set(f2b.manual_ips())
    with STATE_LOCK:
        prev = set(CTX.store.data.setdefault("security_watch", {})
                   .get("banned", []))
        new = current - prev - manual
        if current != prev:
            CTX.store.data.setdefault("security_watch", {})[
                "banned"] = sorted(current)
            CTX.store.save()
    if new:
        CTX.store.notify("Fail2ban: новые блокировки: %s"
                         % ", ".join(sorted(new)[:8]), "warn")
        try:
            from . import notify
            notify.send_event("security", "HostPanel: fail2ban",
                        "Новые блокировки: %s" % ", ".join(sorted(new)[:8]))
        except Exception as e:  # noqa: BLE001
            utils.log("notify fail2ban: %s" % e)


class HealthThread(threading.Thread):
    """Фоновый поток: периодически проверяет все включённые сайты."""

    def __init__(self):
        super().__init__(daemon=True, name="hostpanel-health")
        self._stop = threading.Event()

    def run(self):
        import time
        while not self._stop.is_set():
            try:
                interval = int(CTX.store.data["settings"].get(
                    "health_interval", 60) or 60)
            except (TypeError, ValueError):
                interval = 60
            interval = max(15, min(3600, interval))
            try:
                for site in list(CTX.store.data.get("sites", [])):
                    if site.get("enabled"):
                        check_site(site)
                        snapshot_disk(site)
            except Exception as e:  # noqa: BLE001
                utils.log("Health-check: %s" % e)
            # security-уведомления: новые баны fail2ban
            try:
                _watch_fail2ban()
            except Exception as e:  # noqa: BLE001
                utils.log("fail2ban watch: %s" % e)
            self._stop.wait(interval)

    def stop(self):
        self._stop.set()
