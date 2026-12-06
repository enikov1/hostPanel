# -*- coding: utf-8 -*-
"""Автобан (fail2ban) по access-логам всех сайтов.

Один общий jail `hostpanel-sites` читает логи nginx всех сайтов и банит
IP через ufw. Панель пишет filter/jail, проверяет конфиг через
`fail2ban-client -t`, перезагружает fail2ban и управляет банами.

Важно: баним не «за любой 403» (ошибка geo/IP-фильтра иначе забанила бы
всех посетителей), а только за признаки, которые использует WAF:
разведочные пути, инъекции в параметрах и 403 при пустом/инструментальном
User-Agent.
"""
import datetime as dt
import ipaddress
import os
import re
import time

from .. import config
from .. import utils
from ..context import CTX, have, run
from ..state import default_autoban
from . import bots, cdn, geo, stats, templates
from .bots import GOOD_BOT_UA

JAIL = "hostpanel-sites"
PANEL_JAIL = "hostpanel"
FILTER_PATH = "/etc/fail2ban/filter.d/hostpanel-sites.conf"
JAIL_PATH = "/etc/fail2ban/jail.d/hostpanel-sites.local"
PANEL_JAIL_PATH = "/etc/fail2ban/jail.d/hostpanel.local"
F2B_LOG = "/var/log/fail2ban.log"
ACCESS_GLOB = os.path.join(config.REAL_LOGS_DIR, "*.access.log")

PERMANENT = 315360000  # «навсегда» = 10 лет (fail2ban умеет -1, но так проще)
MAX_CONF = 128 * 1024
CANDIDATE_MAX_BYTES = 8 * 1024 * 1024
CANDIDATE_MAX_LINES = 400_000

# те же признаки, что попадают в failregex ниже — для «кандидатов» из логов
PATH_RE = re.compile(
    r"(?i)(?:\.env|/\.git|/\.svn|/\.hg|/\.aws|wp-config\.php"
    r"|phpinfo\.php|/vendor/phpunit|eval-stdin\.php|/actuator"
    r"|/swagger|/openapi|/graphql|phpmyadmin|/wp-admin/|xmlrpc\.php"
    r"|/etc/passwd|\.sql(?:$|\?)|/backup|/\.htaccess|/\.htpasswd)")
ARGS_RE = re.compile(
    r"(?i)(?:union(?:\s|%20|\+)+select"
    r"|select(?:\s|%20|\+)+[^\s\"&]*(?:\s|%20|\+)+from"
    r"|insert(?:\s|%20|\+)+into|drop(?:\s|%20|\+)+table"
    r"|(?:<|%3c)[a-z]|javascript:|onerror=|onerror%3d|onload="
    r"|document\.cookie|\.\./\.\.|%2e%2e%2f)")
TOOL_UA_RE = re.compile(
    r"(?i)(?:sqlmap|nikto|nmap|masscan|acunetix|nessus|openvas"
    r"|dirbuster|gobuster|wpscan|arachni|w3af|havij|zgrab|curl/"
    r"|wget/|python-requests|scrapy)")
STATIC_RE = re.compile(
    r"(?i)\.(?:png|jpe?g|gif|webp|svg|ico|bmp|css|js|mjs|map"
    r"|woff2?|ttf|otf|eot|mp4|webm|ogg|mp3|wav|pdf)(?:$|\?)")


# ---------------------------------------------------------------- настройки --
def get_settings():
    """Текущие настройки автобана (с дефолтами для старых state.json)."""
    base = default_autoban()
    raw = (CTX.store.data.get("settings") or {}).get("autoban")
    if not isinstance(raw, dict):
        return base
    out = dict(base)
    for key in ("enabled", "trigger_paths", "trigger_args", "trigger_ua"):
        if key in raw:
            out[key] = bool(raw[key])
    for key in ("maxretry", "findtime", "bantime"):
        try:
            out[key] = int(raw.get(key, out[key]))
        except (TypeError, ValueError):
            pass
    ips = raw.get("ignoreip")
    if isinstance(ips, list):
        out["ignoreip"] = [str(x).strip() for x in ips
                           if str(x).strip()][:50]
    for key in ("filter_conf", "jail_conf"):
        val = raw.get(key)
        if isinstance(val, str) and val.strip():
            out[key] = val
    return out


def _as_int(value, lo, hi, name):
    if isinstance(value, bool):
        return None, "%s: ожидается число" % name
    try:
        num = int(value)
    except (TypeError, ValueError):
        return None, "%s: ожидается число" % name
    if not lo <= num <= hi:
        return None, "%s: допустимо от %d до %d" % (name, lo, hi)
    return num, None


def _valid_ip(text):
    try:
        ipaddress.ip_address(str(text).strip())
        return True
    except ValueError:
        return False


def _valid_net(text):
    try:
        ipaddress.ip_network(str(text).strip(), strict=False)
        return True
    except ValueError:
        return False


def validate_settings(body):
    """Проверяет тело запроса и возвращает (настройки, ошибка)."""
    cur = get_settings()
    out = dict(cur)
    for key in ("enabled", "trigger_paths", "trigger_args", "trigger_ua"):
        if key in body:
            out[key] = bool(body[key])
    for key, lo, hi, name in (
            ("maxretry", 1, 1000, "порог срабатываний"),
            ("findtime", 60, 604800, "окно (секунды)"),
            ("bantime", 60, 31536000, "срок бана (секунды)")):
        if key in body:
            num, error = _as_int(body[key], lo, hi, name)
            if error:
                return None, error
            out[key] = num
    if "ignoreip" in body:
        ips = body.get("ignoreip")
        if not isinstance(ips, list):
            return None, "исключения: ожидается список IP или подсетей"
        clean = []
        for item in ips[:50]:
            item = str(item).strip()
            if not item:
                continue
            if not _valid_net(item):
                return None, "некорректный IP или подсеть: %s" % item[:60]
            if item not in clean:
                clean.append(item)
        out["ignoreip"] = clean
    # Ручные конфиги: если включены — используем текст как есть, без
    # генерации. Пустая строка = автоматическая генерация из настроек.
    custom_filter = bool(body.get("filter_custom",
                                  bool(cur.get("filter_conf"))))
    if custom_filter:
        text = body.get("filter_conf", cur.get("filter_conf", ""))
        if not isinstance(text, str):
            return None, "конфиг фильтра: ожидается текст"
        text = text.replace("\x00", "").replace("\r\n", "\n").replace(
            "\r", "\n")
        if len(text) > MAX_CONF:
            return None, "конфиг фильтра слишком большой (макс. 128 КБ)"
        if "[Definition]" not in text or "failregex" not in text:
            return None, "в фильтре нужны секция [Definition] и failregex"
        out["filter_conf"] = text if text.endswith("\n") else text + "\n"
    else:
        out["filter_conf"] = ""
    custom_jail = bool(body.get("jail_custom",
                                bool(cur.get("jail_conf"))))
    if custom_jail:
        text = body.get("jail_conf", cur.get("jail_conf", ""))
        if not isinstance(text, str):
            return None, "конфиг jail: ожидается текст"
        text = text.replace("\x00", "").replace("\r\n", "\n").replace(
            "\r", "\n")
        if len(text) > MAX_CONF:
            return None, "конфиг jail слишком большой (макс. 128 КБ)"
        if "[hostpanel-sites]" not in text:
            return None, "в jail нужна секция [hostpanel-sites]"
        m = re.search(r"(?im)^\s*enabled\s*=\s*(\S+)", text)
        if not m:
            return None, "в jail нужна строка enabled = true|false"
        out["enabled"] = m.group(1).strip().lower() in (
            "true", "yes", "1", "on")
        out["jail_conf"] = text if text.endswith("\n") else text + "\n"
    else:
        out["jail_conf"] = ""
    if out["enabled"] and not out["filter_conf"] and not (
            out["trigger_paths"] or out["trigger_args"]
            or out["trigger_ua"]):
        return None, "выберите хотя бы один признак для автобана"
    return out, None


def save_settings(settings):
    """Сохраняет настройки и применяет конфиг. При ошибке откатывает."""
    old = get_settings()
    CTX.store.data.setdefault("settings", {})["autoban"] = dict(settings)
    okc, message = apply(settings)
    if not okc:
        CTX.store.data["settings"]["autoban"] = old
        return False, message
    return True, message


# ------------------------------------------------------------- конфиги ------
def _failregex_lines(s):
    lines = []
    if s.get("trigger_paths"):
        lines.append(
            r'^(?i:<HOST> \S+ \S+ \[[^\]]*\] "[A-Z]+ [^"]*(?:'
            r'\.env|/\.git|/\.svn|/\.hg|/\.aws|wp-config\.php'
            r'|phpinfo\.php|/vendor/phpunit|eval-stdin\.php|/actuator'
            r'|/swagger|/openapi|/graphql|phpmyadmin|/wp-admin/'
            r'|xmlrpc\.php|/etc/passwd|\.sql|/backup|/\.htaccess'
            r'|/\.htpasswd)[^"]*" (?:400|403|404|405|429) \d+)')
    if s.get("trigger_args"):
        lines.append(
            r'^(?i:<HOST> \S+ \S+ \[[^\]]*\] "[A-Z]+ [^"]*(?:'
            r'union(?:\s|%20|\+)+select'
            r'|select(?:\s|%20|\+)+[^"]*(?:\s|%20|\+)+from'
            r'|insert(?:\s|%20|\+)+into|drop(?:\s|%20|\+)+table'
            r'|(?:<|%3c)[a-z]|javascript:|onerror=|onerror%3d'
            r'|onload=|document\.cookie|\.\./\.\.|%2e%2e%2f'
            r')[^"]*" (?:400|403|404|405|429) \d+)')
    if s.get("trigger_ua"):
        lines.append(
            r'^(?i:<HOST> \S+ \S+ \[[^\]]*\] "[^"]*" (?:403|429) \d+ '
            r'"[^"]*" "(?:-|[^"]*(?:sqlmap|nikto|nmap|masscan'
            r'|acunetix|nessus|openvas|dirbuster|gobuster|wpscan'
            r'|arachni|w3af|havij|zgrab|curl/|wget/|python-requests'
            r'|scrapy)[^"]*)"$)')
    if not lines:
        # fail2ban не принимает пустой failregex — заглушка «никогда»
        lines.append(r'^<HOST> \S+ \S+ \[[^\]]*\] "NEVER-MATCH" 999 \d+')
    return lines


def render_filter(s):
    custom = str(s.get("filter_conf") or "").strip()
    if custom:
        return custom if custom.endswith("\n") else custom + "\n"
    lines = _failregex_lines(s)
    body = "\n            ".join(lines)
    ignore = (
        r'^(?i:<HOST> \S+ \S+ \[[^\]]*\] "[A-Z]+ [^"]*\.(?:png|jpe?g'
        r'|gif|webp|svg|ico|bmp|css|js|mjs|map|woff2?|ttf|otf|eot'
        r'|mp4|webm|ogg|mp3|wav|pdf) HTTP/[^"]*" (?:403|429) \d+)',
        r'^(?i:.*"[^"]*(?:' + GOOD_BOT_UA + r')[^"]*"$)',
    )
    ignore_body = "\n              ".join(ignore)
    return (
        "# HostPanel: признаки сканеров и мусорного трафика в access-логах.\n"
        "# version: 2\n"
        "# Файл управляется панелью (раздел «Автобан»); "
        "ручные правки будут перезаписаны.\n"
        "# 403 на статику и поисковые роботы не считаются.\n"
        "[Definition]\n"
        "failregex = %s\n"
        "ignoreregex = %s\n" % (body, ignore_body))


def _escape_percent(text):
    """Экранирует literal '%' для ConfigParser fail2ban.

    В failregex есть URL-encoded последовательности (%20, %3c, ...), а
    ConfigParser считает '%' началом подстановки и падает с «% must be
    followed by». В файл пишем '%%', fail2ban разворачивает обратно в '%'.
    Подстановки вида %(name)s оставляем как есть.
    """
    text = text.replace("%%", "%")
    return re.sub(r"%(?!\()", "%%", text)


def _ignore_ips(s):
    ips = ["127.0.0.1/8", "::1"]
    # Cloudflare edge нельзя банить: за одним IP стоят тысячи посетителей
    ips.extend(cdn.CF_NETWORKS)
    for item in s.get("ignoreip") or []:
        item = str(item).strip()
        if item and item not in ips:
            ips.append(item)
    return ips


def _user_ignore_ips(s):
    """Только локальные и явно заданные адреса (для «кандидатов»)."""
    ips = ["127.0.0.1/8", "::1"]
    for item in s.get("ignoreip") or []:
        item = str(item).strip()
        if item and item not in ips:
            ips.append(item)
    return ips


def render_jail(s):
    custom = str(s.get("jail_conf") or "").strip()
    if custom:
        return custom if custom.endswith("\n") else custom + "\n"
    return (
        "# HostPanel: автобан сканеров по access-логам всех сайтов.\n"
        "# Файл управляется панелью (раздел «Автобан»); "
        "ручные правки будут перезаписаны.\n"
        "[hostpanel-sites]\n"
        "enabled = %s\n"
        "filter = hostpanel-sites\n"
        # Ubuntu/Debian fail2ban по умолчанию выбирает systemd-journal и
        # игнорирует logpath. Явный polling заставляет читать access-логи.
        "backend = polling\n"
        "logpath = %s\n"
        "maxretry = %d\n"
        "findtime = %d\n"
        "bantime = %d\n"
        "ignoreip = %s\n"
        "banaction = ufw\n" % (
            "true" if s.get("enabled") else "false",
            ACCESS_GLOB, int(s.get("maxretry") or 20),
            int(s.get("findtime") or 600), int(s.get("bantime") or 3600),
            " ".join(_ignore_ips(s))))


def apply(settings):
    """Пишет filter/jail, проверяет и перезагружает fail2ban."""
    if CTX.demo:
        return True, ""
    if not have("fail2ban-client"):
        # настройки всё равно сохраняем: применятся после установки пакета
        return True, "fail2ban не установлен — сохранено без применения"
    files = [(FILTER_PATH, _escape_percent(render_filter(settings))),
             (JAIL_PATH, _escape_percent(render_jail(settings)))]
    old = {}
    for path, _text in files:
        try:
            old[path] = utils.read_text_file(path)
        except OSError:
            old[path] = None
    try:
        for path, text in files:
            templates.write_text_atomic(path, text)
        code, out, errtxt = run(["fail2ban-client", "-t"], timeout=30)
        if code != 0:
            raise RuntimeError((errtxt or out or "ошибка проверки").strip())
    except Exception as e:  # noqa: BLE001 — откатываем и объясняем
        for path, text in old.items():
            try:
                if text is None:
                    if os.path.exists(path):
                        os.remove(path)
                else:
                    templates.write_text_atomic(path, text)
            except OSError:
                pass
        return False, "fail2ban не принял конфиг: %s" % str(e)[:250]
    code, _out, errtxt = run(["fail2ban-client", "reload"], timeout=60,
                             as_root=True)
    if code != 0:
        run(["systemctl", "restart", "fail2ban"], timeout=60, as_root=True)
        code2, _o2, e2 = run(["fail2ban-client", "status"], timeout=10,
                             as_root=True)
        if code2 != 0:
            return False, "не удалось перезагрузить fail2ban: %s" % \
                str(errtxt or e2)[:250]
    return True, ""


def ensure_panel_jail():
    """Jail входа в панель тоже должен читать auth.log, а не journal.

    install.sh пишет [hostpanel] без backend; Ubuntu fail2ban выбирает
    systemd-journal и игнорирует logpath — защита входа не работала.
    """
    if CTX.demo or not have("fail2ban-client"):
        return
    if not os.path.exists(PANEL_JAIL_PATH):
        return
    try:
        old = utils.read_text_file(PANEL_JAIL_PATH) or ""
    except OSError:
        return
    if "[hostpanel]" not in old:
        return
    if re.search(r"(?m)^\s*backend\s*=\s*polling\s*$", old):
        return
    if re.search(r"(?m)^\s*backend\s*=", old):
        new = re.sub(r"(?m)^\s*backend\s*=.*$", "backend = polling", old)
    else:
        new = old.replace("[hostpanel]", "[hostpanel]\nbackend = polling", 1)
    try:
        templates.write_text_atomic(PANEL_JAIL_PATH, new)
        code, out, err = run(["fail2ban-client", "-t"], timeout=30,
                             as_root=True)
        if code != 0:
            raise RuntimeError((err or out or "fail2ban -t").strip())
        run(["fail2ban-client", "reload"], timeout=60, as_root=True)
        utils.log("f2b: jail hostpanel переключён на чтение auth.log")
    except Exception as e:  # noqa: BLE001 — откатываем
        try:
            templates.write_text_atomic(PANEL_JAIL_PATH, old)
        except OSError:
            pass
        utils.log("f2b panel jail: %s" % str(e)[:250])


def ensure_applied():
    """Старт панели: если конфигов нет или jail не запущен — применяем."""
    if CTX.demo or not have("fail2ban-client"):
        return
    ensure_panel_jail()
    s = get_settings()
    if not s.get("enabled"):
        return
    try:
        code, _out, _err = _f2b(["status", JAIL])
        files_ok = os.path.exists(FILTER_PATH) and os.path.exists(JAIL_PATH)
        backend_ok = False
        filter_ok = bool(s.get("filter_conf"))
        if files_ok:
            try:
                backend_ok = "backend = polling" in (
                    utils.read_text_file(JAIL_PATH) or "")
                if not filter_ok:
                    filter_ok = "# version: 2" in (
                        utils.read_text_file(FILTER_PATH) or "")
            except OSError:
                backend_ok = False
                filter_ok = False
        if code == 0 and files_ok and (backend_ok or s.get("jail_conf")) \
                and filter_ok:
            return
        okc, message = apply(s)
        if not okc:
            utils.log("f2b: %s" % message)
    except Exception as e:  # noqa: BLE001
        utils.log("f2b ensure: %s" % e)


def reload_if_enabled():
    """Создание/удаление сайта: подхватить новый/удалённый файл лога."""
    if CTX.demo:
        return
    s = get_settings()
    if not s.get("enabled") or not have("fail2ban-client"):
        return
    try:
        run(["fail2ban-client", "reload"], timeout=60, as_root=True)
    except Exception as e:  # noqa: BLE001
        utils.log("f2b reload: %s" % e)


# --------------------------------------------------------------- статус -----
def _f2b(args, timeout=8):
    return run(["fail2ban-client"] + list(args), timeout=timeout,
               as_root=True)


def _parse_int_after(line):
    try:
        return int(line.split(":", 1)[1].strip().split()[0])
    except (IndexError, ValueError):
        return 0


def _jail_status(name):
    """Статус одного jail; None, если jail не найден/не запущен."""
    code, out, _err = _f2b(["status", name])
    if code != 0:
        return None
    info = {"name": name, "exists": True, "currently_banned": 0,
            "total_banned": 0, "files": [], "banned": [],
            "backend": ""}
    listed = []
    for ln in (out or "").splitlines():
        low = ln.lower()
        if "banned ip list:" in low:
            listed = [ip for ip in
                      ln.split(":", 1)[1].split() if _valid_ip(ip)]
        elif "currently banned:" in low:
            info["currently_banned"] = _parse_int_after(ln)
        elif "total banned:" in low:
            info["total_banned"] = _parse_int_after(ln)
        elif "file list:" in low:
            info["files"] = [x.strip(",") for x in
                             ln.split(":", 1)[1].split() if x.strip(",")]
            info["backend"] = "file"
        elif "journal matches:" in low:
            # backend=systemd: logpath не читается, файлов сайтов нет
            info["backend"] = "journal"
    times = _banned_with_time(name)
    if not times:
        times = [{"ip": ip, "remaining": None, "until": ""}
                 for ip in listed]
    for row in times:
        row["jail"] = name
    info["banned"] = times
    return info


def _banned_with_time(name):
    """fail2ban >= 0.11: get <jail> banip --with-time. Иначе — пусто."""
    code, out, _err = _f2b(["get", name, "banip", "--with-time"])
    if code != 0:
        return []
    rows = []
    rx = re.compile(
        r"^(\S+)\s+(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})\s*\+\s*(\d+)"
        r"(?:\s*=\s*(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}))?")
    now = time.time()
    for ln in (out or "").splitlines():
        m = rx.match(ln.strip())
        if not m or not _valid_ip(m.group(1)):
            continue
        remaining = None
        until = ""
        if m.group(4):
            try:
                until_ts = dt.datetime.strptime(
                    m.group(4), "%Y-%m-%d %H:%M:%S").timestamp()
                remaining = max(0, int(until_ts - now))
                until = m.group(4)
            except ValueError:
                pass
        if remaining is None:
            try:
                until_ts = dt.datetime.strptime(
                    m.group(2), "%Y-%m-%d %H:%M:%S").timestamp() + \
                    int(m.group(3))
                remaining = max(0, int(until_ts - now))
                until = dt.datetime.fromtimestamp(until_ts).strftime(
                    "%Y-%m-%d %H:%M:%S")
            except ValueError:
                pass
        rows.append({"ip": m.group(1), "remaining": remaining,
                     "until": until})
    return rows


def _manual():
    bans = CTX.store.data.get("bans")
    if not isinstance(bans, dict):
        bans = {}
        CTX.store.data["bans"] = bans
    man = bans.get("manual")
    if not isinstance(man, dict):
        man = {}
        bans["manual"] = man
    return man


def _demo_ips():
    bans = CTX.store.data.setdefault("bans", {})
    if not isinstance(bans, dict):
        bans = {}
        CTX.store.data["bans"] = bans
    ips = bans.get("demo")
    if not isinstance(ips, list):
        ips = []
        bans["demo"] = ips
    return ips


def _all_banned(jails):
    """Плоский список забаненных IP (для health/уведомлений)."""
    out = set()
    for name in jails:
        info = _jail_status(name)
        if info:
            out.update(row["ip"] for row in info["banned"])
    return sorted(out)


def all_banned_ips():
    """Забаненные IP обоих джейлов; [] в демо/без fail2ban."""
    if CTX.demo or not have("fail2ban-client"):
        return []
    return _all_banned((JAIL, PANEL_JAIL))


def _configs(s):
    """Тексты конфигов для UI: действующие и сгенерированные по умолчанию."""
    auto = dict(s)
    auto["filter_conf"] = ""
    auto["jail_conf"] = ""
    return {"filter": render_filter(s), "jail": render_jail(s),
            "default_filter": render_filter(auto),
            "default_jail": render_jail(auto),
            "custom_filter": bool(str(s.get("filter_conf") or "").strip()),
            "custom_jail": bool(str(s.get("jail_conf") or "").strip())}


def status():
    s = get_settings()
    if CTX.demo:
        return _demo_status(s)
    available = have("fail2ban-client")
    jails = []
    banned = []
    files = []
    if available:
        for name in (JAIL, PANEL_JAIL):
            info = _jail_status(name)
            if not info:
                continue
            if name == JAIL:
                files = info.get("files") or []
            jails.append({"name": name, "exists": True,
                          "currently_banned": info["currently_banned"],
                          "total_banned": info["total_banned"],
                          "files": info.get("files") or [],
                          "backend": info.get("backend", "")})
            banned.extend(info["banned"])
    man = _manual()
    for row in banned:
        rec = man.get(row["ip"]) or {}
        row["manual"] = bool(rec)
        row["reason"] = str(rec.get("reason") or "")[:200]
        info = geo.decorate(row["ip"])
        row["country_code"] = info.get("country_code", "")
        row["country_name"] = info.get("country_name", "")
        row["cloudflare"] = bool(info.get("cloudflare"))
        row["bot"] = ""
    return {"available": available, "demo": False, "settings": s,
            "jail": {"name": JAIL,
                     "exists": any(j["name"] == JAIL for j in jails),
                     "enabled": bool(s.get("enabled")),
                     "backend": next((j.get("backend", "") for j in jails
                                      if j["name"] == JAIL), "")},
            "jails": jails, "banned": banned, "files": files,
            "events": events(50) if available else [],
            "configs": _configs(s),
            "geo_available": geo.available(),
            "total_banned": sum(j["currently_banned"] for j in jails)}


def _demo_status(s):
    manual = _manual()
    demo_files = []
    for site in CTX.store.data.get("sites") or []:
        try:
            demo_files.append(templates.site_log_paths(site)["access"])
        except (KeyError, OSError):
            continue
    banned = []
    if s.get("enabled"):
        for ip in _demo_ips():
            rec = manual.get(ip) or {}
            info = geo.decorate(ip)
            banned.append({"ip": ip, "jail": JAIL, "remaining": 3500,
                           "until": "", "manual": bool(rec),
                           "reason": str(rec.get("reason") or "")[:200],
                           "bot": "",
                           "country_code": info.get("country_code", ""),
                           "country_name": info.get("country_name", ""),
                           "cloudflare": bool(info.get("cloudflare"))})
    return {"available": True, "demo": True, "settings": s,
            "jail": {"name": JAIL, "exists": bool(s.get("enabled")),
                     "enabled": bool(s.get("enabled"))},
            "jails": [{"name": JAIL, "exists": bool(s.get("enabled")),
                       "currently_banned": len(banned),
                       "total_banned": len(banned),
                       "files": demo_files}]
            if s.get("enabled") else [],
            "banned": banned, "files": demo_files,
            "events": [{"ts": utils.now_str(), "action": "ban", "ip": ip,
                        "jail": JAIL} for ip in
                       (_demo_ips() if s.get("enabled") else [])],
            "configs": _configs(s),
            "geo_available": geo.available(),
            "total_banned": len(banned)}


# --------------------------------------------------------------- баны -------
def _duration_text(seconds):
    if seconds >= PERMANENT:
        return "навсегда"
    if seconds % 86400 == 0:
        return "%d дн." % (seconds // 86400)
    if seconds % 3600 == 0:
        return "%d ч" % (seconds // 3600)
    return "%d мин" % max(1, seconds // 60)


def _started():
    code, _out, _err = _f2b(["status", JAIL])
    return code == 0


def ban(ip, seconds=86400, reason=""):
    ip = str(ip or "").strip()
    if not _valid_ip(ip):
        return False, "некорректный IP-адрес"
    if cdn.is_cloudflare_ip(ip):
        return False, ("это IP Cloudflare (edge-сервер, не посетитель) — "
                       "бан заблокирует сайт для многих людей")
    seconds, error = _as_int(seconds, 60, PERMANENT, "срок бана")
    if error:
        return False, error
    reason = str(reason or "").strip()[:200]
    s = get_settings()
    if not s.get("enabled"):
        return False, "автобан выключен — включите его на странице «Автобан»"
    if CTX.demo:
        if ip not in _demo_ips():
            _demo_ips().append(ip)
        _manual()[ip] = {"ip": ip, "reason": reason,
                         "ts": utils.now_str(),
                         "until": int(time.time()) + seconds,
                         "seconds": seconds}
        return True, "IP %s забанен %s (демо)" % (ip, _duration_text(seconds))
    if not _started():
        return False, "jail автобана не запущен — сохраните настройки ещё раз"
    code, out, _err = _f2b(["get", JAIL, "bantime"])
    try:
        old = int((out or "").strip())
    except ValueError:
        old = int(s.get("bantime") or 3600)
    changed = old != seconds
    try:
        if changed:
            code, _out, errtxt = _f2b(["set", JAIL, "bantime", str(seconds)])
            if code != 0:
                return False, "не удалось задать срок: %s" % \
                    str(errtxt)[:200]
        code, out, errtxt = _f2b(["set", JAIL, "banip", ip])
        if code != 0 and "already banned" not in (out + errtxt).lower():
            return False, "fail2ban: %s" % str(errtxt or out)[:200]
    finally:
        if changed:
            _f2b(["set", JAIL, "bantime", str(old)])
    _manual()[ip] = {"ip": ip, "reason": reason, "ts": utils.now_str(),
                     "until": int(time.time()) + seconds,
                     "seconds": seconds}
    return True, "IP %s забанен %s" % (ip, _duration_text(seconds))


def unban(ip, jail=JAIL):
    ip = str(ip or "").strip()
    if not _valid_ip(ip):
        return False, "некорректный IP-адрес"
    if jail not in (JAIL, PANEL_JAIL):
        return False, "неизвестный jail"
    if CTX.demo:
        if ip in _demo_ips():
            _demo_ips().remove(ip)
        _manual().pop(ip, None)
        return True, "IP %s разбанен (демо)" % ip
    code, out, errtxt = _f2b(["set", jail, "unbanip", ip])
    if code != 0 and "not banned" not in (out + errtxt).lower():
        return False, "fail2ban: %s" % str(errtxt or out)[:200]
    _manual().pop(ip, None)
    return True, "IP %s разбанен" % ip


def unban_all():
    if CTX.demo:
        _demo_ips()[:] = []
        _manual().clear()
        return True, "все баны сняты (демо)"
    count = 0
    for name in (JAIL, PANEL_JAIL):
        info = _jail_status(name)
        if not info:
            continue
        for row in info["banned"]:
            okc, _msg = unban(row["ip"], name)
            if okc:
                count += 1
    return True, "снято блокировок: %d" % count


# ------------------------------------------------------------- события ------
_EVENT_RE = re.compile(
    r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}),\d+ \S+ \[\d+\]: \w+ +"
    r"\[([^\]]+)\] (Ban|Unban|Restore Ban) (\S+)")
_JOURNAL_RE = re.compile(
    r"(\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2})[^ ]* \S+ "
    r"fail2ban\.actions\[\d+\]: \w+ +\[([^\]]+)\] "
    r"(Ban|Unban|Restore Ban) (\S+)")


def events(limit=50):
    if CTX.demo:
        if not get_settings().get("enabled"):
            return []
        out = []
        for ip in _demo_ips()[-limit:]:
            info = geo.decorate(ip)
            out.append({"ts": utils.now_str(), "action": "ban", "ip": ip,
                        "jail": JAIL,
                        "country_code": info.get("country_code", ""),
                        "country_name": info.get("country_name", ""),
                        "cloudflare": bool(info.get("cloudflare"))})
        return out
    lines = []
    try:
        size = os.path.getsize(F2B_LOG)
        with open(F2B_LOG, "rb") as f:
            if size > 300_000:
                f.seek(size - 300_000)
            data = f.read().decode("utf-8", "replace")
        lines = data.splitlines()
        if size > 300_000 and lines:
            lines = lines[1:]
    except OSError:
        code, out, _err = run(
            ["journalctl", "-u", "fail2ban", "-n", str(limit * 4),
             "--no-pager", "-o", "short-iso"], timeout=15, as_root=True)
        if code == 0:
            lines = (out or "").splitlines()
    out = []
    for ln in reversed(lines):
        m = _EVENT_RE.match(ln) or _JOURNAL_RE.search(ln)
        if not m:
            continue
        action = m.group(3).lower().replace("restore ", "")
        if action not in ("ban", "unban"):
            continue
        info = geo.decorate(m.group(4))
        out.append({"ts": m.group(1).replace("T", " ")[:19],
                    "action": action, "ip": m.group(4),
                    "jail": m.group(2),
                    "country_code": info.get("country_code", ""),
                    "country_name": info.get("country_name", ""),
                    "cloudflare": bool(info.get("cloudflare"))})
        if len(out) >= limit:
            break
    return out


# ------------------------------------------------------------- кандидаты ----
def _tail_lines(path, max_bytes=CANDIDATE_MAX_BYTES):
    try:
        size = os.path.getsize(path)
        with open(path, "rb") as f:
            if size > max_bytes:
                f.seek(size - max_bytes)
            data = f.read().decode("utf-8", "replace")
        lines = data.splitlines()
        if size > max_bytes and lines:
            lines = lines[1:]  # первая строка могла обрезаться
        return lines[-CANDIDATE_MAX_LINES:]
    except OSError:
        return []


def _log_ts(text):
    try:
        return dt.datetime.strptime(
            text, "%d/%b/%Y:%H:%M:%S %z").timestamp()
    except (ValueError, TypeError):
        try:
            return dt.datetime.strptime(
                str(text).split(" ")[0], "%d/%b/%Y:%H:%M:%S").timestamp()
        except (ValueError, TypeError):
            return None


def _noise_reason(code, url, ua):
    url = url or ""
    # 403/429 на статику — это hotlink-защита, а не сканер: не баним
    # (тот же ignoreregex действует и в самом fail2ban-фильтре).
    if code in ("403", "429") and STATIC_RE.search(url):
        return None
    if code in ("400", "403", "404", "405", "429"):
        if PATH_RE.search(url):
            return "разведка по путям"
        if ARGS_RE.search(url):
            return "инъекция в параметрах"
    if code in ("403", "429"):
        if not ua or ua == "-":
            return "запрос без User-Agent"
        if TOOL_UA_RE.search(ua):
            return "UA инструмента-сканера"
    return None


def _ignored_networks(settings):
    nets = []
    for item in _user_ignore_ips(settings):
        try:
            nets.append(ipaddress.ip_network(item, strict=False))
        except ValueError:
            pass
    return nets


def _is_ignored(ip, nets):
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return True
    for net in nets:
        try:
            if addr in net:
                return True
        except TypeError:
            continue
    return False


def candidates(hours=24, site_id=None, limit=50):
    """IP с наибольшим числом «мусорных» запросов за окно (по всем логам)."""
    settings = get_settings()
    nets = _ignored_networks(settings)
    cutoff = time.time() - max(1, int(hours)) * 3600
    sites = CTX.store.data.get("sites") or []
    if site_id:
        sites = [s for s in sites if s.get("id") == site_id]
    agg = {}
    for site in sites:
        path = templates.site_log_paths(site)["access"]
        for line in _tail_lines(path):
            m = stats.ACCESS_RE.match(line)
            if not m:
                continue
            ip, tstr, _meth, url, code, _size, _ref, ua = m.groups()
            ts = _log_ts(tstr)
            if ts is not None and ts < cutoff:
                continue
            reason = _noise_reason(code, url, ua)
            if not reason:
                continue
            if _is_ignored(ip, nets):
                continue
            bot = bots.bot_name(ua)
            row = agg.get(ip)
            if row is None:
                info = geo.decorate(ip)
                agg[ip] = {"ip": ip, "count": 1, "last": tstr,
                           "_ts": ts or 0, "site": site.get("domain", ""),
                           "sample": (url or "")[:160], "reason": reason,
                           "bot": bot,
                           "country_code": info.get("country_code", ""),
                           "country_name": info.get("country_name", ""),
                           "cloudflare": bool(info.get("cloudflare"))}
            else:
                row["count"] += 1
                if bot:
                    row["bot"] = bot
                if ts is not None and ts >= row["_ts"]:
                    row["_ts"] = ts
                    row["last"] = tstr
                    row["site"] = site.get("domain", "")
                    row["sample"] = (url or "")[:160]
                    row["reason"] = reason
    banned = set()
    if not CTX.demo and have("fail2ban-client"):
        banned = set(_all_banned((JAIL, PANEL_JAIL)))
    rows = sorted(agg.values(), key=lambda r: (
        1 if r.get("cloudflare") else 0, -r["count"], r["ip"]))
    for row in rows:
        row["banned"] = row["ip"] in banned
        row.pop("_ts", None)
    return rows[:max(1, min(int(limit or 50), 100))]
