# -*- coding: utf-8 -*-
"""API: HTTPS панели — Let's Encrypt-сертификат на публичный IP."""
from ..core import panelcert
from .router import get, post, ok, err, done


@get("/api/panel/cert")
def cert_status(handler, qs):
    return ok(**panelcert.status())


@get("/api/panel/cert/task")
def cert_task(handler, qs):
    return ok(task=panelcert.task_status())


@post("/api/panel/cert/enable")
def cert_enable(handler, body):
    dry = bool(body.get("dry_run"))
    force = bool(body.get("force"))
    okc, message = panelcert.start_enable(dry_run=dry, force=force)
    if not okc:
        return err(message)
    text = ("Проверка certbot запущена" if dry
            else "Выпуск сертификата Let's Encrypt запущен")
    return done(text)


@post("/api/panel/cert/renew")
def cert_renew(handler, body):
    okc, message = panelcert.start_renew(force=bool(body.get("force")))
    if not okc:
        return err(message)
    return done("Проверка продления сертификата панели запущена")


@post("/api/panel/cert/reset")
def cert_reset(handler, body):
    okc, message = panelcert.start_reset()
    if not okc:
        return err(message)
    return done("Возврат к самоподписанному сертификату запущен")
