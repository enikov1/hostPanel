# -*- coding: utf-8 -*-
"""Веб-почта: установка бесплатных клиентов в сайт панели.

Клиенты:
  * SnappyMail — лёгкий, без базы данных, PHP 8.2+;
  * Roundcube  — классический, MySQL + PHP 8.1+.

Оба ставятся в <docroot>/webmail выбранного PHP-сайта. nginx получает
отдельный location, который закрывает data/config/temp от прямого
доступа. Управление — только через API панели (CLI не нужен).
"""
import hashlib
import json
import os
import re
import secrets
import shutil
import socket
import tarfile
import tempfile
import urllib.request
from pathlib import Path

from ..context import CTX, STATE_LOCK, run, have
from .. import config, utils
from . import db as db_mod

CLIENTS = {
    "snappymail": {
        "name": "SnappyMail",
        "version": "3.2.1",
        "php_min": (8, 2),
        "url": ("https://github.com/the-djmaze/snappymail/releases/"
                "download/v3.2.1/snappymail-3.2.1.tar.gz"),
        "sha256": "3f950278226979fb72cc01844cd98a264e7ec60f72c8c88969533bd60a2c76ee",
        "description": "Лёгкий веб-клиент без базы данных. IMAP/SMTP, "
                       "тёмная тема, русский язык.",
        "modules": ("mbstring", "openssl", "zip"),
    },
    "roundcube": {
        "name": "Roundcube",
        "version": "1.7.7",
        "php_min": (8, 1),
        "url": ("https://github.com/roundcube/roundcubemail/releases/"
                "download/1.7.7/roundcubemail-1.7.7-complete.tar.gz"),
        "sha256": "cc9358a27cda7b3e62c4b6758897bc0f132fe58420d02b2e842be7e10a1dd3fb",
        "description": "Классический веб-клиент с адресной книгой, "
                       "календарём и плагинами.",
        "modules": ("intl", "mbstring", "pdo_mysql", "gd", "zip"),
    },
}

# GitHub отдаёт релизы через редирект на objects.githubusercontent.com.
_DOWNLOAD_HOSTS = {
    "github.com", "objects.githubusercontent.com",
    "release-assets.githubusercontent.com", "codeload.github.com",
}
_MAX_DOWNLOAD = 120 * 1024 * 1024
_MODULE_PKG = {"pdo_mysql": "mysql", "sqlite3": "sqlite3"}


def _task_log(line):
    from .packages import _task_log as log_line
    log_line(line)


def _apps(site):
    apps = site.get("apps")
    if not isinstance(apps, dict):
        apps = {}
        site["apps"] = apps
    return apps


def _set_state(domain, info=None, remove=False):
    """Актуальный site из хранилища, а не устаревшая ссылка фоновой задачи."""
    with STATE_LOCK:
        for site in CTX.store.data.get("sites", []):
            if site.get("domain") != domain:
                continue
            apps = _apps(site)
            if remove:
                apps.pop("webmail", None)
                if not apps:
                    site.pop("apps", None)
            else:
                apps["webmail"] = info
            CTX.store.save()
            return site
    return None


def _site(domain):
    for site in CTX.store.data.get("sites", []):
        if site.get("domain") == domain:
            return site
    return None


def _docroot(site):
    raw = str(site.get("docroot") or "")
    base = Path(raw if os.path.isabs(raw) else os.path.join(CTX.home, raw))
    if site.get("engine_cld") or (base / "public" / "index.php").is_file():
        base = base / "public"
    root = Path(CTX.www_root).resolve()
    doc = base.resolve()
    if doc == root or not doc.is_relative_to(root):
        return None
    return doc


def _target(site):
    doc = _docroot(site)
    if doc is None:
        return None
    return doc / "webmail"


def _safe_url(url):
    from urllib.parse import urlsplit
    parts = urlsplit(url)
    if parts.scheme != "https" or parts.hostname not in _DOWNLOAD_HOSTS:
        raise RuntimeError("недопустимый источник загрузки")
    for info in socket.getaddrinfo(parts.hostname, 443,
                                   proto=socket.IPPROTO_TCP):
        import ipaddress
        ip = ipaddress.ip_address(info[4][0])
        if (ip.is_private or ip.is_loopback or ip.is_link_local or
                ip.is_reserved or ip.is_multicast):
            raise RuntimeError("источник загрузки резолвится в "
                               "недопустимый адрес")


class _SafeRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _safe_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _download(url, dest, sha256=""):
    # архив всегда кладём во временную папку установщика
    dest_path = Path(dest).resolve()
    tmp_root = Path(tempfile.gettempdir()).resolve()
    if not dest_path.is_relative_to(tmp_root) or \
            dest_path.name != "webmail.tar.gz":
        raise RuntimeError("некорректный путь архива")
    _safe_url(url)
    opener = urllib.request.build_opener(
        _SafeRedirect(), urllib.request.HTTPSHandler())
    req = urllib.request.Request(
        url, headers={"User-Agent": "HostPanel/" + config.VERSION})
    digest = hashlib.sha256()
    total = 0
    with opener.open(req, timeout=180) as resp:
        if resp.status != 200:
            raise RuntimeError("загрузка вернула код %s" % resp.status)
        with open(dest_path, "wb") as f:
            while True:
                chunk = resp.read(1024 * 1024)
                if not chunk:
                    break
                total += len(chunk)
                if total > _MAX_DOWNLOAD:
                    raise RuntimeError("архив слишком большой")
                digest.update(chunk)
                f.write(chunk)
    if not total:
        raise RuntimeError("получен пустой архив")
    if sha256 and digest.hexdigest().lower() != sha256.lower():
        raise RuntimeError("контрольная сумма архива не совпала")


def _extract(archive, dest):
    with tarfile.open(archive, "r:gz") as tf:
        members = []
        for m in tf.getmembers():
            name = os.path.normpath(m.name)
            if name.startswith("..") or os.path.isabs(name):
                continue
            members.append(m)
        try:
            tf.extractall(dest, members=members, filter="data")
        except TypeError:
            tf.extractall(dest, members=members)


def _root_of(extract):
    extract = Path(extract).resolve()
    items = list(extract.iterdir())
    if len(items) == 1 and items[0].is_dir() and \
            not (extract / "index.php").exists():
        root = items[0].resolve()
    else:
        root = extract
    if root != extract and not root.is_relative_to(extract):
        raise RuntimeError("некорректная структура архива")
    if not (root / "index.php").is_file():
        raise RuntimeError("в архиве нет index.php")
    return root


def _php_version(site):
    php = str(site.get("php") or "")
    code, out, _ = run(["php%s" % php, "-r", "echo PHP_VERSION;"], timeout=15)
    if code != 0:
        return None
    m = re.match(r"(\d+)\.(\d+)", (out or "").strip())
    return (int(m.group(1)), int(m.group(2))) if m else None


def _modules(site):
    php = str(site.get("php") or "")
    code, out, _ = run(["php%s" % php, "-m"], timeout=20)
    return set((out or "").lower().split()) if code == 0 else set()


def _install_modules(site, wanted):
    php = str(site.get("php") or "")
    have_mods = _modules(site)
    missing = [m for m in wanted if m not in have_mods]
    if not missing:
        return
    pkgs = ["php%s-%s" % (php, _MODULE_PKG.get(m, m)) for m in missing]
    _task_log("устанавливаю PHP-модули: %s" % ", ".join(missing))
    code, out, err = run(["apt-get", "install", "-y"] + pkgs,
                         as_root=True, timeout=900)
    if code != 0:
        raise RuntimeError("PHP-модули не установились: %s"
                           % ((err or out or "")[:250]))


def _php_hash(site, password, kind="password"):
    php = "php%s" % (site.get("php") or "")
    code, out, err = run(
        [php, "-r", '$p=trim(fgets(STDIN)); echo password_hash($p, '
                    'PASSWORD_DEFAULT);'],
        input_text=password + "\n", timeout=20)
    if code != 0 or not (out or "").startswith("$"):
        raise RuntimeError("не удалось создать хеш пароля: %s"
                           % ((err or "")[:200]))
    return out.strip()


def _write_ini(path, text):
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    os.chmod(path, 0o640)


def _configure_snappymail(site, root, password):
    data = root / "data" / "_data_" / "_default_"
    for sub in ("configs", "domains", "storage"):
        (data / sub).mkdir(parents=True, exist_ok=True)
    # application.ini: только нужные нам значения, остальные берутся
    # из defaults самого SnappyMail.
    ini = (
        "[webmail]\n"
        "title = \"Веб-почта\"\n"
        "\n"
        "[security]\n"
        "admin_login = \"admin\"\n"
        "admin_password = \"%s\"\n"
        % _php_hash(site, password))
    _write_ini(data / "configs" / "application.ini", ini)
    domains = (CTX.store.data.get("mail") or {}).get("domains") or []
    for dm in domains:
        name = str(dm.get("domain") or "").strip().lower()
        if not re.match(r"^[a-z0-9.-]+$", name):
            continue
        cfg = {
            "IMAP": {"host": "127.0.0.1", "port": 143, "type": 0,
                     "shortLogin": False},
            "SMTP": {"host": "127.0.0.1", "port": 587, "type": 0,
                     "shortLogin": False, "useAuth": True},
            "Sieve": {"enabled": False, "host": "", "port": 0, "type": 0},
            "whiteList": "",
        }
        _write_ini(data / "domains" / (name + ".json"),
                   json.dumps(cfg, ensure_ascii=False, indent=2))


def _mysql_import(db_name, sql):
    code, out, err = run(["mysql", "-D", db_name], input_text=sql,
                         as_root=True, timeout=180)
    if code != 0:
        raise RuntimeError("схема MySQL не применилась: %s"
                           % ((err or out or "")[:300]))


def _configure_roundcube(site, root):
    suffix = re.sub(r"[^a-z0-9]", "", site["domain"].lower())[:12] or "site"
    db_name = ("webmail_" + suffix)[:32]
    db_user = ("wm_" + suffix)[:32]
    db_pass = secrets.token_urlsafe(18)
    okc, err = db_mod.create(db_name, db_user, db_pass, "mysql")
    if okc:
        try:
            sql_file = root / "SQL" / "mysql.initial.sql"
            _mysql_import(db_name, sql_file.read_text(encoding="utf-8"))
        except Exception:
            db_mod.delete(db_name, "mysql")
            run(["mysql", "-e", "DROP USER IF EXISTS '%s'@'localhost';"
                 % db_user], as_root=True, timeout=30)
            raise
    else:
        raise RuntimeError("база для Roundcube: %s" % err)
    des = secrets.token_hex(12)
    config = (
        "<?php\n"
        "$config['db_dsnw'] = 'mysql://%s:%s@localhost/%s';\n"
        "$config['des_key'] = '%s';\n"
        "$config['imap_host'] = 'localhost:143';\n"
        "$config['smtp_host'] = 'localhost:587';\n"
        "$config['smtp_user'] = '%%u';\n"
        "$config['smtp_pass'] = '%%p';\n"
        "$config['skin'] = 'elastic';\n"
        "$config['language'] = 'ru_RU';\n"
        "$config['plugins'] = ['archive', 'zipdownload'];\n"
        "$config['enable_installer'] = false;\n"
        "$config['create_default_folders'] = true;\n"
        % (db_user, db_pass, db_name, des))
    (root / "config").mkdir(exist_ok=True)
    (root / "temp").mkdir(exist_ok=True)
    (root / "logs").mkdir(exist_ok=True)
    _write_ini(root / "config" / "config.inc.php", config)
    shutil.rmtree(root / "installer", ignore_errors=True)
    return {"db_name": db_name, "db_user": db_user}


def _state_info(site, client, version, password=""):
    ssl = (site.get("ssl") or {}).get("kind", "none")
    scheme = "https" if ssl != "none" else "http"
    return {
        "client": client,
        "version": version,
        "url": "%s://%s/webmail/" % (scheme, site["domain"]),
        "installed_at": utils.now_str(),
        "password": password,
        "user": "admin",
    }


def install(site_domain, client):
    """Запускает установку в фоне. (ok, message)."""
    if client not in CLIENTS:
        return False, "неизвестный веб-клиент"
    site = _site(site_domain)
    if not site:
        return False, "сайт не найден"
    if not site.get("php"):
        return False, "для веб-почты нужен PHP-сайт"

    from .packages import _run_bg

    if CTX.demo:
        def demo_job():
            _task_log("демо: установка %s в %s"
                      % (CLIENTS[client]["name"], site_domain))
            _set_state(site_domain, _state_info(site, client,
                                                CLIENTS[client]["version"],
                                                "demo"))
        return _run_bg("webmail-install", demo_job)

    target = _target(site)
    if target is None:
        return False, "папка сайта вне /var/www"
    if target.exists():
        return False, "веб-почта уже установлена в этом сайте"
    ver = _php_version(site)
    need = CLIENTS[client]["php_min"]
    if ver is None:
        return False, "PHP не запускается"
    if ver < need:
        return False, "нужен PHP %d.%d+ (сейчас %d.%d)" % (
            need[0], need[1], ver[0], ver[1])

    def job():
        tmp = tempfile.mkdtemp(prefix="webmail-")
        db_info = {}
        try:
            _task_log("проверяю PHP-модули…")
            _install_modules(site, CLIENTS[client]["modules"])
            _task_log("скачиваю %s %s…" % (CLIENTS[client]["name"],
                                           CLIENTS[client]["version"]))
            archive = os.path.join(tmp, "webmail.tar.gz")
            _download(CLIENTS[client]["url"], archive,
                      CLIENTS[client].get("sha256", ""))
            extract = os.path.join(tmp, "unpack")
            os.makedirs(extract)
            _extract(archive, extract)
            root = _root_of(extract)
            target.parent.mkdir(parents=True, exist_ok=True)
            if target.exists():
                raise RuntimeError("папка webmail уже существует")
            shutil.copytree(root, target)
            password = ""
            if client == "snappymail":
                password = secrets.token_urlsafe(12)
                _configure_snappymail(site, target, password)
            else:
                _task_log("создаю базу Roundcube…")
                db_info = _configure_roundcube(site, target)
            run(["chown", "-R", "www-data:www-data", str(target)],
                as_root=True, timeout=120)
            info = _state_info(site, client, CLIENTS[client]["version"],
                               password)
            info.update(db_info)
            live = _set_state(site["domain"], info)
            if not live:
                raise RuntimeError("сайт исчез из состояния")
            from . import templates
            okc, err = templates.write_site_configs(live)
            if not okc:
                raise RuntimeError("конфиг nginx: %s" % err)
            run(["systemctl", "reload", "nginx"], as_root=True, timeout=30)
            _task_log("готово: %s" % info["url"])
            CTX.store.notify("Веб-почта установлена: %s" % info["url"], "ok")
        except Exception:
            shutil.rmtree(target, ignore_errors=True)
            if db_info.get("db_name"):
                db_mod.delete(db_info["db_name"], "mysql")
            if db_info.get("db_user"):
                run(["mysql", "-e", "DROP USER IF EXISTS '%s'@'localhost';"
                     % db_info["db_user"]], as_root=True, timeout=30)
            _set_state(site["domain"], remove=True)
            raise
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    return _run_bg("webmail-install", job)


def cleanup_site(site, remove_data=True):
    """Синхронная уборка при удалении сайта: папка клиента и его БД."""
    errors = []
    if not remove_data:
        return errors
    info = (site.get("apps") or {}).get("webmail") or {}
    target = _target(site)
    if target is not None:
        try:
            shutil.rmtree(target, ignore_errors=True)
        except OSError as e:
            errors.append("webmail: %s" % e)
    if info.get("db_name"):
        okc, err = db_mod.delete(info["db_name"], "mysql")
        if not okc:
            errors.append("webmail DB: %s" % err)
    if info.get("db_user"):
        code, _out, err = run(
            ["mysql", "-e", "DROP USER IF EXISTS '%s'@'localhost';"
             % info["db_user"]], as_root=True, timeout=30)
        if code != 0:
            errors.append("webmail DB user: %s" % (err or "ошибка")[:120])
    return errors


def remove(site_domain):
    site = _site(site_domain)
    if not site:
        return False, "сайт не найден"
    from .packages import _run_bg

    if CTX.demo:
        return _run_bg("webmail-remove", lambda: _task_log("демо: удаление"))

    target = _target(site)
    if target is None or not target.exists():
        return False, "веб-почта не установлена"

    def job():
        fresh = _site(site_domain) or site
        info = (fresh.get("apps") or {}).get("webmail") or {}
        shutil.rmtree(target, ignore_errors=True)
        if info.get("db_name"):
            db_mod.delete(info["db_name"], "mysql")
        if info.get("db_user"):
            run(["mysql", "-e", "DROP USER IF EXISTS '%s'@'localhost';"
                 % info["db_user"]], as_root=True, timeout=30)
        live = _set_state(site["domain"], remove=True)
        if live:
            from . import templates
            templates.write_site_configs(live)
            run(["systemctl", "reload", "nginx"], as_root=True, timeout=30)
        _task_log("веб-почта удалена")
        CTX.store.notify("Веб-почта удалена из %s" % site_domain, "info")

    return _run_bg("webmail-remove", job)


def status():
    sites = []
    apps = []
    for site in CTX.store.data.get("sites", []):
        if not site.get("php"):
            continue
        target = _target(site)
        installed = bool(target and (target / "index.php").is_file())
        info = (site.get("apps") or {}).get("webmail") or {}
        row = {"domain": site["domain"], "id": site["id"],
               "php": site.get("php"), "installed": installed}
        if installed and info:
            row.update({
                "client": info.get("client", ""),
                "client_name": CLIENTS.get(info.get("client"), {}).get(
                    "name", info.get("client", "")),
                "version": info.get("version", ""),
                "url": info.get("url", ""),
                "password_set": bool(info.get("password")),
                "user": info.get("user", "admin"),
            })
            apps.append(row)
        sites.append(row)
    return {
        "clients": [{"id": k, "name": v["name"], "version": v["version"],
                     "description": v["description"]}
                    for k, v in CLIENTS.items()],
        "sites": sites,
        "apps": apps,
    }


def access(site_domain):
    site = _site(site_domain)
    if not site:
        return False, "сайт не найден"
    target = _target(site)
    info = (site.get("apps") or {}).get("webmail") or {}
    if not target or not (target / "index.php").is_file() or not info:
        return False, "веб-почта не установлена"
    return True, {
        "url": info.get("url", ""),
        "client": info.get("client", ""),
        "user": info.get("user", "admin"),
        "password": info.get("password", ""),
        "admin_url": (info.get("url", "") + "?admin")
        if info.get("client") == "snappymail" else "",
    }
