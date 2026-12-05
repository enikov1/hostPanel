# -*- coding: utf-8 -*-
"""IP-адреса сервера: обнаружение, метаданные, привязка сайтов.

Источник истины о наличии адреса — сетевые интерфейсы сервера.
Панель хранит только дополнительные сведения (роль, владелец, NAT,
пул, примечание) и IP по умолчанию для новых сайтов.
"""
import ipaddress
import re
import time

from .. import utils
from ..context import CTX, run

_DEMO_LOCAL = [{"ip": "10.130.0.13", "iface": "eth0", "prefix": 24}]
_POOL_RE = re.compile(r"^[a-zA-Z0-9_-]{1,32}$")
_local_cache = {"ts": 0.0, "data": []}


def _valid_ip(ip):
    try:
        ipaddress.IPv4Address(ip)
        return utils.valid_ip(ip)
    except (ipaddress.AddressValueError, ValueError):
        return False


def local_addresses(refresh=False):
    """IPv4-адреса, реально назначенные на интерфейсы сервера."""
    now = time.time()
    if not refresh and now - _local_cache["ts"] < 10:
        return [dict(x) for x in _local_cache["data"]]
    if CTX.demo:
        data = [dict(x) for x in _DEMO_LOCAL]
    else:
        found = {}
        code, out, _ = run(["ip", "-o", "-4", "addr", "show"], timeout=10)
        if code == 0:
            for line in (out or "").splitlines():
                parts = line.split()
                if "inet" not in parts:
                    continue
                try:
                    idx = parts.index("inet")
                    iface = parts[1].rstrip(":")
                    addr = parts[idx + 1]
                except (ValueError, IndexError):
                    continue
                # служебные интерфейсы контейнеров/туннелей не являются
                # адресами сервера для сайтов
                if iface == "lo" or iface.startswith(
                        ("docker", "veth", "br-", "virbr", "tun", "tap",
                         "wg", "zt", "tailscale", "cni", "flannel")):
                    continue
                ip, _, prefix = addr.partition("/")
                if not _valid_ip(ip):
                    continue
                try:
                    if ipaddress.IPv4Address(ip).is_loopback:
                        continue
                except ipaddress.AddressValueError:
                    continue
                try:
                    pfx = int(prefix or 0)
                except ValueError:
                    pfx = 0
                found[ip] = {"ip": ip, "iface": iface, "prefix": pfx}
        if not found:
            # запасной вариант, если пакета iproute2 нет
            code, out, _ = run(["hostname", "-I"], timeout=5)
            for ip in (out or "").split():
                if not _valid_ip(ip):
                    continue
                if ipaddress.IPv4Address(ip).is_loopback:
                    continue
                found[ip] = {"ip": ip, "iface": "", "prefix": 0}
        data = list(found.values())
    data.sort(key=lambda x: tuple(int(p) for p in x["ip"].split(".")))
    _local_cache["ts"] = now
    _local_cache["data"] = [dict(x) for x in data]
    return [dict(x) for x in data]


def _state_entries():
    st = CTX.store.data
    entries = st.get("ips")
    if not isinstance(entries, list):
        entries = []
        st["ips"] = entries
    return entries


def _meta_for(ip):
    for m in _state_entries():
        if str(m.get("ip") or "") == ip:
            return m
    return None


def known():
    """Все известные IP: адреса интерфейсов + ручные записи (NAT/пулы)."""
    result = {}
    for a in local_addresses():
        result[a["ip"]] = {
            "ip": a["ip"], "iface": a["iface"], "prefix": a["prefix"],
            "detected": True, "role": "shared", "owner": "", "nat": False,
            "pool": "default", "note": "",
        }
    for m in _state_entries():
        ip = str(m.get("ip") or "").strip()
        if not _valid_ip(ip):
            continue
        row = result.setdefault(ip, {
            "ip": ip, "iface": "", "prefix": 0, "detected": False,
            "role": "shared", "owner": "", "nat": False,
            "pool": "default", "note": "",
        })
        role = str(m.get("role") or "shared")
        row["role"] = role if role in ("shared", "dedicated") else "shared"
        row["owner"] = str(m.get("owner") or "")[:80]
        row["nat"] = bool(m.get("nat"))
        pool = str(m.get("pool") or "default")
        row["pool"] = pool if _POOL_RE.match(pool) else "default"
        row["note"] = str(m.get("note") or "")[:160]
    return result


def is_local(ip):
    return any(a["ip"] == ip for a in local_addresses())


def default_ip():
    """IP по умолчанию: выбранный администратором или первый локальный."""
    ips = known()
    chosen = str((CTX.store.data.get("settings") or {}).get("default_ip")
                 or "").strip()
    if chosen and chosen in ips:
        return chosen
    locals_ = [ip for ip, row in ips.items() if row["detected"]]
    if locals_:
        return sorted(locals_, key=lambda x: tuple(
            int(p) for p in x.split(".")))[0]
    if ips:
        return sorted(ips, key=lambda x: tuple(
            int(p) for p in x.split(".")))[0]
    return ""


def bind_ip(ip):
    """Адрес, который попадает в listen nginx. Пусто = все интерфейсы.

    Для внешнего NAT-адреса слушаем 0.0.0.0: трафик приходит через
    проброс портов, и привязка к несуществующему локально адресу
    уронила бы nginx -t.
    """
    ip = str(ip or "").strip()
    if ip and _valid_ip(ip) and is_local(ip):
        return ip
    return ""


def validate_site_ip(ip):
    """Проверка IP, выбранного для сайта. (нормализованный, ошибка|"")."""
    ip = str(ip or "").strip()
    if not ip:
        return "", ""
    if not _valid_ip(ip):
        return None, "некорректный IP-адрес"
    row = known().get(ip)
    if not row:
        return None, ("IP %s не найден в разделе «IP-адреса» — сначала "
                      "добавьте его там" % ip)
    if not row["detected"] and not row["nat"]:
        return None, ("IP %s не назначен на сервер. Для внешнего адреса "
                      "включите NAT в разделе «IP-адреса»" % ip)
    return ip, ""


def _site_domains_by_ip():
    """Домены сайтов по выбранному IP (считаем только явную привязку)."""
    usage = {}
    for s in CTX.store.data.get("sites", []):
        ip = str(s.get("ip") or "").strip()
        if not ip:
            continue
        usage.setdefault(ip, []).append(s.get("domain") or "")
    return usage


def unbound_sites():
    """Сайты без привязки к IP (слушают все интерфейсы)."""
    return sorted(s.get("domain") or ""
                  for s in CTX.store.data.get("sites", [])
                  if not str(s.get("ip") or "").strip())


def list_all():
    """Список IP для страницы «IP-адреса» и селекторов сайтов."""
    rows = known()
    default = default_ip()
    usage = _site_domains_by_ip()
    # IP, привязанный к сайту, но пропавший с интерфейса — показываем,
    # чтобы администратор видел проблему, а не «сайт без адреса»
    for ip in usage:
        if ip not in rows:
            rows[ip] = {"ip": ip, "iface": "", "prefix": 0,
                        "detected": False, "role": "shared", "owner": "",
                        "nat": True, "pool": "default", "note": ""}
    out = []
    for ip, row in rows.items():
        sites = sorted(usage.get(ip, []))
        item = dict(row)
        item["default"] = bool(default and ip == default)
        item["usage"] = len(sites)
        item["sites"] = sites
        out.append(item)
    out.sort(key=lambda x: (not x["default"], tuple(
        int(p) for p in x["ip"].split("."))))
    pools = {}
    for row in out:
        pools[row["pool"]] = pools.get(row["pool"], 0) + 1
    unbound = unbound_sites()
    return {
        "ips": out,
        "default": default,
        "count": len(out),
        "local_count": len([x for x in out if x["detected"]]),
        "pools": [{"name": k, "count": v}
                  for k, v in sorted(pools.items())],
        "unbound": unbound,
    }


def save_meta(body):
    """Создать/изменить сведения об IP. Возвращает (ok, сообщение)."""
    ip = str(body.get("ip") or "").strip()
    if not _valid_ip(ip):
        return False, "некорректный IP-адрес"
    role = str(body.get("role") or "shared").strip()
    if role not in ("shared", "dedicated"):
        return False, "недопустимая роль IP"
    owner = re.sub(r"[\x00-\x1f\x7f]", "", str(body.get("owner") or "")
                   ).strip()[:80]
    pool = str(body.get("pool") or "default").strip() or "default"
    if not _POOL_RE.match(pool):
        return False, ("недопустимое имя пула: латиница, цифры, «-» и «_», "
                       "до 32 символов")
    note = re.sub(r"[\x00-\x1f\x7f]", "", str(body.get("note") or "")
                  ).strip()[:160]
    nat = bool(body.get("nat"))
    if not is_local(ip) and not nat:
        return False, ("IP %s не назначен на сетевой интерфейс сервера. "
                       "Для внешнего адреса (проброс портов) включите NAT"
                       % ip)
    entries = _state_entries()
    row = _meta_for(ip)
    if row is None:
        row = {"ip": ip}
        entries.append(row)
    row.update({"role": role, "owner": owner, "nat": nat, "pool": pool,
                "note": note})
    return True, "IP %s сохранён" % ip


def set_default(ip):
    ip = str(ip or "").strip()
    if not _valid_ip(ip):
        return False, "некорректный IP-адрес"
    row = known().get(ip)
    if not row:
        return False, "IP %s не найден — сначала добавьте его" % ip
    if not row["detected"] and not row["nat"]:
        return False, ("IP %s не назначен на сервер — включите NAT или "
                       "выберите локальный адрес" % ip)
    CTX.store.data.setdefault("settings", {})["default_ip"] = ip
    return True, "IP %s назначен по умолчанию для новых сайтов" % ip


def remove_meta(ip):
    """Удалить ручную запись IP (локальные адреса не удаляются)."""
    ip = str(ip or "").strip()
    if not _valid_ip(ip):
        return False, "некорректный IP-адрес"
    if default_ip() == ip:
        return False, ("этот IP используется по умолчанию — сначала "
                       "назначьте другой")
    used = _site_domains_by_ip().get(ip) or []
    if used:
        return False, ("IP используется сайтами: %s — переключите их на "
                       "другой адрес" % ", ".join(used[:5]))
    entries = _state_entries()
    for i, row in enumerate(entries):
        if str(row.get("ip") or "") == ip:
            del entries[i]
            if is_local(ip):
                return True, ("IP %s остаётся на интерфейсе сервера — "
                              "сведения о нём сброшены" % ip)
            return True, "IP %s удалён из панели" % ip
    if is_local(ip):
        return False, ("IP назначен на интерфейс сервера — удалить его "
                       "можно только средствами ОС")
    return False, "IP не найден"
