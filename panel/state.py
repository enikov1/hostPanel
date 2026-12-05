# -*- coding: utf-8 -*-
"""Хранилище состояния панели: state.json + учётные данные администратора.

Состояние мутируется под state.lock (короткие секции), сохранение атомарное
(запись во временный файл + os.replace).
"""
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
    изменения. Используется как менеджер контекста."""

    def __init__(self, home):
        self.path = os.path.join(home, "state.lock")
        self.fd = None

    _held = {}  # path -> [fd, depth] (реентерабельность в процессе)

    def __enter__(self):
        if fcntl is None:
            return self
        held = _Flock._held.get(self.path)
        if held:
            held[1] += 1
            self.fd = None  # вложенный вход: ничего не открываем/не ждём
            return self
        try:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            fd = os.open(self.path, os.O_WRONLY | os.O_CREAT, 0o600)
            fcntl.flock(fd, fcntl.LOCK_EX)
            _Flock._held[self.path] = [fd, 1]
        except OSError:
            self.fd = None
        return self

    def __exit__(self, *exc):
        held = _Flock._held.get(self.path)
        if self.fd is not None and held:
            held[1] -= 1
            if held[1] <= 0:  # вложенность исчерпана — реально отпускаем
                try:
                    fcntl.flock(held[0], fcntl.LOCK_UN)
                    os.close(held[0])
                except OSError:
                    pass
                _Flock._held.pop(self.path, None)
        self.fd = None
        return False


def default_perf():
    """Профиль производительности сайта (nginx-галочки) — по умолчанию
    всё выключено: поведение существующих сайтов не меняется."""
    return {"gzip": False, "static_cache": False, "hsts": False,
            "http2": False}


def default_snippets():
    """Библиотека nginx-сниппетов сайта."""
    return {"www_redirect": False, "admin_path": "admin",
            "admin_ip": "", "upload_size": ""}


def pbkdf2(password, salt):
    import hashlib
    return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"),
                               bytes.fromhex(salt), 200_000).hex()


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
            },
            "sites": [],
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

    def _load_creds(self):
        if os.path.exists(self.cred_path):
            try:
                with open(self.cred_path, "r", encoding="utf-8") as f:
                    return json.load(f)
            except Exception as e:  # noqa: BLE001
                broken = self.cred_path + ".corrupt-" + \
                    utils.now_str().replace(" ", "-").replace(":", "")
                try:
                    os.replace(self.cred_path, broken)
                except OSError:
                    broken = ""
                utils.log("admin.json повреждён (%s)%s — создаю стандартный "
                          "вход admin/admin" %
                          (e, "; копия: " + broken if broken else ""))
        # первый запуск: стандартный вход admin/admin; панель после входа
        # сразу предложит заменить пароль на надёжный (must_change_password)
        password = "admin"
        salt = secrets.token_hex(16)
        creds = {"login": "admin", "salt": salt,
                 "hash": pbkdf2(password, salt), "created": utils.now_str(),
                 "is_default": True}  # подсказка на экране входа
        self._write_json(self.cred_path, creds)
        pw_file = os.path.join(self.home, "admin.txt")
        with open(pw_file, "w", encoding="utf-8") as f:
            f.write("Логин: admin\nПароль: admin\n\n"
                    "Это стандартный пароль первого запуска.\n"
                    "Панель предложит сменить его сразу после входа — "
                    "обязательно сделайте это.\n")
        try:
            os.chmod(pw_file, 0o600)
        except OSError:
            pass
        utils.log("Первый запуск: логин admin, пароль admin (панель "
                  "потребует сменить его после входа)")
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
            self._write_json(self.path, self.data, indent=1)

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
