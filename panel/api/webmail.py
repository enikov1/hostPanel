# -*- coding: utf-8 -*-
"""API: бесплатные веб-клиенты почты (SnappyMail / Roundcube)."""
from ..core import webmail as wm
from .router import get, post, ok, err


@get("/api/webmail")
def webmail_status(handler, qs):
    return ok(**wm.status())


@post("/api/webmail/install")
def webmail_install(handler, body):
    okc, msg = wm.install(str(body.get("site") or ""),
                          str(body.get("client") or ""))
    if not okc:
        return err(msg)
    return ok(message=msg)


@post("/api/webmail/remove")
def webmail_remove(handler, body):
    okc, msg = wm.remove(str(body.get("site") or ""))
    if not okc:
        return err(msg)
    return ok(message=msg)


@post("/api/webmail/access")
def webmail_access(handler, body):
    okc, data = wm.access(str(body.get("site") or ""))
    if not okc:
        return err(data, 404)
    return ok(**data)
