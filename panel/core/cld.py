# -*- coding: utf-8 -*-
"""Установка движка Omro (репозиторий enikov1/cld) на сайт панели.

Панель скачивает install.sh из репозитория движка и запускает его в режиме
PANEL_MODE=1: скрипт получает APP_DIR/DOMAIN/DB_*/ADMIN_TOKEN через
переменные окружения и сам ставит зависимости, миграции и собирает
интерфейсы. Пул PHP-FPM и веб-сервер остаётся на стороне панели; после
успешной установки docroot сайта переключается на public/ (см.
templates.write_site_configs — флаг site["engine_cld"]).

Установка идёт в фоновой задаче с живым журналом (TASK), как apt-задачи
в core/packages.py.
"""
import ipaddress
import os
import platform
import re
import secrets
import shutil
import socket
import subprocess
import tarfile
import tempfile
import threading
import urllib.request

from .. import config, utils
from ..context import CTX, STATE_LOCK, run
from . import db as db_mod

CLD_INSTALL_URL = "https://raw.githubusercontent.com/enikov1/cld/main/install.sh"
CLD_INSTALL_HOST = "raw.githubusercontent.com"
CLD_TIMEOUT = 1800  # 30 минут на composer/npm/миграции
INSTALL_MAX_BYTES = 1024 * 1024

TASK = {"running": False, "site_id": 0, "log": [], "error": "", "done": False}
LOCK = threading.Lock()


def _log(msg):
    with LOCK:
        TASK["log"].append("[%s] %s" % (utils.now_str()[11:], msg))
        TASK["log"] = TASK["log"][-500:]


def task_for_site(site_id):
    with LOCK:
        return (TASK["running"] and TASK["site_id"] == site_id,
                TASK["log"][-120:], TASK["error"], TASK["done"])


def _safe_url_open(url, host=CLD_INSTALL_HOST):
    """Открывает только https и только проверенный хост; IP-адрес хоста
    резолвится и проверяется (никаких private/loopback — защита от
    SSRF и DNS rebinding); редиректы запрещены."""
    from urllib.parse import urlsplit
    parts = urlsplit(url)
    if parts.scheme != "https" or parts.hostname != host:
        raise RuntimeError("недопустимый источник установщика")
    infos = socket.getaddrinfo(parts.hostname, 443, proto=socket.IPPROTO_TCP)
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if (ip.is_private or ip.is_loopback or ip.is_link_local or
                ip.is_reserved or ip.is_multicast):
            raise RuntimeError("хост установщика резолвится в "
                               "недопустимый адрес")
    opener = urllib.request.OpenerDirector()
    opener.add_handler(urllib.request.HTTPSHandler())
    # без HTTPRedirectHandler: редирект = ошибка (хост и схема фиксируются)
    req = urllib.request.Request(
        url, headers={"User-Agent": "HostPanel/" + config.VERSION})
    return opener.open(req, timeout=60)


def _download_installer(tmp):
    """Скачивает install.sh движка (https, проверенный хост, лимит размера)."""
    with _safe_url_open(CLD_INSTALL_URL) as r:
        if r.status != 200:
            raise RuntimeError("install.sh не скачался (код %d)" % r.status)
        data = r.read(INSTALL_MAX_BYTES + 1)
    if len(data) > INSTALL_MAX_BYTES:
        raise RuntimeError("install.sh слишком большой")
    if len(data) < 50 or not data.lstrip().startswith(b"#!"):
        raise RuntimeError("install.sh не похож на скрипт")
    # Панель работает с ProtectHome=yes: /root только для чтения.
    # Установщик пишет туда credentials и падает на шаге 8. Кладём файл
    # в $HOME установщика (временная папка); сами доступы панель хранит
    # в state и показывает в карточке движка.
    patched = data.replace(
        b'CREDENTIALS_FILE="/root/omro-${SITE_ID}-credentials.txt"',
        b'CREDENTIALS_FILE="${HOME}/omro-${SITE_ID}-credentials.txt"')
    patched = patched.replace(
        b'CREDENTIALS_FILE="/root/lordserialov-credentials.txt"',
        b'CREDENTIALS_FILE="${HOME}/lordserialov-credentials.txt"')
    if patched == data:
        _log("ВНИМАНИЕ: не найден путь credentials в install.sh — "
             "возможен сбой на ProtectHome")
    data = patched
    path = os.path.realpath(os.path.join(tmp, "install.sh"))
    if not path.startswith(os.path.realpath(tmp) + os.sep):
        raise RuntimeError("некорректный путь установщика")
    with open(path, "wb") as f:
        f.write(data)
    os.chmod(path, 0o700)
    import hashlib
    sha = hashlib.sha256(data).hexdigest()[:32]
    _log("install.sh скачан (%d КБ, sha256 %s…)" % (len(data) // 1024, sha))
    utils.log("cld: install.sh SHA256 %s" % sha)
    return path


NODE_VERSION = "22.12.0"
NODE_HOST = "nodejs.org"
NODE_MAX_BYTES = 80 * 1024 * 1024


def _node_ok(path):
    """Node.js >= 22.12 (Vite 8 в админке Omro требует новый Node)."""
    if not path:
        return False
    try:
        code, out, _ = run([path, "-v"], timeout=5)
    except Exception:  # noqa: BLE001
        return False
    if code != 0:
        return False
    m = re.match(r"v(\d+)\.(\d+)", (out or "").strip())
    if not m:
        return False
    major, minor = int(m.group(1)), int(m.group(2))
    return major > 22 or (major == 22 and minor >= 12)


def _extract_node(archive, dest):
    """Распаковка Node.js без выхода за временную папку."""
    with tarfile.open(archive, "r:xz") as tf:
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


def _ensure_node():
    """Возвращает каталог bin с Node.js 22.12+ (скачивает при необходимости).

    Ubuntu 24.04 приносит Node 18, а install.sh Omro собирает admin-ui
    через Vite 8: на Node 18 сборка падает с CustomEvent is not defined.
    """
    node = shutil.which("node")
    if _node_ok(node):
        return os.path.dirname(node)
    if CTX.demo or not CTX.home:
        return ""
    tools = os.path.join(CTX.home, "tools")
    if not os.path.isabs(tools):
        return ""
    cache = os.path.join(tools, "node22")
    if _node_ok(os.path.join(cache, "bin", "node")):
        return os.path.join(cache, "bin")
    arch = platform.machine().lower()
    arch = {"x86_64": "x64", "amd64": "x64",
            "aarch64": "arm64", "arm64": "arm64"}.get(arch, "")
    if not arch:
        _log("ОШИБКА: неизвестная архитектура для Node.js: %s"
             % platform.machine())
        return ""
    _log("Готовлю Node.js %s для сборки админки (встроенный Node 18 "
         "не подходит)…" % NODE_VERSION)
    url = ("https://nodejs.org/dist/v%s/node-v%s-linux-%s.tar.xz"
           % (NODE_VERSION, NODE_VERSION, arch))
    tmp = tempfile.mkdtemp(prefix="node22-")
    try:
        archive = os.path.join(tmp, "node.tar.xz")
        with _safe_url_open(url, NODE_HOST) as r:
            if r.status != 200:
                _log("ОШИБКА: Node.js не скачался (код %s)" % r.status)
                return ""
            total = 0
            with open(archive, "wb") as f:
                while True:
                    chunk = r.read(1024 * 1024)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > NODE_MAX_BYTES:
                        _log("ОШИБКА: архив Node.js слишком большой")
                        return ""
                    f.write(chunk)
        extract = os.path.join(tmp, "unpack")
        os.makedirs(extract, exist_ok=True)
        _extract_node(archive, extract)
        tops = os.listdir(extract)
        if len(tops) != 1:
            _log("ОШИБКА: неожиданная структура архива Node.js")
            return ""
        top = os.path.realpath(os.path.join(extract, tops[0]))
        if not top.startswith(os.path.realpath(extract) + os.sep) or \
                not os.path.isdir(top):
            _log("ОШИБКА: некорректный путь в архиве Node.js")
            return ""
        os.makedirs(tools, exist_ok=True)
        if os.path.exists(cache):
            shutil.rmtree(cache, ignore_errors=True)
        shutil.move(top, cache)
        bin_dir = os.path.join(cache, "bin")
        if not _node_ok(os.path.join(bin_dir, "node")):
            _log("ОШИБКА: Node.js %s не запустился" % NODE_VERSION)
            return ""
        _log("Node.js %s готов" % NODE_VERSION)
        return bin_dir
    except Exception as e:  # noqa: BLE001
        _log("ОШИБКА подготовки Node.js: %s" % e)
        return ""
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _log_stream(proc):
    """Живой журнал: читает stdout процесса в TASK log."""
    for line in iter(proc.stdout.readline, ""):
        if not line:
            break
        _log(line.rstrip()[:300])


def install_task(site, db_name, db_user, db_password, admin_token):
    """Запускает установку в фоне. Все проверки — в вызывающем коде."""
    with LOCK:
        if TASK["running"]:
            return False, "установка уже выполняется"
        TASK.update({"running": True, "site_id": site["id"], "log": [],
                     "error": "", "done": False})
    # передаём ссылку на словарь из store (не копию): воркер обновляет
    # состояние сайта под STATE_LOCK
    t = threading.Thread(
        target=_worker,
        args=(site, db_name, db_user, db_password, admin_token),
        daemon=True)
    t.start()
    return True, "установка движка запущена — займёт несколько минут"


def _worker(site, db_name, db_user, db_password, admin_token):
    tmp = None
    try:
        tmp = tempfile.mkdtemp(prefix="cld-install-")
        tmp_real = os.path.realpath(tmp)
        docroot = site_docroot_abs(site)
        domain = site["domain"]

        # Проверяем Node ДО очистки docroot: иначе сайт останется пустым
        # после неудачной сборки админки.
        node_bin = _ensure_node()
        if not node_bin:
            raise RuntimeError("не удалось подготовить Node.js 22.12+ — "
                               "без него не собирается админка Omro")

        _log("Скачиваю установщик движка…")
        script = _download_installer(tmp)

        # чистим корневую папку: установщик клонирует движок git-ом в
        # docroot — непустая папка (заглушка index.html от панели) сломает
        # клонирование. confirm_overwrite уже проверен вызывающим кодом.
        if os.path.isdir(docroot):
            _log("Очищаю корневую папку сайта перед установкой…")
            for name in os.listdir(docroot):
                pth = os.path.join(docroot, name)
                try:
                    if os.path.isdir(pth) and not os.path.islink(pth):
                        shutil.rmtree(pth, ignore_errors=True)
                    else:
                        os.remove(pth)
                except OSError as e:
                    raise RuntimeError("не удалось очистить %s: %s"
                                       % (name, e))

        _log("Запускаю установку Omro (PANEL_MODE=1) — это займёт несколько минут…")
        env = dict(os.environ)
        # systemd-служба панели запускается с ProtectHome=yes: /root
        # недоступен, и composer падал на создании /root/.config/composer.
        # Даём установщику отдельный записываемый HOME внутри tmp.
        inst_home = os.path.join(tmp_real, "home")
        for sub in (".config", ".composer", ".npm", ".cache"):
            os.makedirs(os.path.join(inst_home, sub), exist_ok=True)
        env.update({
            "HOME": inst_home,
            "PATH": node_bin + os.pathsep + env.get("PATH", ""),
            "XDG_CONFIG_HOME": os.path.join(inst_home, ".config"),
            "XDG_CACHE_HOME": os.path.join(inst_home, ".cache"),
            "COMPOSER_HOME": os.path.join(inst_home, ".composer"),
            "npm_config_cache": os.path.join(inst_home, ".npm"),
            "PANEL_MODE": "1", "DEBIAN_FRONTEND": "noninteractive",
            "APP_DIR": docroot, "DOMAIN": domain,
            "DB_NAME": db_name, "DB_USER": db_user,
            "DB_PASSWORD": db_password, "ADMIN_TOKEN": admin_token,
        })
        proc = subprocess.Popen(
            ["bash", script], cwd=tmp_real, env=env,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, errors="replace")
        # читаем журнал в отдельном потоке: раньше _log_stream() блокировал
        # worker до конца процесса, и timeout на proc.wait() никогда не
        # срабатывал — зависший установщик держал задачу «running» вечно
        reader = threading.Thread(target=_log_stream, args=(proc,),
                                  daemon=True)
        reader.start()
        try:
            code = proc.wait(timeout=CLD_TIMEOUT)
        except subprocess.TimeoutExpired:
            proc.kill()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                pass
            raise RuntimeError("установка не уложилась в 30 минут — "
                               "процесс остановлен")
        reader.join(timeout=5)
        if code != 0:
            raise RuntimeError("install.sh завершился с кодом %d" % code)
        _log("Установщик завершился успешно")

        # состояние движка на сайте + права как после создания сайта
        with STATE_LOCK:
            # сайт могли удалить, пока шла установка — не воскрешаем vhost
            cur = CTX.store.find_site(site.get("id"))
            if not cur:
                raise RuntimeError("сайт удалён — установка отменена")
            site = cur
            site["engine_cld"] = True
            site["cld"] = {
                "engine": "omro", "version": "main",
                "installed_at": utils.now_str(),
                "db_name": db_name, "db_user": db_user,
                "db_password": db_password,
                "admin_token": admin_token,
            }
            CTX.store.save()

        _log("Переключаю docroot сайта на public/ и перечитываю nginx…")
        from . import templates
        okc, errc = templates.write_site_configs(site)
        if not okc:
            raise RuntimeError("переключение docroot: " + errc)
        if not CTX.demo:
            run(["systemctl", "reload", "nginx"], as_root=True, timeout=30)

        _log("Готово! Движок Omro установлен: https://%s (админка: /admin/)"
             % domain)
    except Exception as e:  # noqa: BLE001
        _log("ОШИБКА: %s" % e)
        with LOCK:
            TASK["error"] = str(e)[:300]
    finally:
        if tmp:
            shutil.rmtree(tmp, ignore_errors=True)
        with LOCK:
            TASK["running"] = False
            TASK["done"] = True


def remove(site_domain):
    """Удаляет Omro с сайта: службы, cron, БД и файлы движка."""
    site = next((s for s in CTX.store.data.get("sites", [])
                 if s.get("domain") == site_domain), None)
    if not site:
        return False, "сайт не найден"
    if not site.get("engine_cld"):
        return False, "Omro на этом сайте не установлен"
    from .packages import _run_bg, _task_log as plog

    if CTX.demo:
        def demo_job():
            plog("демо: Omro удалён")
        return _run_bg("engine-remove", demo_job)

    def job():
        cld = site.get("cld") or {}
        suffix = re.sub(r"[^a-z0-9]+", "_",
                        site["domain"].lower()).strip("_")
        unit = "omro-queue-" + suffix
        plog("останавливаю очередь %s…" % unit)
        run(["systemctl", "disable", "--now", unit],
            as_root=True, timeout=60)
        for path in ("/etc/systemd/system/%s.service" % unit,
                     "/etc/cron.d/omro-scheduler-%s" % suffix):
            try:
                os.remove(path)
            except OSError:
                pass
        run(["systemctl", "daemon-reload"], as_root=True, timeout=30)
        if cld.get("db_name"):
            plog("удаляю базу %s…" % cld["db_name"])
            db_mod.delete(cld["db_name"], "mysql")
        if cld.get("db_user"):
            run(["mysql", "-e", "DROP USER IF EXISTS '%s'@'localhost';"
                 % cld["db_user"]], as_root=True, timeout=30)
        docroot = os.path.realpath(site_docroot_abs(site))
        root = os.path.realpath(CTX.www_root)
        if docroot == root or not docroot.startswith(root + os.sep):
            raise RuntimeError("папка сайта вне /var/www")
        plog("очищаю файлы сайта…")
        shutil.rmtree(docroot, ignore_errors=True)
        os.makedirs(docroot, exist_ok=True)
        index = os.path.join(docroot, "index.html")
        with open(index, "w", encoding="utf-8") as f:
            f.write("<!doctype html><title>%s</title><h1>Сайт пуст</h1>"
                    % site["domain"])
        run(["chown", "-R", "www-data:www-data", docroot],
            as_root=True, timeout=120)
        with STATE_LOCK:
            fresh = CTX.store.find_site(site["id"])
            if fresh:
                fresh["engine_cld"] = False
                fresh.pop("cld", None)
                CTX.store.save()
        live = CTX.store.find_site(site["id"])
        if live:
            from . import templates
            templates.write_site_configs(live)
            run(["systemctl", "reload", "nginx"], as_root=True, timeout=30)
        _log("Omro удалён")
        CTX.store.notify("Omro удалён с %s" % site_domain, "info")

    return _run_bg("engine-remove", job)


def site_docroot_abs(site):
    """Абсолютный docroot сайта (как его видит сервер)."""
    if CTX.demo:
        return os.path.join(CTX.home, "demo_www", site["domain"])
    docroot = site["docroot"]
    if not os.path.isabs(docroot):
        docroot = os.path.join("/var/www", docroot)
    return docroot
