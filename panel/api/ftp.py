# -*- coding: utf-8 -*-
"""API: FTP-аккаунты (Pure-FTPd)."""
from ..core import ftp
from ..context import CTX
from .router import get, post, ok, err, done


@get("/api/ftp")
def ftp_list(handler, qs):
    return ok(**ftp.list_all())


@post("/api/ftp/accounts/save")
def ftp_save(handler, body):
    okc, msg = ftp.save_account(body)
    if not okc:
        return err(msg, 400)
    CTX.store.log_action("FTP: " + msg)
    CTX.store.save()
    return ok(message=msg)


@post("/api/ftp/accounts/delete")
def ftp_delete(handler, body):
    okc, msg = ftp.delete_account(body.get("id"))
    if not okc:
        return err(msg, 400)
    return done("FTP: " + msg)


@post("/api/ftp/ports")
def ftp_ports(handler, body):
    okc, msg = ftp.open_ports()
    if not okc:
        return err(msg, 500)
    return done(msg)
