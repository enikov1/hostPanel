# -*- coding: utf-8 -*-
"""API: антивирус файлов сайта (ClamAV)."""
from ..context import CTX
from ..core import av
from .router import get, post, ok, err


@get("/api/av/status")
def av_status(handler, qs):
    return ok(**av.status())


@post("/api/av/scan")
def av_scan(handler, body):
    site = CTX.store.find_site(body.get("id"))
    if not site:
        return err("сайт не найден", 404)
    jid, e = av.start_scan(site)
    if e:
        return err(e, 400)
    CTX.store.log_action("Антивирус: запущена проверка %s"
                         % site["domain"])
    return ok(job_id=jid, message="проверка запущена")
