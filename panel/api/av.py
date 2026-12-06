# -*- coding: utf-8 -*-
"""API: антивирус файлов сайта (ClamAV)."""
from ..context import CTX
from ..core import av
from .router import get, post, ok, err


@get("/api/av/status")
def av_status(handler, qs):
    """Статус ClamAV + текущая задача + последний результат сайта."""
    raw = qs.get("site_id", [""])[0]
    site = None
    if raw not in ("", None):
        try:
            sid = int(raw)
        except (TypeError, ValueError):
            return err("site_id: ожидается число")
        site = CTX.store.find_site(sid)
        if not site:
            return err("сайт не найден", 404)
    return ok(**av.status(site))


@get("/api/av/task")
def av_task(handler, qs):
    """Лёгкий опрос фоновой проверки без чтения версии ClamAV."""
    return ok(task=av.task_status())


@post("/api/av/scan")
def av_scan(handler, body):
    site = CTX.store.find_site(body.get("id"))
    if not site:
        return err("сайт не найден", 404)
    okc, message = av.start_scan(site)
    if not okc:
        return err(message, 409 if "уже выполняется" in message else 400)
    CTX.store.log_action("Антивирус: запущена проверка %s"
                         % site["domain"])
    return ok(message=message, task=av.task_status())
