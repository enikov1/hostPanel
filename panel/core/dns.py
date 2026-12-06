# -*- coding: utf-8 -*-
"""DNS-менеджер: зоны и записи, применение к BIND 9.

Данные хранятся в state.json. Если на сервере установлен BIND 9
(bind9 + bind9-utils), зоны пишутся в /etc/bind/zones и подключаются
через /etc/bind/named.conf.local. Без BIND панель работает как
редактор зон: записи можно вести и выгружать, но сервер их не отдаёт.

Безопасность: домены и значения записей валидируются; путь зоны
строится только из проверенного домена; конфиг BIND проверяется
named-checkconf/named-checkzone, при ошибке — откат.
"""
import copy
import ipaddress
import os
import re
import secrets
import shutil
import time

from .. import utils
from ..context import CTX, run, have
from . import ips

BIND_ZONES_DIR = "/etc/bind/zones"
BIND_CONF = "/etc/bind/named.conf.local"
MARK_BEGIN = "// --- HostPanel DNS zones begin ---"
MARK_END = "// --- HostPanel DNS zones end ---"

RECORD_TYPES = ("A", "AAAA", "CNAME", "MX", "TXT", "NS", "SRV", "CAA")
TTL_MIN, TTL_MAX = 60, 604800

_NAME_RE = re.compile(
    r"^(@|\*|[a-z0-9_]([a-z0-9_\-]{0,61}[a-z0-9_])?"
    r"(\.[a-z0-9_]([a-z0-9_\-]{0,61}[a-z0-9_])?)*)$", re.IGNORECASE)


# ------------------------------------------------------------- состояние ---
def _state():
    data = CTX.store.data.setdefault("dns", {"zones": []})
    if not isinstance(data, dict):
        data = {"zones": []}
        CTX.store.data["dns"] = data
    data.setdefault("zones", [])
    return data


def _zones():
    return _state()["zones"]


def _find(domain):
    domain = (domain or "").strip().lower().rstrip(".")
    for z in _zones():
        if z.get("domain") == domain:
            return z
    return None


def _zone_path(domain):
    """Файл зоны; домен уже проверен valid_domain, обход пути невозможен."""
    if not utils.valid_domain(domain):
        raise ValueError("некорректный домен")
    return os.path.join(BIND_ZONES_DIR, "db." + domain)


def _new_id():
    return secrets.token_hex(4)


def _bump(z):
    serial = int(z.get("serial") or 1) + 1
    if serial > 2147483647:
        serial = 1
    z["serial"] = serial
    z["updated"] = utils.now_str()


# ------------------------------------------------------------- валидация ---
def _valid_name(name):
    return bool(_NAME_RE.match((name or "").strip()))


def _norm_value(rtype, value):
    """Нормализует и проверяет значение записи. (value, error)."""
    value = str(value or "").strip()
    if not value:
        return "", "укажите значение записи"
    if len(value) > 2000:
        return "", "значение слишком длинное"
    if rtype in ("A", "AAAA"):
        try:
            ip = ipaddress.ip_address(value)
        except ValueError:
            return "", "некорректный IP-адрес"
        if (rtype == "A") != (ip.version == 4):
            return "", ("для A нужен IPv4, для AAAA — IPv6")
        return str(ip), ""
    if rtype in ("CNAME", "NS"):
        v = value.rstrip(".")
        if not utils.valid_domain(v):
            return "", "укажите доменное имя"
        return v, ""
    if rtype == "MX":
        v = value.rstrip(".")
        if v == ".":
            return ".", ""
        if not utils.valid_domain(v):
            return "", "укажите домен почтового сервера"
        return v, ""
    if rtype == "TXT":
        if any(ch in value for ch in "\r\n\x00"):
            return "", "TXT-запись не должна содержать переводов строк"
        return value, ""
    if rtype == "SRV":
        parts = value.split()
        if len(parts) != 4:
            return "", "SRV: приоритет вес порт цель"
        try:
            pr, wt, port = int(parts[0]), int(parts[1]), int(parts[2])
        except ValueError:
            return "", "SRV: приоритет/вес/порт — числа"
        if not (0 <= pr <= 65535 and 0 <= wt <= 65535 and
                0 < port <= 65535):
            return "", "SRV: числа вне диапазона"
        target = parts[3].rstrip(".")
        if not utils.valid_domain(target):
            return "", "SRV: некорректная цель"
        return "%d %d %d %s" % (pr, wt, port, target), ""
    if rtype == "CAA":
        parts = value.split(None, 2)
        if len(parts) != 3:
            return "", "CAA: флаги тег значение"
        try:
            flags = int(parts[0])
        except ValueError:
            return "", "CAA: флаги — число"
        if not (0 <= flags <= 255):
            return "", "CAA: флаги вне диапазона"
        tag = parts[1].lower()
        if tag not in ("issue", "issuewild", "iodef"):
            return "", "CAA: тег issue, issuewild или iodef"
        return "%d %s %s" % (flags, tag, parts[2]), ""
    return "", "неподдерживаемый тип записи"


def _default_records(domain):
    """Стартовый набор записей для новой зоны."""
    ip = ips.default_ip()
    recs = []

    def add(name, rtype, value, ttl=3600, priority=10):
        recs.append({"id": _new_id(), "name": name, "type": rtype,
                     "value": value, "ttl": ttl, "priority": priority})

    if ip:
        add("@", "A", ip)
        add("www", "A", ip)
    mail = CTX.store.data.get("mail") or {}
    mail_domains = {d.get("domain") for d in mail.get("domains", [])}
    if domain in mail_domains and ip:
        add("mail", "A", ip)
        add("@", "MX", "mail." + domain, priority=10)
        add("@", "TXT", "v=spf1 a mx ~all")
        add("_dmarc", "TXT", "v=DMARC1; p=none; rua=mailto:postmaster@" +
            domain)
    return recs


def _zone_text(domain, zone):
    """Текст зоны BIND из записей панели."""
    records = list(zone.get("records") or [])
    ip = ips.default_ip()
    default_ns = "ns1." + domain
    ns_records = [r for r in records if r.get("type") == "NS"]
    serial = int(zone.get("serial") or 1)
    lines = [
        "$TTL 3600",
        "@ IN SOA %s. hostmaster.%s. (" % (default_ns, domain),
        "    %d ; serial" % serial,
        "    3600 ; refresh",
        "    600 ; retry",
        "    1209600 ; expire",
        "    3600 ; minimum",
        ")",
    ]
    if ns_records:
        for r in ns_records:
            lines.append("@ IN NS %s." % r["value"].rstrip("."))
    else:
        lines.append("@ IN NS %s." % default_ns)
        if ip:
            lines.append("%s. IN A %s" % (default_ns, ip))
    for r in records:
        if r.get("type") == "NS":
            continue  # уже выведены
        name = r.get("name") or "@"
        rtype = r.get("type") or "A"
        ttl = int(r.get("ttl") or 3600)
        value = str(r.get("value") or "")
        if rtype in ("CNAME", "NS", "MX") and value != ".":
            value = value.rstrip(".") + "."
        if rtype == "TXT":
            value = '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'
        if rtype == "MX":
            value = "%d %s" % (int(r.get("priority") or 10), value)
        lines.append("%s\t%d\tIN\t%s\t%s" % (name, ttl, rtype, value))
    return "\n".join(lines) + "\n"


# --------------------------------------------------------------- BIND -----
def bind_status():
    """Состояние BIND: установлен/запущен."""
    if CTX.demo:
        return {"installed": True, "active": True, "demo": True,
                "service": "bind9"}
    installed = have("named") or have("named-checkconf")
    active = False
    service = "bind9"
    for unit in ("bind9", "named"):
        code, out, _ = run(["systemctl", "is-active", unit], timeout=8)
        if code == 0 and (out or "").strip() == "active":
            active = True
            service = unit
            break
    return {"installed": installed, "active": active, "demo": False,
            "service": service}


def _check_zone(domain, text):
    """named-checkzone; True если проверка недоступна или успешна."""
    if not have("named-checkzone"):
        return True, ""
    tmp = os.path.join(CTX.home or "/tmp", "zone-check-%s.conf" % _new_id())
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(text)
        code, out, err = run(["named-checkzone", domain, tmp], timeout=30)
        if code == 0:
            return True, ""
        return False, (err or out or "ошибка проверки зоны")[:300]
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass


def _sync_conf():
    """Обновляет блок HostPanel в named.conf.local. (ok, error)."""
    domains = [z["domain"] for z in _zones()
               if z.get("applied") and utils.valid_domain(z["domain"])]
    block = [MARK_BEGIN]
    for d in domains:
        block.append('zone "%s" { type master; file "%s"; };'
                     % (d, _zone_path(d)))
    block.append(MARK_END)
    new_block = "\n".join(block)
    old = ""
    try:
        if os.path.exists(BIND_CONF):
            with open(BIND_CONF, "r", encoding="utf-8") as f:
                old = f.read()
    except OSError as e:
        return False, str(e)
    if MARK_BEGIN in old and MARK_END in old:
        head, rest = old.split(MARK_BEGIN, 1)
        _mid, tail = rest.split(MARK_END, 1)
        text = head.rstrip() + "\n" + new_block + tail
    else:
        text = old.rstrip() + "\n\n" + new_block + "\n"
    try:
        os.makedirs(os.path.dirname(BIND_CONF), exist_ok=True)
        backup = BIND_CONF + ".hp-bak"
        if os.path.exists(BIND_CONF):
            shutil.copy(BIND_CONF, backup)
        tmp = BIND_CONF + ".hp-tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, BIND_CONF)
    except OSError as e:
        return False, str(e)
    if have("named-checkconf"):
        code, out, err = run(["named-checkconf"], timeout=30)
        if code != 0:
            try:
                if os.path.exists(BIND_CONF + ".hp-bak"):
                    shutil.copy(BIND_CONF + ".hp-bak", BIND_CONF)
            except OSError:
                pass
            return False, ("named-checkconf: %s"
                           % ((err or out or "ошибка")[:300]))
    return True, ""


def _reload():
    st = bind_status()
    if not st["active"]:
        return False, ("BIND не запущен — запустите службу bind9 на сервере "
                       "или освободите порт 53")
    for unit in (st["service"], "bind9", "named"):
        code, out, err = run(["systemctl", "reload", unit],
                             as_root=True, timeout=30)
        if code == 0:
            return True, ""
    return False, "не удалось перечитать BIND"


def apply_zone(domain):
    """Записывает зону и перечитывает BIND. (ok, message)."""
    z = _find(domain)
    if not z:
        return False, "зона не найдена"
    domain = z["domain"]
    if CTX.demo:
        z["applied"] = True
        return True, "демо: зона %s применена" % domain
    st = bind_status()
    if not st["installed"]:
        return False, ("BIND 9 не установлен. Установите «BIND 9 (DNS-"
                       "сервер)» в разделе «Установка ПО» или используйте "
                       "выгрузку зоны для внешнего DNS")
    text = _zone_text(domain, z)
    okc, err = _check_zone(domain, text)
    if not okc:
        return False, "проверка зоны: %s" % err
    path = _zone_path(domain)
    old = ""
    try:
        if os.path.exists(path):
            with open(path, "r", encoding="utf-8") as f:
                old = f.read()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".hp-tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, path)
        run(["chown", "bind:bind", path], as_root=True, timeout=15)
        previous_applied = bool(z.get("applied"))
        z["applied"] = True
        okc, err = _sync_conf()
        if not okc:
            z["applied"] = previous_applied
            try:
                if old:
                    with open(path, "w", encoding="utf-8") as f:
                        f.write(old)
                else:
                    os.remove(path)
            except OSError:
                pass
            return False, err
        okc, err = _reload()
        if not okc:
            return False, err
        return True, "зона %s применена" % domain
    except OSError as e:
        return False, str(e)


def delete_zone(domain):
    """Удаляет зону из панели и (если применена) из BIND."""
    z = _find(domain)
    if not z:
        return False, "зона не найдена"
    domain = z["domain"]
    was_applied = bool(z.get("applied"))
    old = copy.deepcopy(z)
    _zones().remove(z)
    if not CTX.demo and was_applied and bind_status()["installed"]:
        okc, err = _sync_conf()
        if not okc:
            _zones().append(old)
            return False, "не удалось обновить named.conf: %s" % err
        okc, err = _reload()
        if not okc:
            # возвращаем зону в state и named.conf
            _zones().append(old)
            try:
                _sync_conf()
            except Exception:  # noqa: BLE001
                pass
            return False, "не удалось перечитать BIND: %s" % err
        path = _zone_path(domain)
        if os.path.exists(path):
            try:
                os.remove(path)
            except OSError:
                pass
    return True, "зона %s удалена" % domain


# ---------------------------------------------------------------- API -----
def _site_domains():
    return sorted({s.get("domain") or ""
                   for s in CTX.store.data.get("sites", [])
                   if s.get("domain")})


def _mail_domains():
    mail = CTX.store.data.get("mail") or {}
    return sorted({d.get("domain") or "" for d in mail.get("domains", [])
                   if d.get("domain")})


def list_all():
    """Список зон: домены сайтов/почты + созданные вручную."""
    zones = {z["domain"]: z for z in _zones()
             if utils.valid_domain(z.get("domain"))}
    site_domains = set(_site_domains())
    mail_domains = set(_mail_domains())
    rows = []
    for domain in sorted(set(zones) | site_domains | mail_domains):
        z = zones.get(domain)
        rows.append({
            "domain": domain,
            "records": len((z or {}).get("records") or []),
            "serial": int((z or {}).get("serial") or 0),
            "updated": (z or {}).get("updated") or "",
            "applied": bool((z or {}).get("applied")),
            "created": bool(z),
            "is_site": domain in site_domains,
            "is_mail": domain in mail_domains,
            "zone_available": bool(z),
        })
    return {"zones": rows, "bind": bind_status(),
            "default_ip": ips.default_ip()}


def zone_detail(domain):
    domain = (domain or "").strip().lower().rstrip(".")
    if not utils.valid_domain(domain):
        return None, "некорректный домен"
    z = _find(domain)
    if not z:
        return {"domain": domain, "records": [], "zone": "",
                "serial": 0, "applied": False, "created": False,
                "defaults": _default_records(domain),
                "bind": bind_status()}, ""
    return {"domain": domain, "records": list(z.get("records") or []),
            "zone": _zone_text(domain, z), "serial": int(z.get("serial")),
            "applied": bool(z.get("applied")),
            "updated": z.get("updated") or "", "created": True,
            "bind": bind_status()}, ""


def create_zone(domain):
    domain = (domain or "").strip().lower().rstrip(".")
    if not utils.valid_domain(domain):
        return False, "некорректное имя домена"
    if _find(domain):
        return False, "зона уже существует"
    _zones().append({
        "domain": domain,
        "records": _default_records(domain),
        "serial": 1,
        "applied": False,
        "created": utils.now_str(),
        "updated": utils.now_str(),
    })
    return True, "зона %s создана" % domain


def save_record(domain, body):
    """Создаёт/изменяет запись. (ok, message)."""
    z = _find(domain)
    if not z:
        return False, "сначала создайте зону"
    rtype = str(body.get("type") or "A").upper()
    if rtype not in RECORD_TYPES:
        return False, "неподдерживаемый тип записи"
    name = str(body.get("name") or "@").strip().lower()
    if not _valid_name(name):
        return False, ("некорректное имя записи: @, * или метка домена "
                       "(например www, mail, _dmarc)")
    value, err = _norm_value(rtype, body.get("value"))
    if err:
        return False, err
    try:
        ttl = int(body.get("ttl") or 3600)
    except (TypeError, ValueError):
        return False, "некорректный TTL"
    if not (TTL_MIN <= ttl <= TTL_MAX):
        return False, "TTL: от %d до %d секунд" % (TTL_MIN, TTL_MAX)
    try:
        priority = int(body.get("priority") if body.get("priority")
                       not in (None, "") else 10)
    except (TypeError, ValueError):
        return False, "некорректный приоритет"
    if not (0 <= priority <= 65535):
        return False, "приоритет: 0–65535"
    rid = str(body.get("id") or "").strip()
    records = z.setdefault("records", [])
    if rid:
        row = next((r for r in records if r.get("id") == rid), None)
        if not row:
            return False, "запись не найдена"
    else:
        row = {"id": _new_id()}
        records.append(row)
    row.update({"name": name, "type": rtype, "value": value, "ttl": ttl,
                "priority": priority})
    _bump(z)
    z["applied"] = False
    return True, "запись %s %s сохранена" % (name, rtype)


def delete_record(domain, rid):
    z = _find(domain)
    if not z:
        return False, "зона не найдена"
    records = z.setdefault("records", [])
    before = len(records)
    records[:] = [r for r in records if r.get("id") != str(rid or "")]
    if len(records) == before:
        return False, "запись не найдена"
    _bump(z)
    z["applied"] = False
    return True, "запись удалена"


def export_zone(domain):
    z = _find(domain)
    if not z:
        return None, "зона не найдена — сначала сохраните записи"
    return _zone_text(z["domain"], z), ""
