# -*- coding: utf-8 -*-
"""Хранилище состояния панели: state.json + учётные данные администратора.

Состояние мутируется под state.lock (короткие секции), сохранение атомарное
(запись во временный файл + os.replace).
"""
import copy
import hmac
import json
import os
import secrets
import threading

from . import utils
from .config import SESSION_TTL  # noqa: F401 (реэкспорт для удобства)

try:
    import fcntl  # межпроцессная блокировка state.json (cron-режимы)
except ImportError:  # демо на другой ОС
    fcntl = None


class _Flock:
    """Эксклюзивная межпроцессная блокировка на файл <home>/state.lock:
    панель и cron-процессы (--cron-backup, --ssl-renew) пишут state.json
    из разных процессов — без flock последний писавший затирает чужие
    изменения.

    Реентерабельность считается отдельно для каждого пути под общим
    RLock.  Так исключены гонки словаря _held и утечка fd, из-за которой
    один поток мог навсегда оставить state.lock захваченным, а cron-
    процессы — висеть в flock.
    """

    _guard = threading.RLock()
    _states = {}  # path -> {"fd": int|None, "depth": int}

    def __init__(self, home):
        self.path = os.path.join(home, "state.lock")
        self._active = False

    def __enter__(self):
        if fcntl is None:
            return self
        _Flock._guard.acquire()
        try:
            st = _Flock._states.setdefault(
                self.path, {"fd": None, "depth": 0})
            if st["depth"] == 0:
                os.makedirs(os.path.dirname(self.path), exist_ok=True)
                fd = os.open(self.path,
                             os.O_WRONLY | os.O_CREAT |
                             getattr(os, "O_CLOEXEC", 0), 0o600)
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX)
                except OSError:
                    os.close(fd)
                    raise
                st["fd"] = fd
            st["depth"] += 1
            self._active = True
        except OSError:
            # не роняем сохранение состояния из-за недоступного lock-файла
            self._active = False
            _Flock._states.pop(self.path, None)
            _Flock._guard.release()
        return self

    def __exit__(self, *exc):
        if not self._active:
            return False
        self._active = False
        try:
            st = _Flock._states.get(self.path)
            if not st:
                return False
            st["depth"] -= 1
            if st["depth"] <= 0:
                fd = st.get("fd")
                _Flock._states.pop(self.path, None)
                if fd is not None:
                    try:
                        fcntl.flock(fd, fcntl.LOCK_UN)
                    finally:
                        os.close(fd)
        finally:
            _Flock._guard.release()
        return False


_MISSING = object()


def _freeze(obj):
    """Стабильный ключ для сравнения элементов JSON-списка."""
    try:
        return json.dumps(obj, sort_keys=True, ensure_ascii=False)
    except (TypeError, ValueError):
        return repr(obj)


def _all_keyed(lst):
    """Список объектов с id — можно сливать по id, а не целиком."""
    return isinstance(lst, list) and all(
        isinstance(x, dict) and "id" in x for x in lst)


def _merge_lists(key, base, cur, disk):
    """Слияние списков: наши изменения выигрывают, но чужие добавления
    (cron-бэкап, перевыпуск SSL) сохраняются."""
    if cur == base:
        return copy.deepcopy(disk)
    if key in ("notifications", "panel_log"):
        # очистка списка пользователем должна остаться очисткой
        if not cur and base:
            return []
        if not disk:
            return copy.deepcopy(cur)
        seen = set()
        out = []
        for item in list(cur) + list(disk):
            mark = _freeze(item)
            if mark in seen:
                continue
            seen.add(mark)
            out.append(copy.deepcopy(item))
        return out[:100] if key == "notifications" else out[:400]
    if not (_all_keyed(base) and _all_keyed(cur) and _all_keyed(disk)):
        # неизвестная структура: не пытаемся угадать — наш вариант
        return copy.deepcopy(cur)
    base_map = {x["id"]: x for x in base}
    cur_ids = {x["id"] for x in cur}
    base_ids = set(base_map)
    disk_map = {x["id"]: x for x in disk}
    out = []
    for item in cur:
        iid = item.get("id")
        bitem = base_map.get(iid)
        ditem = disk_map.get(iid)
        if bitem is not None and ditem is None and item == bitem:
            # другой процесс удалил элемент, который мы не меняли
            continue
        if bitem is not None and ditem is not None:
            if item == bitem:
                out.append(copy.deepcopy(ditem))
            else:
                # мы изменили элемент — сохраняем наши поля, но
                # подтягиваем чужие изменения (например, ssl.expires)
                merged = copy.deepcopy(item)
                _merge_into(bitem, merged, ditem)
                out.append(merged)
        else:
            out.append(copy.deepcopy(item))
    # элементы, добавленные другим процессом
    for item in disk:
        iid = item.get("id")
        if iid not in cur_ids and iid not in base_ids:
            out.append(copy.deepcopy(item))
    return out


def _merge_into(base, cur, disk):
    """Трёхсторонний merge в cur: base — последний сохранённый снапшот,
    disk — то, что сейчас на диске (мог изменить cron-процесс).
    Наши изменения выигрывают при конфликте."""
    if not isinstance(base, dict):
        base = {}
    if not isinstance(cur, dict) or not isinstance(disk, dict):
        return
    for key, dval in disk.items():
        if key not in cur:
            if key not in base:
                # ключ добавлен другим процессом
                cur[key] = copy.deepcopy(dval)
            continue
        cval = cur[key]
        bval = base.get(key, _MISSING)
        if bval is not _MISSING and cval == bval:
            # мы не меняли — забираем версию с диска
            cur[key] = copy.deepcopy(dval)
        elif isinstance(cval, dict) and isinstance(bval, dict) and \
                isinstance(dval, dict):
            _merge_into(bval, cval, dval)
        elif isinstance(cval, list) and isinstance(bval, list) and \
                isinstance(dval, list):
            cur[key] = _merge_lists(key, bval, cval, dval)
        # иначе наше изменение выигрывает
    # ключи, удалённые другим процессом, если мы их не трогали
    for key, bval in base.items():
        if key in disk:
            continue
        if key in cur and cur.get(key) == bval:
            cur.pop(key, None)


def default_perf():
    """Профиль производительности сайта (nginx-галочки) — по умолчанию
    всё выключено: поведение существующих сайтов не меняется."""
    return {"gzip": False, "static_cache": False, "hsts": False,
            "http2": False}


def default_snippets():
    """Библиотека nginx-сниппетов сайта."""
    return {"www_redirect": False, "admin_path": "admin",
            "admin_ip": "", "upload_size": ""}


def default_autoban():
    """Глобальные настройки автобана fail2ban по логам всех сайтов."""
    return {
        "enabled": False,          # выключен: бан ufw действует на весь сервер
        "maxretry": 20,            # событий до бана
        "findtime": 600,           # окно подсчёта, секунды
        "bantime": 3600,           # срок бана, секунды
        "ignoreip": ["127.0.0.1/8", "::1"],
        "trigger_paths": True,     # разведочные пути (.env, wp-config, ...)
        "trigger_args": True,      # SQLi/XSS в параметрах
        "trigger_ua": True,        # 403 при пустом/инструментальном UA
        # Полные тексты конфигов. Пусто = сгенерировать из настроек выше.
        # Непусто = используется ровно этот текст (ручной режим).
        "filter_conf": "",
        "jail_conf": "",
    }


def pbkdf2(password, salt):
    import hashlib
    return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"),
                               bytes.fromhex(salt), 200_000).hex()


def default_site_backup():
    """Расписание/хранение бэкапов конкретного сайта."""
    return {
        "enabled": False,
        "cron": "0 3 * * *",
        "keep": 7,
        "remote": "inherit",   # inherit | local | remote
        "with_db": True,
    }


def default_db_backup():
    """Расписание/хранение бэкапов конкретной базы."""
    return {
        "enabled": False,
        "cron": "0 3 * * *",
        "keep": 7,
        "remote": "inherit",
    }


def default_security():
    """Настройки безопасности нового сайта (гео/IP/лимиты/WAF)."""
    return {
        "geo_mode": "off",        # off | allow (только эти страны) | deny
        "geo_countries": [],      # коды ISO-3166 alpha-2
        "ip_allow": [],
        "ip_deny": [],
        "rate_limit": 0,          # запросов/сек, 0 = выключено
        "rate_burst": 20,
        "block_bots": False,      # блокировать плохих ботов (грубая галочка)
        "waf": False,             # базовый WAF (SQLi/XSS/скрытые файлы)
        # --- WAF 2.0: тонкие правила ---
        "geo_allow": [],          # страны, которым доступ разрешён
        "geo_deny": [],           # страны, которым доступ запрещён
        "ua_categories": [],      # id категорий ботов из config.BOT_CATEGORIES
        "ua_rules": [],           # [{"pattern": "...", "note": "..."}]
        "block_empty_ua": False,  # запросы без User-Agent
        "ref_block": [],          # домены-источники, с которых не пускаем
        "ref_allow": [],          # белый список источников (если непуст — только они)
        "block_empty_ref": False, # запросы без Referer
    }


class Store:
    """JSON-состояние панели + учётные данные администратора."""

    def __init__(self, home, demo):
        self.home = home
        self.demo = demo
        self.path = os.path.join(home, "state.json")
        self.cred_path = os.path.join(home, "admin.json")
        self.lock = threading.RLock()
        os.makedirs(home, exist_ok=True)
        for sub in ("backups", "certs", "logs", "tmp"):
            os.makedirs(os.path.join(home, sub), exist_ok=True)
        self.data = self._load_or_seed()
        self._migrate()
        # последнее сохранённое состояние нужно для трёхстороннего merge:
        # панель и cron-процессы пишут разные поля в один state.json
        self._baseline = copy.deepcopy(self.data)
        self.creds = self._load_creds()

    # -- загрузка ---------------------------------------------------------
    def _load_or_seed(self):
        if os.path.exists(self.path):
            try:
                with open(self.path, "r", encoding="utf-8") as f:
                    return json.load(f)
            except Exception as e:  # noqa: BLE001
                # не теряем повреждённый файл: сохраняем рядом для разбора
                broken = self.path + ".corrupt-" + \
                    utils.now_str().replace(" ", "-").replace(":", "")
                try:
                    os.replace(self.path, broken)
                    utils.log("state.json повреждён (%s); копия: %s — "
                              "создаю новое состояние" % (e, broken))
                except OSError:
                    utils.log("Не удалось прочитать state.json (%s), "
                              "создаю заново" % e)
        data = self._seed_base()
        if self.demo:
            from . import demo
            demo.seed_demo(data, self.home)
        self.data = data
        self.save()
        return data

    def _seed_base(self):
        return {
            "settings": {
                "panel_port": 8080,
                "backup_retention": 7,
                "auto_backup_cron": "0 3 * * *",
                "auto_backup_enabled": False,
                "theme": "dark",
                "health_interval": 60,
                "fm_restricted": True,
                "default_ip": "",
                "password_policy": {"min_len": 10, "upper": True,
                                    "digit": True, "special": False},
                "panel_allow_ips": [],
                "autoban": default_autoban(),
                "db_backups": {},
            },
            "sites": [],
            "bans": {"manual": {}},
            "ips": [],
            "dns": {"zones": []},
            "ftp": {"accounts": []},
            "sftp": {"accounts": []},
            "dbs": [],
            "backups": [],
            "cron": [],
            "notifications": [],
            "stats": {},
            "health": {},
            "packages": {"demo_installed": {}, "demo_versions": [],
                         "demo_upgradable": [], "apt_updated": ""},
            "panel_log": [],
        }

    def _migrate(self):
        """Дозаполняем поля, добавленные в новых версиях панели."""
        # Валидный JSON может быть неполным (обрезанная/старая версия,
        # ручная правка). Раньше отсутствие settings/массива роняло запуск
        # панели с KeyError — дозаполняем структуру до миграции.
        if not isinstance(self.data, dict):
            self.data = self._seed_base()
        for key, val in self._seed_base().items():
            if key not in self.data:
                self.data[key] = copy.deepcopy(val)
        if not isinstance(self.data.get("settings"), dict):
            self.data["settings"] = copy.deepcopy(
                self._seed_base()["settings"])
        self.data["settings"].setdefault("db_backups", {})
        if not isinstance(self.data["settings"].get("db_backups"), dict):
            self.data["settings"]["db_backups"] = {}
        if not isinstance(self.data.get("sites"), list):
            self.data["sites"] = []
        self.data["sites"] = [s for s in self.data["sites"]
                              if isinstance(s, dict)]
        # id сайтов должны быть точны в JavaScript (<= 2^53-1). Раньше
        # создавались 62-битные id: браузер округлял их, и карточка сайта
        # открывалась как «не найден». Переназначаем такие id и чиним parent.
        max_safe = (1 << 53) - 1
        sites = self.data.get("sites", [])
        used = {s.get("id") for s in sites}
        remap = {}
        for site in sites:
            old = site.get("id")
            if not isinstance(old, int) or old <= 0 or old > max_safe:
                new = 0
                while not new or new in used:
                    new = secrets.randbits(52)
                remap[old] = new
                used.add(new)
                site["id"] = new
        if remap:
            for site in sites:
                p = site.get("parent")
                if p in remap:
                    site["parent"] = remap[p]
        for site in self.data.get("sites", []):
            site.setdefault("parent", 0)
            site.setdefault("maintenance", False)
            # IP-привязка сайта: пусто = все интерфейсы (старое поведение)
            site.setdefault("ip", "")
            # дополнительные домены, редиректы, страницы ошибок, hotlink
            site.setdefault("aliases", [])
            site.setdefault("redirects", [])
            site.setdefault("error_pages", {})
            site.setdefault("hotlink", False)
            site.setdefault("auth_dirs", [])
            site.setdefault("cdn", "")
            site.setdefault("cdn_checked", False)
            sec = site.setdefault("security", default_security())
            for key, val in default_security().items():
                sec.setdefault(key, val)
            perf = site.setdefault("perf", default_perf())
            for key, val in default_perf().items():
                perf.setdefault(key, val)
            snip = site.setdefault("snippets", default_snippets())
            for key, val in default_snippets().items():
                snip.setdefault(key, val)
            bak = site.setdefault("backup", default_site_backup())
            for key, val in default_site_backup().items():
                bak.setdefault(key, val)
        if not isinstance(self.data.get("dbs"), list):
            self.data["dbs"] = []
        for db in self.data.get("dbs", []):
            if not isinstance(db, dict):
                continue
            bak = db.setdefault("backup", default_db_backup())
            for key, val in default_db_backup().items():
                bak.setdefault(key, val)
        # Старый код писал remote="ok" даже при ненастроенном хранилище.
        # Без точной цели такие записи больше не выдаём за «удалённо».
        if not isinstance(self.data.get("backups"), list):
            self.data["backups"] = []
        for b in self.data["backups"]:
            if isinstance(b, dict) and b.get("remote") == "ok" \
                    and not b.get("remote_target"):
                b["remote"] = ""
        self.data.setdefault("health", {})
        self.data.setdefault("packages", self._seed_base()["packages"])
        self.data.setdefault("mail", {"domains": [], "mailboxes": []})
        self.data["mail"].setdefault("aliases", [])
        self.data.setdefault("ips", [])
        self.data.setdefault("dns", {"zones": []})
        if not isinstance(self.data.get("dns"), dict):
            self.data["dns"] = {"zones": []}
        self.data["dns"].setdefault("zones", [])
        self.data.setdefault("ftp", {"accounts": []})
        if not isinstance(self.data.get("ftp"), dict):
            self.data["ftp"] = {"accounts": []}
        self.data["ftp"].setdefault("accounts", [])
        self.data.setdefault("sftp", {"accounts": []})
        if not isinstance(self.data.get("sftp"), dict):
            self.data["sftp"] = {"accounts": []}
        self.data["sftp"].setdefault("accounts", [])
        self.data["settings"].setdefault("default_ip", "")
        self.data["settings"].setdefault(
            "password_policy", {"min_len": 10, "upper": True,
                                "digit": True, "special": False})
        self.data["settings"].setdefault("panel_allow_ips", [])
        auto = self.data["settings"].setdefault("autoban", default_autoban())
        if not isinstance(auto, dict):
            self.data["settings"]["autoban"] = default_autoban()
        else:
            for key, val in default_autoban().items():
                auto.setdefault(key, val)
        bans = self.data.setdefault("bans", {"manual": {}})
        if not isinstance(bans, dict):
            self.data["bans"] = {"manual": {}}
        self.data["bans"].setdefault("manual", {})
        self.data["settings"].setdefault("ssl_autorenew_enabled", True)
        self.data["settings"].setdefault("ssl_renew_cron", "30 3,15 * * *")
        self.data["settings"].setdefault("expert_mode", False)
        self.data["settings"].setdefault("public_status", False)
        self.data["settings"].setdefault("weekly_report_enabled", False)
        self.data["settings"].setdefault(
            "notify", {"email": {"enabled": False, "host": "", "port": 587,
                                 "user": "", "pass": "", "from": "",
                                 "to": ""},
                       "tg": {"enabled": False, "token": "", "chat": ""}})
        notify = self.data["settings"]["notify"]
        notify.setdefault("email", {})
        notify.setdefault("tg", {})
        notify.setdefault("security", {"enabled": False})
        for k, v in (("host", ""), ("port", 587), ("user", ""),
                     ("pass", ""), ("from", ""), ("to", ""),
                     ("enabled", False)):
            notify["email"].setdefault(k, v)
        for k, v in (("token", ""), ("chat", ""), ("enabled", False)):
            notify["tg"].setdefault(k, v)

    def _write_admin_txt(self, login, password, note):
        """Пароль первого входа/после ротации — только в 0600-файл."""
        pw_file = os.path.join(self.home, "admin.txt")
        try:
            with open(pw_file, "w", encoding="utf-8") as f:
                f.write("Логин: %s\nПароль: %s\n\n%s\n"
                        % (login, password, note))
            try:
                os.chmod(pw_file, 0o600)
            except OSError:
                pass
        except OSError as e:
            utils.log("Не удалось записать admin.txt: %s" % e)
        return pw_file

    def _new_creds(self, password, default=False):
        salt = secrets.token_hex(16)
        return {"login": "admin", "salt": salt,
                "hash": pbkdf2(password, salt), "created": utils.now_str(),
                "is_default": bool(default)}

    def _load_creds(self):
        creds = None
        if os.path.exists(self.cred_path):
            try:
                with open(self.cred_path, "r", encoding="utf-8") as f:
                    creds = json.load(f)
                # Структурная проверка: иначе {} или обрезанный файл
                # приводят к KeyError в verify() и обрыву login без ответа.
                if not isinstance(creds, dict) or not all(
                        isinstance(creds.get(k), str) and creds.get(k)
                        for k in ("login", "salt", "hash")):
                    raise ValueError("нет login/salt/hash")
            except Exception as e:  # noqa: BLE001
                broken = self.cred_path + ".corrupt-" + \
                    utils.now_str().replace(" ", "-").replace(":", "")
                try:
                    os.replace(self.cred_path, broken)
                except OSError:
                    broken = ""
                utils.log("admin.json повреждён (%s)%s — создаю новый вход"
                          % (e, "; копия: " + broken if broken else ""))
                creds = None
        if creds is None:
            # production: случайный пароль вместо известного admin/admin;
            # demo оставляем admin/admin — это локальный режим для тестов.
            password = "admin" if self.demo else utils.gen_password(20)
            creds = self._new_creds(password, default=self.demo)
            self._write_json(self.cred_path, creds)
            if self.demo:
                note = ("Это стандартный пароль демо-режима.\n"
                        "В рабочем режиме панель генерирует случайный пароль.")
            else:
                note = ("Пароль сгенерирован автоматически при первом запуске.\n"
                        "Смените его в Настройках и удалите этот файл.")
            pw_file = self._write_admin_txt(creds["login"], password, note)
            if self.demo:
                utils.log("Демо: логин admin, пароль admin")
            else:
                utils.log("Первый запуск: сгенерирован случайный пароль "
                          "администратора (см. %s)" % pw_file)
            return creds

        # Старые установки: если в admin.json всё ещё лежит пароль admin,
        # заменяем его случайным. Иначе публичная панель остаётся с
        # известным паролем даже после обновления.
        is_admin_pw = False
        try:
            is_admin_pw = hmac.compare_digest(
                pbkdf2("admin", creds["salt"]), creds["hash"])
        except (KeyError, ValueError):
            is_admin_pw = False
        if not self.demo and is_admin_pw:
            password = utils.gen_password(20)
            creds.update(self._new_creds(password, default=False))
            creds.pop("must_change_password", None)
            self._write_json(self.cred_path, creds)
            pw_file = self._write_admin_txt(
                creds["login"], password,
                "Стандартный пароль admin был автоматически заменён\n"
                "случайным при обновлении панели.\n"
                "Смените его в Настройках и удалите этот файл.")
            utils.log("Стандартный пароль admin заменён случайным "
                      "(см. %s)" % pw_file)
            return creds
        if not self.demo and creds.get("is_default") and not is_admin_pw:
            # флаг устарел — пароль уже не стандартный
            creds["is_default"] = False
            try:
                self._write_json(self.cred_path, creds)
            except OSError:
                pass
        return creds

    # -- сохранение ---------------------------------------------------------
    def _write_json(self, path, obj, indent=1):
        """Атомарная запись JSON с правами 0600.

        Раньше admin.json/state.json писались напрямую (и с umask 022):
        обрыв записи оставлял битый файл, а секреты (пароли БД, токены)
        были читаемы всем локальным пользователям.
        """
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False, indent=indent)
            f.flush()
            try:
                os.fsync(f.fileno())
            except OSError:
                pass
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, path)

    def save(self):
        with self.lock, _Flock(self.home):
            disk = None
            try:
                with open(self.path, "r", encoding="utf-8") as f:
                    disk = json.load(f)
            except (OSError, ValueError):
                disk = None
            baseline = getattr(self, "_baseline", None)
            if isinstance(disk, dict) and isinstance(baseline, dict):
                # Панель и cron (--cron-backup/--ssl-renew) — разные
                # процессы; flock сериализует запись, но без merge
                # последний писавший затирал чужие изменения.
                _merge_into(baseline, self.data, disk)
            self._write_json(self.path, self.data, indent=1)
            self._baseline = copy.deepcopy(self.data)

    # -- журнал и уведомления ------------------------------------------------
    def notify(self, text, level="info"):
        with self.lock:
            self.data.setdefault("notifications", []).insert(
                0, {"ts": utils.now_str(), "level": level, "text": text})
            self.data["notifications"] = self.data["notifications"][:100]

    def log_action(self, text):
        """Аудит: каждая операция панели попадает в журнал."""
        with self.lock:
            entry = {"ts": utils.now_str(), "text": text}
            pl = self.data.setdefault("panel_log", [])
            pl.insert(0, entry)
            self.data["panel_log"] = pl[:400]

    # -- помощники для обработчиков -------------------------------------------
    def find_site(self, sid):
        for s in self.data.get("sites", []):
            if s["id"] == sid:
                return s
        return None

    def find_site_by_domain(self, domain):
        for s in self.data.get("sites", []):
            if s["domain"] == (domain or "").strip().lower():
                return s
        return None

    def site_domains(self):
        return [s["domain"] for s in self.data.get("sites", [])]
