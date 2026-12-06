# -*- coding: utf-8 -*-
"""API: IP-адреса сервера — список, сведения, IP по умолчанию."""
from ..context import CTX
from ..core import ips as ips_mod
from ..core import geo
from .router import get, post, ok, err, done


@get("/api/ips")
def ips_list(handler, qs):
    """Все IP сервера: роль, владелец, использование сайтами, пулы."""
    data = ips_mod.list_all()
    for row in data.get("ips") or []:
        row["ip_info"] = geo.decorate(row.get("ip") or "")
    return ok(**data)


@post("/api/ips/save")
def ips_save(handler, body):
    """Создать или изменить сведения об IP (включая NAT и пул)."""
    okc, msg = ips_mod.save_meta(body)
    if not okc:
        return err(msg, 400)
    return done(msg)


@post("/api/ips/default")
def ips_default(handler, body):
    """IP по умолчанию для новых сайтов."""
    okc, msg = ips_mod.set_default(body.get("ip"))
    if not okc:
        return err(msg, 400)
    return done(msg)


@post("/api/ips/delete")
def ips_delete(handler, body):
    """Удаление ручной записи IP (локальный адрес оставляет интерфейс)."""
    okc, msg = ips_mod.remove_meta(body.get("ip"))
    if not okc:
        return err(msg, 400)
    return done(msg)
