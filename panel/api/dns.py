# -*- coding: utf-8 -*-
"""API: DNS-зоны и записи."""
from ..core import dns
from ..context import CTX
from .router import get, post, ok, err, done


@get("/api/dns")
def dns_list(handler, qs):
    """Зоны сайтов/почты и созданные вручную + состояние BIND."""
    return ok(**dns.list_all())


@get("/api/dns/zone")
def dns_zone(handler, qs):
    domain = qs.get("domain", [""])[0]
    data, e = dns.zone_detail(domain)
    if e:
        return err(e, 400)
    return ok(**data)


@post("/api/dns/zone/create")
def dns_zone_create(handler, body):
    okc, msg = dns.create_zone(body.get("domain"))
    if not okc:
        return err(msg, 400)
    CTX.store.log_action("DNS: " + msg)
    CTX.store.save()
    return ok(message=msg)


@post("/api/dns/zone/delete")
def dns_zone_delete(handler, body):
    okc, msg = dns.delete_zone(body.get("domain"))
    if not okc:
        return err(msg, 400)
    return done("DNS: " + msg)


@post("/api/dns/record/save")
def dns_record_save(handler, body):
    okc, msg = dns.save_record(body.get("domain"), body)
    if not okc:
        return err(msg, 400)
    CTX.store.log_action("DNS: %s (%s)" % (msg, body.get("domain")))
    CTX.store.save()
    return ok(message=msg)


@post("/api/dns/record/delete")
def dns_record_delete(handler, body):
    okc, msg = dns.delete_record(body.get("domain"), body.get("id"))
    if not okc:
        return err(msg, 400)
    return done("DNS: " + msg)


@post("/api/dns/apply")
def dns_apply(handler, body):
    domain = str(body.get("domain") or "").strip()
    if domain:
        okc, msg = dns.apply_zone(domain)
        if not okc:
            return err(msg, 500)
        return done(msg)
    # применить все зоны
    messages, errors = [], []
    for z in dns.list_all()["zones"]:
        if not z.get("created"):
            continue
        okc, msg = dns.apply_zone(z["domain"])
        (messages if okc else errors).append(msg)
    if errors:
        return err("; ".join(errors), 500)
    return done("применено зон: %d" % len(messages))


@get("/api/dns/export")
def dns_export(handler, qs):
    domain = qs.get("domain", [""])[0]
    text, e = dns.export_zone(domain)
    if e:
        return err(e, 400)
    return ok(domain=domain, zone=text)
