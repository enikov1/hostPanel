# -*- coding: utf-8 -*-
"""phpMyAdmin: установка в 1 клик в папку выбранного сайта (/pma).

Скачивает официальный архив с files.phpmyadmin.net, распаковывает
в docroot/pma, создаёт config.inc.php со случайным blowfish-ключом,
по желанию закрывает папку basic-auth в nginx (пароль хранится
в состоянии панели, доступы видны администратору).
"""
import hashlib
import os
import secrets
import shutil
import string
import tarfile
import tempfile

from ..context import CTX, STATE_LOCK, run
from .. import config, utils

PMA_VERSION = "5.2.2"
PMA_URL = ("https://files.phpmyadmin.net/phpMyAdmin/%s/"
           "phpMyAdmin-%s-all-languages.tar.gz"
           % (PMA_VERSION, PMA_VERSION))
# минимальный размер архива, МБ — защита от битой загрузки
PMA_MIN_SIZE = 5 * 1024 * 1024
# SHA256 официального phpMyAdmin-5.2.2-all-languages.tar.gz
PMA_SHA256 = "8551c8bf3b166f232d5cf64bac877472e9d0cb8f2fe1858fab24f975e7d765b6"

BLOWFISH_CHARS = string.ascii_letters + string.digits


def _task_log(line):
    from .packages import _task_log as log_line
    log_line(line)


def _base_docroot(site):
    """docroot сайта как он записан в state (без поправки на движок)."""
    p = site["docroot"]
    return p if os.path.isabs(p) else os.path.join(CTX.home, p)


def _docroot(site):
    """ФАКТИЧЕСКИЙ корень веб-сайта.

    У движка Omro (cld) nginx смотрит в <docroot>/public, поэтому phpMyAdmin
    нужно ставить именно туда. Раньше pma ставилась в <docroot>/pma — вне
    document root: /pma/ не находился и запрос уходил во фронт-контроллер
    сайта (открывался сам сайт).
    """
    p = _base_docroot(site)
    if site.get("engine_cld"):
        return os.path.join(p, "public")
    # страховка: движок мог не отметить engine_cld, но фронт-контроллер
    # лежит в public/ — тогда реальный корень всё равно public
    if os.path.isfile(os.path.join(p, "public", "index.php")):
        return os.path.join(p, "public")
    return p


def _ensure_pma_config(site):
    """Перегенерирует конфиг сайта, чтобы появился location /pma/.

    Нужно для установок до 2.24.6: у Omro/WordPress фронт-контроллер мог
    перехватывать /pma/, а у unprotected-pma location вообще не создавался.
    """
    info = (site.get("apps") or {}).get("pma")
    if not info or info.get("config_v", 0) >= 4:
        return
    from . import templates
    okc, err = templates.write_site_configs(site)
    if okc:
        info["config_v"] = 4
        CTX.store.save()
    else:
        _task_log("phpMyAdmin: конфиг сайта не обновлён: %s" % err)


def _migrate_legacy_pma(site):
    """Переносит phpMyAdmin из старого <docroot>/pma в <docroot>/public/pma.

    Нужен для установок до 2.24.3, иначе уже установленный pma остаётся
    недоступным по /pma/.
    """
    if _docroot(site) == _base_docroot(site):
        return
    old = os.path.join(_base_docroot(site), "pma")
    new = os.path.join(_docroot(site), "pma")
    if os.path.isdir(old) and not os.path.isdir(new):
        try:
            os.makedirs(os.path.dirname(new), exist_ok=True)
            shutil.move(old, new)
            _task_log("phpMyAdmin: перенесён в public/pma (корень Omro)")
        except OSError as e:
            _task_log("phpMyAdmin: не удалось перенести в public/pma: %s" % e)


def _gen_password(n=14):
    alphabet = string.ascii_letters + string.digits
    return "".join(secrets.choice(alphabet) for _ in range(n))


def status():
    """Где phpMyAdmin установлен и как защищён."""
    out = []
    for site in CTX.store.data.get("sites", []):
        if not site.get("php"):
            continue
        _migrate_legacy_pma(site)
        _ensure_pma_config(site)
        info = (site.get("apps") or {}).get("pma") or {}
        installed = os.path.exists(os.path.join(_docroot(site),
                                                "pma", "index.php"))
        row = {"domain": site["domain"], "installed": installed}
        if installed:
            ssl = (site.get("ssl") or {}).get("kind", "none")
            scheme = "https" if ssl != "none" else "http"
            # публичный 80/443 обслуживает nginx для всех типов сайтов
            # (apache-режимы — через proxy_pass), отдельный порт не нужен
            row["url"] = "%s://%s/pma/" % (scheme, site["domain"])
            row["protected"] = bool(info.get("protected"))
            row["user"] = info.get("user", "pma")
            # пароль не отдаём в списке: для него есть отдельный
            # POST /api/apps/access (кнопка «доступы»)
            row["password_set"] = bool(info.get("password"))
            row["version"] = info.get("version", PMA_VERSION)
            # для диагностики: где именно лежат файлы pma
            row["path"] = os.path.join(_docroot(site), "pma")
        out.append(row)
    return out


def access(domain):
    """Доступы phpMyAdmin по явному запросу (не в общем списке)."""
    domain = str(domain or "").strip().lower()
    site = next((s for s in CTX.store.data.get("sites", [])
                 if s.get("domain") == domain), None)
    if not site:
        return False, "сайт не найден"
    if not site.get("php"):
        return False, "у сайта нет PHP — phpMyAdmin не установлен"
    _migrate_legacy_pma(site)
    _ensure_pma_config(site)
    info = (site.get("apps") or {}).get("pma") or {}
    if not os.path.exists(os.path.join(_docroot(site), "pma",
                                       "index.php")):
        return False, "phpMyAdmin не установлен"
    ssl = (site.get("ssl") or {}).get("kind", "none")
    return True, {
        "domain": domain,
        "url": "%s://%s/pma/" % ("https" if ssl != "none" else "http",
                                 domain),
        "protected": bool(info.get("protected")),
        "user": info.get("user", "pma"),
        "password": info.get("password", ""),
        "version": info.get("version", PMA_VERSION),
    }


def _download(dest):
    _task_log("загрузка phpMyAdmin %s…" % PMA_VERSION)
    import urllib.request
    digest = hashlib.sha256()
    try:
        with urllib.request.urlopen(PMA_URL, timeout=120) as r, \
                open(dest, "wb") as f:
            while True:
                chunk = r.read(1024 * 1024)
                if not chunk:
                    break
                digest.update(chunk)
                f.write(chunk)
    except Exception as e:  # noqa: BLE001
        return "не удалось скачать архив: %s" % e
    if os.path.getsize(dest) < PMA_MIN_SIZE:
        os.remove(dest)
        return "архив загрузился не полностью — попробуйте ещё раз"
    if digest.hexdigest().lower() != PMA_SHA256:
        os.remove(dest)
        return "контрольная сумма phpMyAdmin не совпала — архив отклонён"
    return ""


def _safe_members(tf):
    """Члены архива без выхода за целевую папку (анти path-traversal)."""
    for m in tf.getmembers():
        name = os.path.normpath(m.name)
        if name.startswith("..") or os.path.isabs(name) or m.name.startswith("/"):
            continue
        yield m


def _htpasswd_hash(password):
    """Хэш apr1 через openssl (или htpasswd из apache2-utils).
    Пароль через stdin — не в argv (виден в ps//proc)."""
    code, out, _ = run(["openssl", "passwd", "-apr1", "-stdin"],
                       input_text=password, timeout=15)
    if code == 0 and out.strip():
        return out.strip()
    code, out, _ = run(["htpasswd", "-ni", "pma"], input_text=password,
                       timeout=15)
    if code == 0 and ":" in out:
        return out.strip().split(":", 1)[1]
    return ""


def _htpasswd_path(site):
    from .templates import pool_name
    return os.path.join(config.PMA_HTPASSWD_DIR,
                        "%s.htpasswd" % pool_name(site["domain"]))


def _write_protection(site, password):
    """Создаёт htpasswd и включает basic auth.

    Nginx обслуживает /pma/ напрямую для всех режимов сайта (и apache-
    режимы тоже), поэтому htpasswd нужен всегда. Для apache дополнительно
    пишем .htaccess — на случай прямого обращения к Apache.
    """
    # фоновая задача могла держать устаревшую ссылку на site: для
    # генерации конфига берём актуальный объект из хранилища
    fresh = site
    for s in CTX.store.data.get("sites", []):
        if s.get("id") == site.get("id"):
            fresh = s
            break
    site = fresh
    h = _htpasswd_hash(password)
    if not h:
        return "openssl и htpasswd недоступны — не удалось создать пароль"
    os.makedirs(config.PMA_HTPASSWD_DIR, exist_ok=True)
    path = _htpasswd_path(site)
    with open(path, "w", encoding="utf-8") as f:
        f.write("pma:%s\n" % h)
    os.chmod(path, 0o640)
    run(["chown", "root:www-data", path], as_root=True)
    if "apache" in site["webserver"]:
        ht = os.path.join(_docroot(site), "pma", ".htaccess")
        try:
            with open(ht, "w", encoding="utf-8") as f:
                f.write("AuthType Basic\nAuthName \"phpMyAdmin\"\n"
                        "AuthUserFile %s\nRequire valid-user\n" % path)
            run(["chown", "www-data:www-data", ht], as_root=True)
        except OSError as e:
            return "не удалось записать .htaccess: %s" % e
    from . import templates
    okc, errs = templates.write_site_configs(site)
    if not okc:
        return "конфиг веб-сервера не применён: %s" % errs
    return ""


def install(site_domain, protect=True, password=""):
    """Установка phpMyAdmin в сайт (запускается в фоне). Пароль папки
    можно передать из формы — иначе генерируется на сервере."""
    site = next((s for s in CTX.store.data.get("sites", [])
                 if s["domain"] == site_domain), None)
    if not site:
        return False, "сайт не найден"
    if not site.get("php"):
        return False, "phpMyAdmin требует PHP-сайт"
    password = (password or "").strip()
    if protect and password and len(password) < 6:
        return False, "пароль папки короче 6 символов"
    _migrate_legacy_pma(site)
    docroot = _docroot(site)
    pma_dir = os.path.join(docroot, "pma")
    if os.path.exists(pma_dir):
        if os.path.isfile(os.path.join(pma_dir, "index.php")):
            return False, "phpMyAdmin уже установлен в этом сайте"
        # недоделанная папка от прошлой неудачной установки — убираем,
        # иначе повторная установка блокируется навсегда
        shutil.rmtree(pma_dir, ignore_errors=True)

    from .packages import _run_bg

    if CTX.demo:
        def demo_job():
            _task_log("демо: установка phpMyAdmin в %s" % site_domain)
            _task_log("готово: http://%s/pma/" % site_domain)
        return _run_bg("pma-install", demo_job)

    def job():
        pw = password or _gen_password()
        tmp = tempfile.mkdtemp(prefix="pma-")
        success = False
        try:
            e = _download(os.path.join(tmp, "pma.tar.gz"))
            if e:
                _task_log("ОШИБКА: %s" % e)
                CTX.store.notify("phpMyAdmin: %s" % e, "error")
                return
            os.makedirs(pma_dir)
            _task_log("распаковка…")
            with tarfile.open(os.path.join(tmp, "pma.tar.gz")) as tf:
                members = _safe_members(tf)
                try:
                    tf.extractall(pma_dir, members=members, filter="data")
                except TypeError:
                    # Python < 3.12 (Debian 12) без параметра filter
                    tf.extractall(pma_dir, members=members)
            # в архиве один корневой каталог phpMyAdmin-x.y.z/
            entries = os.listdir(pma_dir)
            if len(entries) == 1 and os.path.isdir(
                    os.path.join(pma_dir, entries[0])):
                inner = os.path.join(pma_dir, entries[0])
                for name in os.listdir(inner):
                    shutil.move(os.path.join(inner, name),
                                os.path.join(pma_dir, name))
                os.rmdir(inner)
            _task_log("конфигурация…")
            blowfish = "".join(secrets.choice(BLOWFISH_CHARS)
                               for _ in range(32))
            os.makedirs(os.path.join(pma_dir, "tmp"), exist_ok=True)
            with open(os.path.join(pma_dir, "config.inc.php"), "w",
                      encoding="utf-8") as f:
                f.write("<?php\n"
                        "// сгенерировано HostPanel\n"
                        "$cfg['blowfish_secret'] = '%s';\n"
                        "$cfg['TempDir'] = __DIR__ . '/tmp/';\n"
                        "$cfg['Servers'][1]['host'] = 'localhost';\n"
                        "$cfg['Servers'][1]['auth_type'] = 'cookie';\n"
                        % blowfish)
            run(["chown", "-R", "www-data:www-data", pma_dir],
                as_root=True)
            run(["find", pma_dir, "-type", "d", "-exec", "chmod", "750",
                 "{}", "+"], as_root=True)
            _ensure_php_modules(site)
            # apps.pma должен существовать ДО генерации конфига nginx:
            # иначе location /pma/ (и basic-auth) не попадёт в vhost,
            # а phpMyAdmin останется открыт через общий PHP-локейшн.
            live = _pma_state(site["domain"], {
                "protected": bool(protect), "user": "pma",
                "password": pw, "version": PMA_VERSION,
                "config_v": 3, "ts": utils.now_str()})
            if live:
                site = live
            if protect:
                prot_err = _write_protection(site, pw)
                if prot_err:
                    _pma_state(site["domain"], remove=True)
                    CTX.store.notify(
                        "phpMyAdmin не установлен: %s" % prot_err, "error")
                    _task_log("ОШИБКА: %s" % prot_err)
                    return
            else:
                # без basic-auth конфиг всё равно нужно перегенерировать:
                # nginx должен получить location ^~ /pma/
                from . import templates
                cfg_ok, cerr = templates.write_site_configs(site)
                if not cfg_ok:
                    _pma_state(site["domain"], remove=True)
                    _task_log("ОШИБКА: конфиг не применён: %s" % cerr)
                    CTX.store.notify(
                        "phpMyAdmin не установлен: конфиг не применён: %s"
                        % cerr, "error")
                    return
            _pma_state(site["domain"], {
                "protected": bool(protect), "user": "pma",
                "password": pw, "version": PMA_VERSION,
                "config_v": 4, "ts": utils.now_str()})
            ssl = (site.get("ssl") or {}).get("kind", "none")
            url = "%s://%s/pma/" % ("https" if ssl != "none" else "http",
                                    site["domain"])
            _task_log("готово: %s" % url)
            msg = "phpMyAdmin установлен: %s" % url
            if protect:
                msg += " (закрыт паролем — доступы в разделе ПО)"
            CTX.store.notify(msg, "ok")
            success = True
        finally:
            if not success:
                # неудачная распаковка не должна блокировать повторную
                # установку навсегда: убираем недоделанную папку
                shutil.rmtree(pma_dir, ignore_errors=True)
            shutil.rmtree(tmp, ignore_errors=True)

    return _run_bg("pma-install", job)


def cleanup_site(site, remove_files=True):
    """Убирает следы phpMyAdmin при удалении сайта (без фоновой задачи)."""
    errors = []
    try:
        os.remove(_htpasswd_path(site))
    except OSError:
        pass
    if remove_files:
        try:
            shutil.rmtree(os.path.join(_docroot(site), "pma"),
                          ignore_errors=True)
        except OSError:
            pass
    return errors


def _apps(site):
    """apps всегда словарь: в старом state там могло быть None."""
    apps = site.get("apps")
    if not isinstance(apps, dict):
        apps = {}
        site["apps"] = apps
    return apps


def _pma_state(domain, info=None, remove=False):
    """Пишет apps.pma в актуальный объект сайта из хранилища.

    Фоновая задача держит ссылку на site, но за время установки
    хранилище могло пересобрать список сайтов (merge/health), и запись
    в старую ссылку терялась. Ищем сайт по домену заново под STATE_LOCK.
    """
    with STATE_LOCK:
        for site in CTX.store.data.get("sites", []):
            if site.get("domain") != domain:
                continue
            apps = _apps(site)
            if remove:
                apps.pop("pma", None)
                if not apps:
                    site.pop("apps", None)
            else:
                apps["pma"] = info
            CTX.store.save()
            return site
    return None


def _ensure_php_modules(site):
    """Лучше-усилие: ставит php-модули, нужные phpMyAdmin (zip, gd)."""
    php = site.get("php") or "8.2"
    code, out, _ = run(["php%s" % php, "-m"], timeout=20)
    have_mods = set((out or "").lower().split())
    missing = [m for m in ("zip", "gd", "mbstring") if m not in have_mods]
    if not missing:
        return
    _task_log("установка PHP-модулей: %s" % ", ".join(missing))
    pkgs = ["php%s-%s" % (php, m) for m in missing]
    run(["apt-get", "install", "-y"] + pkgs, timeout=600, as_root=True)


def remove(site_domain):
    """Удаление папки /pma и защиты из конфига сайта."""
    site = next((s for s in CTX.store.data.get("sites", [])
                 if s["domain"] == site_domain), None)
    if not site:
        return False, "сайт не найден"
    _migrate_legacy_pma(site)
    pma_dir = os.path.join(_docroot(site), "pma")
    if not os.path.exists(pma_dir):
        return False, "phpMyAdmin в этом сайте не найден"

    from .packages import _run_bg

    if CTX.demo:
        def demo_job():
            _task_log("демо: удаление phpMyAdmin из %s" % site_domain)
        return _run_bg("pma-remove", demo_job)

    def job():
        shutil.rmtree(pma_dir, ignore_errors=True)
        try:
            os.remove(_htpasswd_path(site))
        except OSError:
            pass
        _pma_state(site["domain"], remove=True)
        from . import templates
        templates.write_site_configs(site)
        _task_log("phpMyAdmin удалён из %s" % site_domain)
        CTX.store.notify("phpMyAdmin удалён из сайта %s" % site["domain"],
                         "info")

    return _run_bg("pma-remove", job)
