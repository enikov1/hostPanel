# -*- coding: utf-8 -*-
"""API: SFTP-аккаунты (chroot в папку сайта)."""
from ..core import sftp
from ..context import CTX
from .router import get, post, ok, err, done


@get("/api/sftp")
def sftp_list(handler, qs):
    return ok(**sftp.list_all())


@post("/api/sftp/accounts/save")
def sftp_save(handler, body):
    okc, msg = sftp.save_account(body)
    if not okc:
        return err(msg, 400)
    CTX.store.log_action("SFTP: " + msg)
    CTX.store.save()
    return ok(message=msg)


@post("/api/sftp/accounts/delete")
def sftp_delete(handler, body):
    okc, msg = sftp.delete_account(body.get("id"))
    if not okc:
        return err(msg, 400)
    return done("SFTP: " + msg)
