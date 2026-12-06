# -*- coding: utf-8 -*-
"""Службы systemd, планировщик cron и брандмауэр ufw."""
import hashlib
import os
import re
import shlex

from .. import config
from ..context import CTX, run, have
from .. import utils
from . import geo

SERVICE_LIST = ["nginx", "apache2", "mariadb", "mysql", "php8.3-fpm",
                "php8.2-fpm", "php8.1-fpm", "php8.0-fpm", "php7.4-fpm",
                "redis-server", "memcached", "fail2ban", "postfix",
                "dovecot", "cron", "certbot.timer"]

DEMO_SERVICE_STATES = {
    "nginx": "active", "apache2": "active", "mariadb": "active",
    "php8.2-fpm": "active", "php8.1-fpm": "active", "fail2ban": "active",
    "cron": "active", "php7.4-fpm": "inactive", "postfix": "inactive",
    "dovecot": "inactive", "redis-server": "active", "memcached": "inactive",
    "certbot.timer": "active",
}


def _human_uptime(sec):
    """Секунды -> «3 дн. 02:15» / «02:15:40»."""
    if sec <= 0:
        return "—"
    days, rem = divmod(int(sec), 86400)
    hours, rem = divmod(rem, 3600)
    minutes = rem // 60
    if days:
        return "%d дн. %02d:%02d" % (days, hours, minutes)
    return "%02d:%02d:%02d" % (hours, minutes, rem % 60)


def detect_services():
    """Список служб + состояние + как долго работает + когда перезапускалась.

    Время работы считаем по ActiveEnterTimestampMonotonic (микросекунды от
    загрузки) относительно /proc/uptime — не зависит от локали и часового
    пояса, в отличие от ActiveEnterTimestamp.
    """
    import datetime as dt
    result = []
    if CTX.demo:
        import random
        for name, state in DEMO_SERVICE_STATES.items():
            up = random.randint(3600, 600000)
            result.append({
                "name": name, "state": state, "exists": True,
                "uptime_sec": up, "uptime_h": _human_uptime(up),
                "since": (dt.datetime.now() -
                          dt.timedelta(seconds=up)).strftime("%Y-%m-%d %H:%M:%S")})
        return result
    try:
        with open("/proc/uptime") as f:
            sys_uptime = float(f.read().split()[0])
    except (OSError, ValueError, IndexError):
        sys_uptime = 0.0
    for name in SERVICE_LIST:
        code, out, _ = run(["systemctl", "show", name, "-p", "ActiveState",
                            "-p", "ActiveEnterTimestampMonotonic",
                            "-p", "LoadState"], timeout=10)
        state = ""
        mono = 0
        load = ""
        for line in out.splitlines():
            if line.startswith("ActiveState="):
                state = line.split("=", 1)[1].strip()
            elif line.startswith("ActiveEnterTimestampMonotonic="):
                try:
                    mono = int(line.split("=", 1)[1])
                except ValueError:
                    mono = 0
            elif line.startswith("LoadState="):
                load = line.split("=", 1)[1].strip()
        # not-found — systemctl show создаёт заглушку несуществующего юнита
        if load == "not-found" or (code == 4 and not state and not mono):
            continue  # юнит не существует — не показываем
        uptime_sec = 0
        since = ""
        if state == "active" and mono > 0 and sys_uptime > 0:
            uptime_sec = max(0, int(sys_uptime - mono / 1_000_000))
            since = (dt.datetime.now() -
                     dt.timedelta(seconds=uptime_sec)).strftime(
                         "%Y-%m-%d %H:%M:%S")
        result.append({"name": name, "state": state or "unknown",
                       "exists": True, "uptime_sec": uptime_sec,
                       "uptime_h": _human_uptime(uptime_sec), "since": since})
    # mysql.service на Debian/Ubuntu — алиас mariadb.service: в списке
    # это выглядело как две одинаковые работающие СУБД.
    by_name = {r["name"]: r for r in result}
    maria, mysql = by_name.get("mariadb"), by_name.get("mysql")
    if maria and mysql and (mysql.get("since") == maria.get("since")
                            or not mysql.get("since")):
        result = [r for r in result if r["name"] != "mysql"]
    return result


def restart(name):
    if not re.match(r"^[a-zA-Z0-9@._\-]+$", name or ""):
        return False, "некорректное имя службы"
    if CTX.demo:
        return True, "демо: служба %s перезапущена" % name
    code, out, err = run(["systemctl", "restart", name], timeout=60,
                         as_root=True)
    ok = code == 0
    if ok:
        CTX.store.notify("Служба %s перезапущена" % name)
    return ok, (err.strip() or out.strip() or ("готово" if ok else "ошибка"))


# ---------------------------------------------------------------- cron ---
CRON_BEGIN = "# --- HOSTPANEL BEGIN ---"
CRON_END = "# --- HOSTPANEL END ---"


def cron_read_system():
    if CTX.demo:
        return []
    code, out, _ = run(["crontab", "-l"], as_root=True)
    if code != 0:
        return []
    inside = False
    jobs = []
    wrap = os.path.join(CTX.home, "cronwrap.sh")
    for line in out.splitlines():
        if CRON_BEGIN in line:
            inside = True
            continue
        if CRON_END in line:
            inside = False
            continue
        if inside and line.strip() and not line.strip().startswith("#"):
            # строки-обёртки показываем в исходном виде «расписание команда»
            if "HP_CMD='" in line and wrap in line:
                head, _, rest = line.partition(" HP_CMD='")
                cmd, _, _ = rest.rpartition("' " + wrap)
                if cmd:
                    line = head + " " + cmd.replace("'\\''", "'")
            jobs.append(line)
    return jobs


def cron_log_slot(command):
    """Путь к журналу задачи с данной командой (или None)."""
    for j in _cron_system_jobs(CTX.store.data):
        if j["command"] == command:
            return cron_log_path(command)
    return None


CRON_WRAP = """#!/bin/sh
# HostPanel: обёртка cron-задачи — пишет журнал запуска в LOG.
# Команда приходит в переменной HP_CMD (панель экранирует её сама).
LOG="$1"
{
  echo "=== $(date '+%Y-%m-%d %H:%M:%S') запускаю: $HP_CMD"
  out=$(eval "$HP_CMD" 2>&1); code=$?
  [ -n "$out" ] && echo "$out" | tail -n 25
  echo "[код завершения: $code]"
} >> "$LOG" 2>&1
# ротация: держим последние 400 строк
if [ "$(wc -l < "$LOG")" -gt 500 ]; then
  tail -n 400 "$LOG" > "$LOG.tmp" && mv "$LOG.tmp" "$LOG"
fi
"""


def cron_log_path(command):
    """Файл журнала задачи: стабильный хеш команды.

    Раньше слот был порядковым номером; добавление/удаление задачи
    сдвигало слоты, и в журнал одной задачи попадали строки другой.
    """
    digest = hashlib.sha256(str(command).encode("utf-8")).hexdigest()[:12]
    return os.path.join(config.CRON_LOG_DIR, "cmd-%s.log" % digest)


def _cronwrap_ensure():
    """Создаёт/обновляет обёртку cronwrap.sh в домашней папке панели."""
    path = os.path.join(CTX.home, "cronwrap.sh")
    try:
        with open(path, "w", encoding="utf-8") as f:
            f.write(CRON_WRAP)
        os.chmod(path, 0o755)
        os.makedirs(config.CRON_LOG_DIR, exist_ok=True)
    except OSError:
        return ""
    return path


def _panel_cron_cmd(flag):
    """Команда системной задачи с явным путём к пакету panel.

    cron запускает задачи из /root без PYTHONPATH — `python3 -m panel`
    падал с «No module named panel», поэтому автобэкап/продление SSL/
    отчёт молча не работали.
    """
    home = shlex.quote(CTX.home or config.DEFAULT_HOME)
    return "cd %s && PYTHONPATH=%s python3 -m panel %s" % (home, home, flag)


def _cron_system_jobs(st):
    """Итоговый список задач, попадающих в crontab: включённые +
    служебные панели (автобэкап, автопродление SSL). Порядок задаёт
    номера слотов журналов."""
    jobs = [j for j in st.get("cron", []) if j.get("enabled", True)]
    # Индивидуальные расписания бэкапов сайтов и баз.
    for site in st.get("sites", []):
        b = site.get("backup") or {}
        expr = str(b.get("cron") or "").strip()
        if b.get("enabled") and valid_cron_expr(expr):
            jobs.append({
                "expr": expr,
                "command": _panel_cron_cmd("--backup-site %d"
                                           % int(site.get("id") or 0)),
                "comment": "бэкап сайта %s" % (site.get("domain") or "")})
    db_cfg = (st.get("settings", {}).get("db_backups") or {})
    for key, b in db_cfg.items():
        if not isinstance(b, dict) or not b.get("enabled"):
            continue
        expr = str(b.get("cron") or "").strip()
        if valid_cron_expr(expr):
            jobs.append({
                "expr": expr,
                "command": _panel_cron_cmd("--backup-db %s"
                                           % shlex.quote(str(key))),
                "comment": "бэкап базы %s" % str(key).split(":", 1)[-1]})
    if st["settings"].get("auto_backup_enabled"):
        jobs.append({"expr": st["settings"].get("auto_backup_cron",
                                                "0 3 * * *"),
                     "command": _panel_cron_cmd("--cron-backup"),
                     "comment": "автобэкап"})
    if st["settings"].get("ssl_autorenew_enabled", True):
        jobs.append({"expr": st["settings"].get("ssl_renew_cron",
                                                "30 3,15 * * *"),
                     "command": _panel_cron_cmd("--ssl-renew"),
                     "comment": "автопродление SSL"})
    if st["settings"].get("weekly_report_enabled"):
        jobs.append({"expr": "0 9 * * 1",
                     "command": _panel_cron_cmd("--weekly-report"),
                     "comment": "еженедельный отчёт"})
    # IP-сертификат панели живёт ~6 дней: отдельная частая проверка.
    # Job добавляется, только если сертификат панели уже настроен.
    # Добавляем последним, чтобы не сдвигать слоты журналов старых задач.
    try:
        from . import panelcert
        if panelcert.is_configured():
            jobs.append({"expr": "17 */6 * * *",
                         "command": _panel_cron_cmd("--panel-cert-renew"),
                         "comment": "сертификат панели"})
    except Exception:  # noqa: BLE001 — cron не должен падать из-за этого
        pass
    return jobs


def cron_read_log(command):
    """Журнал запусков задачи с данной командой (последние 60 строк)."""
    for j in _cron_system_jobs(CTX.store.data):
        if j["command"] == command:
            path = cron_log_path(command)
            try:
                with open(path, encoding="utf-8",
                          errors="replace") as f:
                    lines = f.read().splitlines()
            except OSError:
                return []
            return lines[-60:]
    return []


def cron_write_system(jobs):
    if CTX.demo:
        return True, ""
    wrap = _cronwrap_ensure()
    code, out, _ = run(["crontab", "-l"], as_root=True)
    current = out if code == 0 else ""
    lines, inside = [], False
    for line in current.splitlines():
        if CRON_BEGIN in line:
            inside = True
            continue
        if CRON_END in line:
            inside = False
            continue
        if not inside:
            lines.append(line)
    block = [CRON_BEGIN]
    for j in jobs:
        if not j.get("enabled", True):
            continue
        if wrap:
            # команду передаём через переменную окружения — кавычки
            # внутри команды не ломают строку crontab; % в crontab
            # означает перевод строки — экранируем как \%
            esc = j["command"].replace("'", "'\\''").replace("%", "\\%")
            block.append("%s HP_CMD='%s' %s %s"
                         % (j["expr"], esc, wrap,
                            cron_log_path(j["command"])))
        else:
            block.append("%s %s" % (j["expr"], j["command"]))
    block.append(CRON_END)
    lines += block
    code, _out, err = run(["crontab", "-"],
                          input_text="\n".join(lines) + "\n", as_root=True)
    if code != 0:
        msg = (err or "код %s" % code)[:150]
        CTX.store.notify("Не удалось записать crontab: %s" % msg, "error")
        return False, msg
    return True, ""


VALID_CRON_EXPR = re.compile(
    r"^(\S+\s+){4}\S+$")

# (имя, минимум, максимум) полей crontab: мин час день месяц день_недели
_CRON_FIELD_RANGES = (
    ("минуты", 0, 59), ("часы", 0, 23), ("день месяца", 1, 31),
    ("месяц", 1, 12), ("день недели", 0, 7),
)


def valid_cron_expr(expr):
    """Проверяет выражение cron целиком: 5 полей, каждое — *, число,
    диапазон a-b, список через запятую, с опциональным шагом /n.
    Значения вне допустимых диапазонов (например, 99 минут) отвергаются:
    иначе crontab целиком отклоняется демоном cron."""
    if not VALID_CRON_EXPR.match(expr or ""):
        return False
    parts = expr.split()
    if len(parts) != 5:
        return False
    for field, (_name, lo, hi) in zip(parts, _CRON_FIELD_RANGES):
        if not re.match(r"^[0-9*/,\-]+$", field):
            return False
        for piece in field.split(","):
            if not piece:
                return False
            base, _sep, step = piece.partition("/")
            if "/" in piece and (not step.isdigit() or int(step) == 0):
                return False
            if base == "*":
                continue
            m = re.match(r"^(\d+)(?:-(\d+))?$", base)
            if not m:
                return False
            a = int(m.group(1))
            b = int(m.group(2)) if m.group(2) else a
            if a < lo or b > hi or a > b:
                return False
    return True


# ----------------------------------------------------------- брандмауэр ---
def firewall_status():
    if CTX.demo:
        return {"active": True, "backend": "ufw (демо)",
                "rules": [
                    {"number": 1, "port": "22", "proto": "tcp",
                     "action": "allow", "direction": "in", "source": "",
                     "from": "из любой сети", "comment": "SSH"},
                    {"number": 2, "port": "80", "proto": "tcp",
                     "action": "allow", "direction": "in", "source": "",
                     "from": "из любой сети", "comment": "HTTP"},
                    {"number": 3, "port": "443", "proto": "tcp",
                     "action": "allow", "direction": "in", "source": "",
                     "from": "из любой сети", "comment": "HTTPS"},
                    {"number": 4, "port": "3306", "proto": "tcp",
                     "action": "deny", "direction": "in", "source": "",
                     "from": "из любой сети",
                     "comment": "MySQL только локально"},
                ],
                "banned": ["45.155.205.11", "185.222.57.90"]}
    if have("ufw"):
        code, out, _ = run(["ufw", "status", "numbered"], as_root=True)
        rules = []
        active = out.startswith("Status: active")
        for line in out.splitlines()[3:]:
            # формат: "[ 1] 22/tcp  ALLOW IN  Anywhere (v6)"
            m = re.match(r"\[\s*(\d+)\]\s+(\S+)\s+"
                         r"(ALLOW|DENY|REJECT|LIMIT)"
                         r"(?:\s+(IN|OUT|FWD))?\s+(.*)", line)
            if not m:
                continue
            number = int(m.group(1))
            port_proto = m.group(2)
            action = m.group(3).lower()
            direction = (m.group(4) or "in").lower()
            rest = m.group(5).strip()
            comment = ""
            mc = re.search(r"\(comment '([^']*)'\)", rest)
            if mc:
                comment = mc.group(1)
                rest = rest.replace(mc.group(0), "").strip()
            source = ""
            if rest.startswith("Anywhere"):
                if "(v6)" in rest:
                    source = "::/0"
                    frm = "из любой сети (IPv6)"
                else:
                    frm = "из любой сети"
            else:
                # "1.2.3.4" / "1.2.3.4/24" / "2001:db8::/32"
                source = rest.split()[0] if rest else ""
                frm = source + (" (IPv6)" if ":" in source else "")
                if " on " in rest:
                    frm += " · " + rest.split(" on ", 1)[1]
            parts = port_proto.split("/")
            rules.append({"number": number,
                          "port": parts[0],
                          "proto": (parts + ["tcp"])[1],
                          "action": action, "direction": direction,
                          "source": source, "from": frm,
                          "comment": comment})
        for rule in rules:
            info = geo.decorate(rule.get("source") or "")
            if info:
                rule["source_info"] = info
        banned = []
        try:
            from . import f2b
            banned = f2b.all_banned_ips()
        except Exception:  # noqa: BLE001 — fail2ban не обязан быть установлен
            banned = []
        return {"active": active, "backend": "ufw", "rules": rules,
                "banned": banned}
    return {"active": False, "backend": "не найден (ufw не установлен)",
            "rules": [], "banned": []}


def _valid_port_spec(port):
    if not re.match(r"^\d{1,5}(/\d{1,5})?(:\d{1,5})?$", str(port or "")):
        return False
    for part in re.split(r"[:/]", str(port)):
        if not (1 <= int(part) <= 65535):
            return False
    return True


def _firewall_validate(port, action, proto, direction, source, comment):
    """Общая проверка полей правила. (ok, error, clean dict)."""
    import ipaddress
    port = str(port or "").strip()
    if not _valid_port_spec(port):
        return False, "некорректный порт (пример: 80, 3000:3010, 60000/udp)", None
    action = str(action or "allow").lower()
    if action not in ("allow", "deny", "reject", "limit"):
        return False, "недопустимое действие", None
    proto = str(proto or "tcp").lower()
    if proto not in ("tcp", "udp", "both"):
        return False, "недопустимый протокол (tcp/udp/both)", None
    direction = str(direction or "in").lower()
    if direction not in ("in", "out"):
        return False, "направление: in или out", None
    source = str(source or "").strip()
    if source and source.lower() not in ("any", "anywhere"):
        try:
            ipaddress.ip_network(source, strict=False)
        except ValueError:
            return False, ("некорректный источник: IP, CIDR или пусто "
                           "(любой адрес)"), None
    elif source.lower() in ("any", "anywhere"):
        source = ""
    bad = chr(39) + chr(34) + chr(13) + chr(10)
    comment = str(comment or "")
    for ch in bad:
        comment = comment.replace(ch, "")
    return True, "", {"port": port, "action": action, "proto": proto,
                      "direction": direction, "source": source,
                      "comment": comment.strip()[:100]}


def firewall_add(port, action="allow", proto="tcp", comment="",
                 source="", direction="in"):
    okc, err, rule = _firewall_validate(port, action, proto, direction,
                                        source, comment)
    if not okc:
        return False, err
    if CTX.demo:
        return True, "демо: правило добавлено"
    if not have("ufw"):
        return False, "ufw не установлен"
    cmd = ["ufw", rule["action"], rule["direction"]]
    if rule["proto"] != "both":
        cmd += ["proto", rule["proto"]]
    if rule["source"]:
        cmd += ["from", rule["source"]]
    cmd += ["to", "any", "port", rule["port"]]
    if rule["comment"]:
        cmd += ["comment", rule["comment"]]
    code, _, err = run(cmd, as_root=True)
    return code == 0, err


def _firewall_rule(number):
    for r in firewall_status()["rules"]:
        if r.get("number") == number:
            return r
    return None


def firewall_delete(number):
    try:
        number = int(number)
    except (TypeError, ValueError):
        return False, "некорректный номер правила"
    if number <= 0:
        return False, "некорректный номер правила"
    if CTX.demo:
        return True, "демо: правило удалено"
    if not have("ufw"):
        return False, "ufw не установлен"
    code, out, err = run(["ufw", "--force", "delete", str(number)],
                         as_root=True)
    if code != 0:
        return False, (err or out or "ufw delete: ошибка")[:300]
    return True, "правило удалено"


def firewall_update(number, port, action="allow", proto="tcp",
                    comment="", source="", direction="in"):
    """Меняет правило: удаляет старое и добавляет новое.

    Перед удалением запоминаем старое правило; если добавление не удалось,
    пытаемся вернуть его, чтобы не оставить порт без защиты.
    """
    try:
        number = int(number)
    except (TypeError, ValueError):
        return False, "некорректный номер правила"
    old = _firewall_rule(number)
    if not old:
        return False, "правило не найдено"
    okc, err, _rule = _firewall_validate(port, action, proto, direction,
                                         source, comment)
    if not okc:
        return False, err
    if CTX.demo:
        return True, "демо: правило изменено"
    okc, msg = firewall_delete(number)
    if not okc:
        return False, msg
    okc, msg = firewall_add(port, action, proto, comment, source, direction)
    if okc:
        return True, "правило изменено"
    # откат: возвращаем прежнее правило
    firewall_add(old.get("port"), old.get("action"), old.get("proto"),
                 old.get("comment"), old.get("source"),
                 old.get("direction"))
    return False, "не удалось применить новое правило: %s" % (msg or "")


def journal(name, lines=200):
    """Последние строки journalctl службы — просмотр логов из панели."""
    if not re.match(r"^[a-zA-Z0-9@._\-]+$", name or ""):
        return None, "некорректное имя службы"
    try:
        n = max(10, min(int(lines or 200), 1000))
    except (TypeError, ValueError):
        n = 200
    code, out, err = run(["journalctl", "-u", name, "-n", str(n),
                          "--no-pager", "-o", "short-iso"], timeout=30)
    if code != 0 and not out:
        return None, (err or "журнал недоступен").strip()
    return (out or "").splitlines(), ""
