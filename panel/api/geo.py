# -*- coding: utf-8 -*-
"""API: страна/признаки IP по локальной базе GeoLite2."""
from ..core import geo
from .router import get, ok

MAX_IPS = 200


@get("/api/geo")
def geo_api(handler, qs):
    raw = (qs.get("ips") or [""])[0]
    result = {}
    for ip in [x.strip() for x in raw.split(",") if x.strip()][:MAX_IPS]:
        result[ip] = geo.decorate(ip)
    return ok(ips=result, available=geo.available())
