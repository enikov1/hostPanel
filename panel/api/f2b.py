# -*- coding: utf-8 -*-
"""API: автобан fail2ban — настройки, баны, кандидаты, события."""
from ..context import CTX
from ..core import f2b
from .router import get, post, ok, err, done


@get("/api/fail2ban")
def status_api(handler, qs):
    data = f2b.status()
    try:
        data["client_ip"] = handler._client_ip()
    except Exception:  # noqa: BLE001 — подсказка, не критична
        data["client_ip"] = ""
    return ok(**data)


@post("/api/fail2ban/save")
def save_api(handler, body):
    settings, error = f2b.validate_settings(body)
    if error:
        return err(error)
    okc, message = f2b.save_settings(settings)
    if not okc:
        return err(message)
    text = "Настройки автобана сохранены"
    if message:
        text += " (%s)" % message
    return done(text)


@post("/api/fail2ban/ban")
def ban_api(handler, body):
    okc, message = f2b.ban(body.get("ip"), body.get("seconds") or 86400,
                           body.get("reason") or "")
    if not okc:
        return err(message)
    return done(message)


@post("/api/fail2ban/unban")
def unban_api(handler, body):
    okc, message = f2b.unban(body.get("ip"),
                             body.get("jail") or f2b.JAIL)
    if not okc:
        return err(message)
    return done(message)


@post("/api/fail2ban/unban_all")
def unban_all_api(handler, body):
    okc, message = f2b.unban_all()
    if not okc:
        return err(message)
    return done(message)


@get("/api/fail2ban/candidates")
def candidates_api(handler, qs):
    def one(name, default=None):
        values = qs.get(name)
        return values[0] if values else default

    try:
        hours = int(one("hours", "24"))
    except (TypeError, ValueError):
        return err("часы: ожидается число")
    if not 1 <= hours <= 168:
        return err("часы: допустимо от 1 до 168")
    try:
        limit = int(one("limit", "50"))
    except (TypeError, ValueError):
        return err("лимит: ожидается число")
    site_id = None
    raw_site = one("site")
    if raw_site not in (None, ""):
        try:
            site_id = int(raw_site)
        except (TypeError, ValueError):
            return err("site: ожидается число")
        if not CTX.store.find_site(site_id):
            return err("сайт не найден", 404)
    return ok(candidates=f2b.candidates(hours, site_id, limit))


@get("/api/fail2ban/ban-detail")
def ban_detail_api(handler, qs):
    """Что именно совпало в логе для авто-бана (по запросу из UI)."""
    def one(name, default=None):
        values = qs.get(name)
        return values[0] if values else default

    ip = (one("ip", "") or "").strip()
    jail = (one("jail", f2b.JAIL) or f2b.JAIL).strip()
    try:
        hours = int(one("hours", "24"))
    except (TypeError, ValueError):
        return err("часы: ожидается число")
    if not 1 <= hours <= 168:
        return err("часы: допустимо от 1 до 168")
    if jail not in (f2b.JAIL, f2b.PANEL_JAIL, *f2b.MANUAL_JAILS):
        return err("неизвестный jail")
    if not ip:
        # без IP — пустой ответ: GET-маршрут должен проходить smoke-тест
        return ok(ip="", jail=jail, found=False,
                  reason="IP не указан", count=0)
    data = f2b.ban_detail(ip, jail, hours)
    if data is None:
        return err("некорректный IP-адрес")
    return ok(**data)
