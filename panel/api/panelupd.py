# -*- coding: utf-8 -*-
"""Маршруты обновления панели с GitHub."""
from .router import get, post, ok, err
from ..context import CTX
from ..core import panelupdate


@get("/api/panel/update")
def panel_update_status(handler, qs):
    """Текущая/последняя версия, доступность обновления, лог задачи.

    ?force=1 — обойти 5-минутный кеш проверки (кнопка «Проверить»).
    """
    force = (qs.get("force", ["0"])[0] or "").lower() in ("1", "true", "yes")
    return panelupdate.status(force=force)


@post("/api/panel/update/run")
def panel_update_run(handler, body):
    """Запуск обновления в фоне (демо-режим запрещён)."""
    okr, message = panelupdate.run_update()
    if not okr:
        return err(message, 400)
    return ok(message=message)
