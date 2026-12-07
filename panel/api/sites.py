# -*- coding: utf-8 -*-
"""API: сайты — создание (включая поддомены), отключение, обслуживание,
фильтры безопасности, статистика, логи, нагрузка, конфиги."""
import copy
import datetime as dt
import io
import os
import re
import secrets
import shutil

from .. import config, utils
from ..context import CTX, site_docroot_abs, run
from ..core import templates, ssl as ssl_mod, nodejs, stats, security, \
    health, confeditor, packages, jobs, files as files_mod, \
    ftp as ftp_mod, sftp as sftp_mod, dns as dns_mod
from ..core import backup as backup_mod
from ..core import f2b as f2b_mod
from ..core import geo as geo_mod
from ..core import ips as ips_mod
from ..core import cdn as cdn_mod
from .router import get, post, ok, err, done, site_or_404


# граница точной арифметики JavaScript: Number.MAX_SAFE_INTEGER = 2^53-1.
# id больше этого браузер округляет, и карточка сайта /sites/<id>
# перестаёт находиться (а действия уходят на несуществующий id).
MAX_SAFE_SITE_ID = (1 << 53) - 1


def _new_site_id():
    """Уникальный int-id сайта в пределах точности JavaScript.

    Раньше здесь был 62-битный токен: сервер его принимал, но браузер
    хранил уже округлённое число — созданный сайт нельзя было открыть
    и настроить. 52 бита дают ~4.5e15 вариантов и точны в JS.
    """
    used = set()
    if CTX.store is not None:
        used = {s.get("id") for s in CTX.store.data.get("sites", [])}
    while True:
        sid = secrets.randbits(52)
        if sid and sid not in used:
            return sid


def _safe_import_move(staging, docroot):
    """Перенос распакованных файлов в docroot без симлинк-выхода.

    shutil.move(src, docroot/name) следует симлинку docroot/name: если
    код сайта создал ссылку на /etc/cron.d, файл импорта записывался бы
    от root вне сайта. Сначала проверяем все цели, потом переносим.
    """
    if files_mod.is_link(docroot):
        raise RuntimeError("папка сайта — симлинк, импорт отменён")
    root_real = os.path.realpath(docroot)
    plans = []
    for name in os.listdir(staging):
        src = os.path.join(staging, name)
        dst = os.path.join(docroot, name)
        if files_mod.is_link(dst):
            raise RuntimeError("в папке сайта есть симлинк %s — "
                               "импорт отменён" % name)
        # прежнее поведение: существующая папка — кладём внутрь неё
        target = os.path.join(dst, name) \
            if os.path.isdir(dst) and not files_mod.is_link(dst) else dst
        real = os.path.realpath(target)
        if not (real == root_real or real.startswith(root_real + os.sep)):
            raise RuntimeError("путь импорта выходит за папку сайта: %s"
                               % name)
        plans.append((src, target, dst))
    for src, target, dst in plans:
        # повторная проверка прямо перед move: код сайта мог подменить
        # каталог ссылкой между проверкой и переносом (TOCTOU)
        if files_mod.is_link(docroot) or files_mod.is_link(dst):
            raise RuntimeError("в папке сайта появился симлинк — "
                               "импорт отменён")
        real = os.path.realpath(target)
        if not (real == root_real or real.startswith(root_real + os.sep)):
            raise RuntimeError("путь импорта выходит за папку сайта")
        shutil.move(src, target)


def _cdn_config_stale(site):
    """Конфиг сайта за Cloudflare должен доверять CF-Connecting-IP."""
    if site.get("cdn") != "cloudflare" or not site.get("enabled") \
            or site.get("maintenance"):
        return False
    path = templates.nginx_conf_path(site["domain"])
    try:
        text = utils.read_text_file(path) or ""
    except OSError:
        return True
    return "real_ip_header CF-Connecting-IP" not in text


@get("/api/sites")
def list_sites(handler, qs):
    st = CTX.store.data
    # Cloudflare-прокси определяем по DNS один раз на сайт (не в демо и
    # не на каждом запросе); сбой DNS не должен ломать список сайтов
    if not CTX.demo:
        try:
            if cdn_mod.detect_sites(st.get("sites", [])):
                CTX.store.save()
            # Для уже отмеченных CF-сайтов конфиг мог быть создан до
            # определения CDN: без real_ip в логах IP edge-серверов,
            # а fail2ban их игнорирует. Догоняем один раз.
            for s in st.get("sites", []):
                if _cdn_config_stale(s):
                    okc, err = templates.write_site_configs(s)
                    if not okc:
                        utils.log("CDN real_ip %s: %s"
                                  % (s.get("domain"), err))
        except Exception:  # noqa: BLE001
            pass
    out = []
    for s in st["sites"]:
        d = dict(s)
        # пароли движков не нужны в списке сайтов (он грузится на каждом
        # экране); сами секреты остаются в state и отдаются только
        # при установке/в карточке движка
        for key in ("cld",):
            val = d.get(key)
            if isinstance(val, dict):
                d[key] = {k: v for k, v in val.items() if k not in (
                    "db_password", "admin_token", "admin_password")}
        # пароль phpMyAdmin тоже не нужен в общем списке: доступы
        # выдаются по явному запросу /api/apps/access
        apps = d.get("apps")
        if isinstance(apps, dict):
            d["apps"] = copy.deepcopy(apps)
            for app in d["apps"].values():
                if isinstance(app, dict):
                    app.pop("password", None)
        eng = d.get("engines")
        if isinstance(eng, dict):
            d["engines"] = {
                name: ({k: v for k, v in stt.items() if k not in (
                    "db_password", "admin_password")}
                       if isinstance(stt, dict) else stt)
                for name, stt in eng.items()}
        # хэши htpasswd не отдаём в браузер
        d["auth_dirs"] = [
            {"id": a.get("id"), "path": a.get("path"),
             "users": [{"login": u.get("login")}
                       for u in (a.get("users") or [])]}
            for a in (s.get("auth_dirs") or [])]
        d["docroot"] = site_docroot_abs(s) if not CTX.demo \
            else os.path.join(CTX.home, s["docroot"])
        # фактический корень, который отдаёт nginx (у Omro — public/)
        web_root = d["docroot"]
        if s.get("engine_cld"):
            web_root = os.path.join(web_root, "public")
        d["web_root"] = web_root
        lp = templates.site_log_paths(s)
        d["log_size"] = 0
        for p in (lp["access"], lp["error"]):
            try:
                d["log_size"] += os.path.getsize(p)
            except OSError:
                pass
        d["disk"] = utils.dir_size(d["docroot"])
        h = (st.get("health", {}).get(s["domain"]) or {}).get("disk") or []
        d["disk_hist"] = h[-90:]
        d["security_status"] = security.security_status(
            s.get("security") or {})
        if s.get("ip"):
            d["ip_info"] = geo_mod.decorate(s["ip"])
        out.append(d)
    return ok(sites=out)


class _SiteCreateError(Exception):
    """Ошибка создания сайта с кодом HTTP для синхронного API."""

    def __init__(self, message, code=400):
        super().__init__(message)
        self.code = code


def _site_create_steps(body):
    """Шаги фоновой задачи — только те, что реально будут выполнены."""
    steps = [("check", "Проверяем домен и службы"),
             ("files", "Создаём папку сайта"),
             ("config", "Настраиваем веб-сервер")]
    if str(body.get("ssl_kind") or "none") != "none":
        steps.append(("ssl", "Выпускаем SSL-сертификат"))
    try:
        parent_id = int(body.get("parent") or 0)
    except (TypeError, ValueError):
        parent_id = 0
    if body.get("create_db") and not parent_id:
        steps.append(("db", "Создаём базу данных"))
    steps.append(("save", "Сохраняем настройки"))
    return steps


def _create_site_impl(body, report=None):
    """Создание сайта: общая часть для синхронного и фонового API.

    report(key, text) — необязательный прогресс для UI. Возвращает
    dict: site_id, domain, db, warnings. Ошибки — _SiteCreateError.
    """
    from ..core import db as db_mod
    from ..context import have, STATE_LOCK
    from ..state import default_security

    def step(key, message=""):
        if report:
            report(key, message)

    st = CTX.store.data
    domain = (body.get("domain") or "").strip().lower()
    try:
        parent_id = int(body.get("parent") or 0)
    except (TypeError, ValueError):
        raise _SiteCreateError("некорректный родительский сайт")
    try:
        node_port = int(body.get("node_port") or 3000)
    except (TypeError, ValueError):
        raise _SiteCreateError("некорректный порт Node.js")
    if not (1 <= node_port <= 65535):
        raise _SiteCreateError("некорректный порт Node.js")
    parent = None
    step("check")
    if parent_id:
        parent = CTX.store.find_site(parent_id)
        if not parent:
            raise _SiteCreateError("родительский сайт не найден", 404)
        # поддомен: проверяем, что domain = label.parent
        if not domain.endswith("." + parent["domain"]):
            raise _SiteCreateError("поддомен должен заканчиваться на .%s"
                                   % parent["domain"])
        label = domain[: -(len(parent["domain"]) + 1)]
        if not utils.valid_subdomain(label):
            raise _SiteCreateError("некорректное имя поддомена")
    elif not utils.valid_domain(domain):
        raise _SiteCreateError("некорректное имя домена")
    if any(s["domain"] == domain for s in st["sites"]):
        raise _SiteCreateError("такой сайт уже есть")
    # -- предпроверки: не установленные службы сообщаем сразу и понятно ----
    if not CTX.demo:
        ws = body.get("webserver", "nginx")
        missing = []
        if ws != "apache" and not have("nginx"):
            missing.append(("nginx", "nginx"))
        if "apache" in ws and not have("apache2ctl"):
            missing.append(("apache", "Apache"))
        php_sel = body.get("php", "") if ws in ("nginx", "nginx+apache",
                                                "apache") else ""
        if php_sel and not have("php" + php_sel):
            missing.append(("php" + php_sel, "PHP " + php_sel))
        if ws == "nginx+node" and not have("node"):
            missing.append(("nodejs", "Node.js"))
        if missing:
            names = ", ".join(h[1] for h in missing)
            ids = " ".join('{"name":"%s"}' % h[0] for h in missing)
            raise _SiteCreateError(
                "на сервере не установлено: %s. Откройте раздел «Установка "
                "ПО» и установите там (запрос API: /api/software/install %s)"
                % (names, ids), 400)
        db_engine = body.get("db_engine") if \
            body.get("db_engine") in ("mysql", "pg") else "mysql"
        if body.get("create_db") and not parent_id:
            if db_engine == "mysql" and not have("mysql"):
                raise _SiteCreateError(
                    "MariaDB не установлена — установите её в разделе "
                    "«Установка ПО» (элемент «MariaDB»), выберите "
                    "PostgreSQL или снимите галочку «Создать базу данных»")
            if db_engine == "pg" and not have("psql"):
                raise _SiteCreateError(
                    "PostgreSQL не установлен — установите его в разделе "
                    "«Установка ПО» (элемент «PostgreSQL») или выберите "
                    "MariaDB")
    if parent:
        docroot = os.path.join(os.path.dirname(parent["docroot"]),
                               "subdomains", domain.split(".")[0],
                               "public_html")
    elif CTX.demo:
        docroot = "demo_www/%s/public_html" % domain
    else:
        docroot = body.get("docroot") or os.path.join(
            CTX.www_root, domain, "public_html")
        # произвольный docroot — только внутри корня сайтов: иначе один
        # запрос может указать /var или /opt/hostpanel (удаление сайта
        # с delete_files потом снесёт лишнее)
        if body.get("docroot"):
            base = os.path.realpath(CTX.www_root)
            real = os.path.realpath(str(docroot))
            if real == base or not real.startswith(base + os.sep):
                raise _SiteCreateError(
                    "папка сайта должна находиться внутри %s" % CTX.www_root)
    site_ip, ip_err = ips_mod.validate_site_ip(body.get("ip"))
    if ip_err:
        raise _SiteCreateError(ip_err)
    site = {
        "id": _new_site_id(),
        "domain": domain, "enabled": True, "parent": parent_id,
        "maintenance": False,
        "webserver": body.get("webserver", "nginx"),
        "www": bool(body.get("www")),
        "ip": site_ip,
        "php": (body.get("php", "") if body.get("webserver") in
                ("nginx", "nginx+apache", "apache") else ""),
        "php_modules": [], "docroot": docroot,
        "ssl": {"kind": "none", "domains": [], "expires": ""},
        "fpm": {"pm": "dynamic", "max_children": 10, "start_servers": 3,
                "min_spare": 2, "max_spare": 5},
        "node": {"enabled": body.get("webserver") == "nginx+node",
                 "version": str(body.get("node_version") or "20")[:10],
                 "port": node_port,
                 "script": str(body.get("node_script") or "app.js")[:200]},
        "security": {}, "created": utils.now_str(), "db_id": 0,
        "aliases": [], "redirects": [], "error_pages": {}, "hotlink": False,
        "auth_dirs": [], "cdn": "", "cdn_checked": False}
    site["security"] = default_security()
    from ..state import default_site_backup
    site["backup"] = default_site_backup()
    if site["webserver"] == "static":
        site["php"] = ""
    warnings = []
    step("files")
    e = templates.provision_site_files(site)
    if e:
        raise _SiteCreateError(e, 500)
    step("config")
    okc, errc = templates.write_site_configs(site)
    if not okc:
        raise _SiteCreateError("конфиги не применены: %s" % errc, 500)
    # fail2ban читает glob логов: новый файл подхватывается после reload
    f2b_mod.reload_if_enabled()
    if body.get("ssl_kind") and body["ssl_kind"] != "none":
        step("ssl")
        okc, errc = ssl_mod.issue(site, body["ssl_kind"],
                                  body.get("email", ""))
        if not okc:
            warnings.append("SSL-сертификат не выпущен: %s" % errc)
            CTX.store.notify("SSL для %s: %s" % (domain, errc), "warn")
        else:
            # в конфиге сайта появился listen 443 ssl — перегенерируем
            okc2, errc2 = templates.write_site_configs(site)
            if not okc2:
                warnings.append("SSL выпущен, но конфиг не применился: %s"
                                % errc2)
    db_info = None
    if body.get("create_db") and not parent_id:
        step("db")
        import re as _re
        db_engine = body.get("db_engine") if \
            body.get("db_engine") in ("mysql", "pg") else "mysql"
        dbname = _re.sub(r"[^a-z0-9]", "_", domain.split(".")[0])[:20] + "_db"
        user = dbname[:16]
        password = utils.gen_password()
        okc, errc = db_mod.create(dbname, user, password, db_engine)
        if okc:
            db_info = {"name": dbname, "user": user, "password": password,
                       "engine": db_engine}
            with STATE_LOCK:
                if CTX.demo:
                    # db.create в демо уже добавил запись в state
                    rec = next((d for d in st.get("dbs", [])
                                if d.get("name") == dbname and
                                d.get("engine", "mysql") == db_engine), None)
                    if rec is not None:
                        site["db_id"] = rec.get("id") or 0
                else:
                    st.setdefault("dbs", []).append(
                        {"id": len(st["dbs"]) + 1, "name": dbname,
                         "user": user, "size_bytes": 0, "tables": 0,
                         "engine": db_engine})
                    site["db_id"] = len(st["dbs"])
        else:
            warnings.append("База данных не создана: %s" % errc)
            CTX.store.notify("БД не создана: %s" % errc, "warn")
    step("save")
    with STATE_LOCK:
        # пока шла работа, такой сайт мог создать параллельный запрос
        if any(s["domain"] == domain for s in st["sites"]):
            raise _SiteCreateError("такой сайт уже есть")
        st["sites"].append(site)
        CTX.store.notify("Создан сайт %s (%s)%s"
                         % (domain, site["webserver"],
                            " · поддомен" if parent_id else ""))
        CTX.store.log_action("создан сайт %s" % domain)
        CTX.store.save()
    return {"site_id": site["id"], "domain": domain, "db": db_info,
            "warnings": warnings}


@post("/api/sites/create")
def create_site(handler, body):
    """Создание сайта (синхронно) — CLI и внешние интеграции."""
    try:
        res = _create_site_impl(body)
    except _SiteCreateError as e:
        return err(str(e), e.code)
    except Exception as e:  # noqa: BLE001
        return err("не удалось создать сайт: %s" % e, 500)
    extra = {"site_id": res["site_id"], "db": res["db"]}
    if res["warnings"]:
        extra["warnings"] = res["warnings"]
    r, code = ok(message="сайт %s создан" % res["domain"], **extra)
    return r, code


@post("/api/sites/create-bg")
def create_site_bg(handler, body):
    """Создание сайта в фоне: UI сразу получает id задачи и опрашивает
    /api/jobs/<id>. Панель при этом остаётся отзывчивой."""
    domain = (body.get("domain") or "").strip()
    if not domain:
        return err("укажите домен")
    if jobs.has_running("site-create"):
        return err("другое создание сайта уже выполняется — дождитесь "
                   "завершения", 409)
    jid = jobs.start("site-create", _site_create_steps(body),
                     lambda report: _create_site_impl(body, report))
    return ok(job_id=jid,
              message="создание сайта %s запущено" % domain)


@get("/api/jobs/:id")
def job_status(handler, qs, jid):
    j = jobs.get(jid)
    if not j:
        return err("задача не найдена или уже завершена", 404)
    return ok(job=j)


@post("/api/sites/copy")
def copy_site(handler, body):
    """Клонирует сайт: настройки, файлы и (по желанию) базу.

    SSL/алиасы/Node-привязка не копируются: новый домен получает чистый
    сертификат, свои server_name и свой порт Node.js. Исходный сайт не
    изменяется.
    """
    import re as _re
    from ..context import STATE_LOCK
    from ..core import db as db_mod

    src, e = site_or_404(body)
    if e:
        return e
    domain = str(body.get("domain") or "").strip().lower()
    if not utils.valid_domain(domain):
        return err("некорректное имя нового домена")
    if domain == src["domain"] or any(
            s["domain"] == domain for s in CTX.store.data["sites"]):
        return err("такой сайт уже есть")
    copy_files = bool(body.get("copy_files", True))
    copy_db = bool(body.get("copy_db", True))
    new = copy.deepcopy(src)
    new.update({
        "id": _new_site_id(), "domain": domain, "parent": 0,
        "enabled": True, "maintenance": False,
        "created": utils.now_str(), "db_id": 0,
        "ssl": {"kind": "none", "domains": [], "expires": ""},
        "aliases": [], "cdn": "", "cdn_checked": False,
    })
    if new.get("node"):
        new["node"]["enabled"] = False
    if CTX.demo:
        new["docroot"] = "demo_www/%s/public_html" % domain
    else:
        new["docroot"] = os.path.join(CTX.www_root, domain, "public_html")
    warnings = []
    created_files = False
    try:
        templates.provision_site_files(new)
        created_files = True
        if copy_files:
            src_root = site_docroot_abs(src)
            dst_root = site_docroot_abs(new)
            if files_mod.is_link(src_root) or files_mod.is_link(dst_root):
                raise RuntimeError("папка сайта — симлинк, копирование "
                                   "файлов отменено")
            if os.path.isdir(src_root):
                skipped = files_mod.copy_tree_safe(src_root, dst_root)
                if skipped:
                    warnings.append(
                        "файлы-симлинки не скопированы: %d (например, %s)"
                        % (len(skipped), skipped[0]))
                if not CTX.demo:
                    from ..context import run as _run
                    _run(["chown", "-R", "www-data:www-data", dst_root],
                         as_root=True, timeout=300)
        okc, errc = templates.write_site_configs(new)
        if not okc:
            raise RuntimeError("конфиги не применены: %s" % errc)
        db_info = None
        if copy_db and src.get("db_id"):
            src_db = next((d for d in CTX.store.data.get("dbs", [])
                           if d["id"] == src["db_id"]), None)
            if src_db:
                engine = src_db.get("engine", "mysql")
                base = _re.sub(r"[^a-z0-9]", "_",
                               domain.split(".")[0])[:20] + "_db"
                name, user = base, base[:16]
                n = 1
                used = {d.get("name") for d in CTX.store.data.get("dbs", [])}
                while name in used:
                    n += 1
                    name = base[:18] + str(n)
                    user = name[:16]
                dok, sql = db_mod.dump(src_db["name"], engine)
                if not dok or not sql:
                    warnings.append("База не скопирована: %s"
                                    % (sql or "пустой дамп")[:200])
                else:
                    password = utils.gen_password()
                    okc, errc = db_mod.create(name, user, password, engine)
                    if not okc:
                        warnings.append("База не создана: %s" % errc[:200])
                    else:
                        if not CTX.demo:
                            from ..context import run as _run
                            if engine == "mysql":
                                code, _o, errs = _run(
                                    ["mysql", "-D", name],
                                    input_text=sql, as_root=True,
                                    timeout=1800)
                            else:
                                code, _o, errs = _run(
                                    ["su", "-", "postgres", "-c",
                                     "psql -d %s" % name],
                                    input_text=sql, timeout=1800)
                            if code != 0:
                                warnings.append("Данные базы не импортированы:"
                                                " %s" % (errs or "")[:150])
                        with STATE_LOCK:
                            if CTX.demo:
                                rec = next(
                                    (d for d in CTX.store.data["dbs"]
                                     if d.get("name") == name), None)
                                if rec is not None:
                                    new["db_id"] = rec.get("id") or 0
                            else:
                                rec = {"id": len(CTX.store.data["dbs"]) + 1,
                                       "name": name, "user": user,
                                       "size_bytes": 0, "tables": 0,
                                       "engine": engine}
                                CTX.store.data["dbs"].append(rec)
                                new["db_id"] = rec["id"]
                        db_info = {"name": name, "user": user,
                                   "password": password, "engine": engine}
    except Exception as exc:  # noqa: BLE001
        # откат: убираем конфиги и созданные файлы нового сайта
        try:
            templates.remove_site_configs(new, domain)
        except Exception:  # noqa: BLE001
            pass
        if created_files:
            try:
                shutil.rmtree(site_docroot_abs(new), ignore_errors=True)
            except Exception:  # noqa: BLE001
                pass
        return err("копирование не удалось: %s" % str(exc)[:300], 500)
    with STATE_LOCK:
        if any(s["domain"] == domain for s in CTX.store.data["sites"]):
            return err("такой сайт уже есть")
        CTX.store.data["sites"].append(new)
        CTX.store.notify("Сайт %s скопирован в %s"
                         % (src["domain"], domain))
        CTX.store.log_action("Копирование сайта %s → %s"
                             % (src["domain"], domain))
        CTX.store.save()
    extra = {"site_id": new["id"], "domain": domain, "db": db_info}
    if warnings:
        extra["warnings"] = warnings
    return ok(message="сайт %s создан копией %s"
               % (domain, src["domain"]), **extra)


# -- импорт сайта архивом (переезд с другого хостинга) ------------------------

@post("/api/sites/import")
def sites_import_archive(handler, body):
    """Импорт сайта: zip с файлами (+ опционально дамп базы) в multipart.

    Поля: domain (существующий или новый сайт), clean (1 — очистить папку),
    file (zip), sql (файл дампа, необязательно), db_name (куда импортировать
    дамп, необязательно), engine (mysql|pg)."""
    import zipfile as _zipfile
    from ..context import run
    from .. import utils
    from ..core import db as db_mod

    ctype = handler.headers.get("Content-Type", "")
    parts = utils.parse_multipart(handler.read_body(), ctype)
    domain, clean, zip_data, zip_name = "", False, None, ""
    sql_data, sql_name, db_name, engine = None, "", "", "mysql"
    for part in parts:
        if part["name"] == "domain":
            domain = part["data"].decode("utf-8", "replace").strip().lower()
        elif part["name"] == "clean":
            clean = part["data"].strip() in (b"1", b"true", b"on")
        elif part["name"] == "db_name":
            db_name = part["data"].decode("utf-8", "replace").strip().lower()
        elif part["name"] == "engine":
            engine = (part["data"].decode("utf-8", "replace").strip()
                      or "mysql")
        elif part["name"] == "file" and part["filename"]:
            zip_data, zip_name = part["data"], part["filename"]
        elif part["name"] == "sql" and part["filename"]:
            sql_data, sql_name = part["data"], part["filename"]
    if not utils.valid_domain(domain):
        return err("укажите корректный домен")
    if not zip_data:
        return err("прикрепите zip-архив с файлами сайта")
    site = CTX.store.find_site_by_domain(domain)
    created_new = site is None
    if created_new:
        # создаём простой nginx-сайт (без PHP — тип меняется в настройках)
        from ..state import default_security
        st = CTX.store.data
        if any(s["domain"] == domain for s in st["sites"]):
            return err("сайт уже существует")
        docroot = ("demo_www/%s/public_html" % domain) if CTX.demo \
            else os.path.join(CTX.www_root, domain, "public_html")
        site = {
            "id": _new_site_id(),
            "domain": domain, "enabled": True, "parent": 0,
            "maintenance": False, "webserver": "nginx", "php": "",
            "php_modules": [], "docroot": docroot,
            "ssl": {"kind": "none", "domains": [], "expires": ""},
            "fpm": None,
            "node": {"enabled": False, "version": "20", "port": 3000,
                     "script": "app.js"},
            "security": default_security(), "created": utils.now_str(),
            "db_id": 0}
        from ..state import default_perf, default_snippets
        site["perf"] = default_perf()
        site["snippets"] = default_snippets()
        e = templates.provision_site_files(site)
        if e:
            return err(e, 500)
        okc, errc = templates.write_site_configs(site)
        if not okc:
            return err("конфиги не применены: %s" % errc, 500)
    docroot = site_docroot_abs(site)
    if not os.path.isdir(docroot):
        os.makedirs(docroot, exist_ok=True)
    report = []
    # 1. распаковка архива в docroot (анти path-traversal на каждом члене)
    staging = docroot + ".hp-import"
    shutil.rmtree(staging, ignore_errors=True)
    os.makedirs(staging)
    try:
        try:
            with _zipfile.ZipFile(io.BytesIO(zip_data)) as z:
                members = []
                for m in z.namelist():
                    norm = os.path.normpath(m)
                    if norm.startswith("..") or os.path.isabs(norm):
                        shutil.rmtree(staging, ignore_errors=True)
                        if created_new:
                            templates.remove_site_configs(site)
                            shutil.rmtree(docroot, ignore_errors=True)
                        return err("небезопасное имя в архиве: %s" % m)
                    members.append(m)
                z.extractall(staging, members=members)
        except _zipfile.BadZipFile:
            shutil.rmtree(staging, ignore_errors=True)
            if created_new:
                # откатываем созданный под импорт сайт: конфиги и папку
                templates.remove_site_configs(site)
                try:
                    shutil.rmtree(docroot, ignore_errors=True)
                except OSError:
                    pass
            return err("файл не zip-архив (или повреждён)")
        # если архив с одним корневым каталогом — поднимаем содержимое
        entries = os.listdir(staging)
        if len(entries) == 1 and os.path.isdir(
                os.path.join(staging, entries[0])):
            inner = os.path.join(staging, entries[0])
            for name in os.listdir(inner):
                shutil.move(os.path.join(inner, name),
                            os.path.join(staging, name))
            os.rmdir(inner)
        if clean:
            for name in os.listdir(docroot):
                p = os.path.join(docroot, name)
                if os.path.isdir(p) and not os.path.islink(p):
                    shutil.rmtree(p, ignore_errors=True)
                else:
                    try:
                        os.remove(p)
                    except OSError:
                        pass
        # перенос в docroot (сначала проверка всех целей на симлинки)
        try:
            _safe_import_move(staging, docroot)
        except (OSError, RuntimeError) as e:
            if created_new:
                templates.remove_site_configs(site)
                shutil.rmtree(docroot, ignore_errors=True)
            return err("импорт отменён: %s" % e, 400)
        report.append("файлы распакованы в %s" % docroot)
        run(["chown", "-R", "www-data:www-data", docroot], as_root=True,
            timeout=120)
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    # сайт добавляем только после успешной распаковки: раньше при ошибке
    # zip он оставался в state как «полупустой» и воскресал после save
    if created_new:
        CTX.store.data["sites"].append(site)
    # 2. импорт дампа базы
    if sql_data and db_name:
        okc, msg = db_mod.import_dump(db_name, sql_data, sql_name, engine)
        report.append("база %s: %s" % (db_name, msg))
        if not okc:
            CTX.store.save()
            return err("; ".join(report), 400)
    CTX.store.notify("Импорт сайта %s из архива: %s"
                     % (domain, "; ".join(report)))
    return done("импорт %s завершён: %s" % (domain, "; ".join(report)),
                {"site_id": site["id"]})


@post("/api/sites/update")
def update_site(handler, body):
    site, e = site_or_404(body)
    if e:
        return e
    import re as _re
    old_node_enabled = bool((site.get("node") or {}).get("enabled"))
    # Значения попадают в root-конфиги (nginx/fpm/systemd), поэтому сначала
    # проверяем ВСЁ во временных переменных и только потом применяем к site.
    # Раньше невалидный запрос успевал испортить site в памяти.
    new_ws = str(body.get("webserver", site.get("webserver")) or "")
    if not _re.match(r"^(nginx|nginx[+]php|nginx[+]apache|apache|"
                     r"nginx[+]node|static)$", new_ws):
        return err("недопустимый веб-сервер")
    if new_ws == "nginx+php":  # старый идентификатор из старых сборок
        new_ws = "nginx"
    old_php = str(site.get("php") or "")
    new_php = str(body.get("php", site.get("php")) or "")
    if new_php and not _re.match(r"^[0-9]+[.][0-9]+$", new_php):
        return err("недопустимая версия PHP")
    php_saved = str(site.get("php_saved") or "")
    if new_ws in ("static", "nginx+node"):
        # не теряем выбранную версию PHP: при возврате на PHP-режим
        # она снова станет активной
        php_saved = new_php or old_php or php_saved
        new_php = ""
    elif not new_php:
        new_php = php_saved or old_php
    mods = body.get("php_modules", site.get("php_modules") or [])
    if not isinstance(mods, list):
        return err("некорректный список PHP-модулей")
    clean_mods = []
    for m in mods:
        m = str(m or "")
        if not _re.match(r"^[a-z0-9][a-z0-9_-]{0,31}$", m):
            return err("некорректное имя PHP-модуля: %s" % m[:40])
        clean_mods.append(m)
    clean_mods = list(dict.fromkeys(clean_mods))
    fpm = dict(site.get("fpm") or {})
    if isinstance(body.get("fpm"), dict):
        fpm.update(body["fpm"])
    if fpm:
        if str(fpm.get("pm") or "dynamic") not in ("dynamic", "static",
                                                   "ondemand"):
            return err("недопустимый режим FPM")
        for k in ("max_children", "start_servers", "min_spare", "max_spare"):
            if k not in fpm:
                continue
            try:
                v = int(fpm.get(k) or 0)
            except (TypeError, ValueError):
                return err("некорректное значение %s" % k)
            if not (1 <= v <= 999):
                return err("некорректное значение %s" % k)
            fpm[k] = v
    node = dict(site.get("node") or {})
    if isinstance(body.get("node"), dict):
        node.update(body["node"])
    new_ip = None
    if "ip" in body:
        new_ip, ip_err = ips_mod.validate_site_ip(body.get("ip"))
        if ip_err:
            return err(ip_err)
    if node:
        try:
            nport = int(node.get("port") or 0)
        except (TypeError, ValueError):
            return err("некорректный порт Node.js")
        if not (1 <= nport <= 65535):
            return err("некорректный порт Node.js")
        node["port"] = nport
        node["script"] = str(node.get("script") or "")[:200]
        if chr(10) in node["script"] or chr(13) in node["script"] or \
                " " in node["script"] or "\t" in node["script"]:
            return err("некорректный скрипт Node.js")
        node["enabled"] = bool(node.get("enabled"))
        node["version"] = str(node.get("version") or "20")[:10]
    # --- применяем проверенные значения ---
    site["webserver"] = new_ws
    site["php"] = new_php
    if php_saved:
        site["php_saved"] = php_saved
    site["php_modules"] = clean_mods
    if fpm:
        site["fpm"] = fpm
    if node:
        site["node"] = node
    if new_ip is not None:
        site["ip"] = new_ip
    www_reissue = False
    if "www" in body:
        old_www = bool(site.get("www"))
        site["www"] = bool(body["www"])
        # включили www у сайта с сертификатом — перевыпускаем его c www-именем
        www_reissue = (site["www"] and not old_www and
                       not site.get("parent") and
                       (site.get("ssl") or {}).get("kind") == "letsencrypt")
    if isinstance(body.get("perf"), dict):
        from ..state import default_perf
        perf = site.setdefault("perf", default_perf())
        for key in default_perf():
            if key in body["perf"]:
                perf[key] = bool(body["perf"][key])
    if isinstance(body.get("snippets"), dict):
        from ..state import default_snippets
        snip = site.setdefault("snippets", default_snippets())
        if "www_redirect" in body["snippets"]:
            snip["www_redirect"] = bool(body["snippets"]["www_redirect"])
        if "admin_ip" in body["snippets"]:
            ips = [ip.strip() for ip in
                   str(body["snippets"]["admin_ip"]).replace(",", " ").split()
                   if ip.strip()]
            bad = [ip for ip in ips if not utils.valid_ip(ip)]
            if bad:
                return err("некорректный IP: %s" % ", ".join(bad))
            snip["admin_ip"] = " ".join(ips[:20])
        if "admin_path" in body["snippets"]:
            import re as _re
            ap = _re.sub(r"[^a-zA-Z0-9_\-/]", "",
                         str(body["snippets"]["admin_path"] or "")
                         ).strip("/")
            snip["admin_path"] = ap[:100] or "admin"
        if "upload_size" in body["snippets"]:
            v = str(body["snippets"]["upload_size"] or "").strip()
            snip["upload_size"] = v if v in ("64m", "128m", "256m", "512m",
                                             "1g", "2g") else ""
    if isinstance(body.get("error_pages"), dict):
        allowed = (400, 401, 403, 404, 405, 429, 500, 502, 503)
        pages = {}
        for k, v in body["error_pages"].items():
            try:
                code = int(k)
            except (TypeError, ValueError):
                continue
            if code not in allowed:
                continue
            uri = str(v or "").strip()
            if not uri:
                continue
            if not _re.match(r"^/[A-Za-z0-9._~!$&'()*+,;=:@%/\-]*$", uri) \
                    or ".." in uri:
                return err("некорректный путь страницы ошибок: %s" % uri[:60])
            pages[str(code)] = uri
        site["error_pages"] = pages
    if "aliases" in body:
        raw = body.get("aliases") or []
        if not isinstance(raw, list):
            return err("некорректный список доменов-алиасов")
        aliases = []
        for a in raw[:20]:
            a = str(a or "").strip().lower()
            if not a:
                continue
            if not utils.valid_domain(a):
                return err("некорректный домен-алиас: %s" % a[:60])
            if a == site["domain"]:
                return err("алиас совпадает с основным доменом")
            if a not in aliases:
                aliases.append(a)
        site["aliases"] = aliases
    if "redirects" in body:
        raw = body.get("redirects") or []
        if not isinstance(raw, list):
            return err("некорректный список редиректов")
        redirects = []
        for r in raw[:50]:
            if not isinstance(r, dict):
                continue
            src = str(r.get("from") or "").strip()
            dst = str(r.get("to") or "").strip()
            try:
                code = int(r.get("code") or 301)
            except (TypeError, ValueError):
                code = 301
            if not src or not dst:
                continue
            if not _re.match(r"^/[A-Za-z0-9._~!$&'()*+,;=:@%/\-]*$", src) \
                    or ".." in src:
                return err("некорректный путь редиректа: %s" % src[:60])
            if dst.startswith("/"):
                if not _re.match(
                        r"^/[A-Za-z0-9._~!$&'()*+,;=:@%/\-]*$", dst) \
                        or ".." in dst:
                    return err("некорректный адрес редиректа: %s" % dst[:60])
            elif not _re.match(
                    r"^https?://[A-Za-z0-9.\-]+(:\d+)?"
                    r"(/[A-Za-z0-9._~!$&'()*+,;=:@%/\-]*)?$", dst):
                return err("адрес редиректа должен быть путём или http(s)-"
                           "ссылкой: %s" % dst[:60])
            if code not in (301, 302):
                return err("код редиректа — 301 или 302")
            redirects.append({"from": src, "to": dst, "code": code})
        site["redirects"] = redirects
    if "hotlink" in body:
        site["hotlink"] = bool(body["hotlink"])
    if "isolation" in body:
        site["isolation"] = bool(body["isolation"])
    if "cdn" in body:
        cdn = str(body.get("cdn") or "").strip().lower()
        if cdn not in ("", "cloudflare"):
            return err("недопустимый CDN: поддерживается cloudflare")
        site["cdn"] = cdn
        site["cdn_checked"] = True
    if "enabled" in body:
        site["enabled"] = bool(body["enabled"])
    # Выключенный сайт должен отдавать заглушку 503, а не обычный конфиг:
    # раньше галочка «Сайт включён» в карточке только меняла флаг в state,
    # и сайт продолжал работать.
    if not site["enabled"]:
        okc, errc = templates.write_site_disabled(site)
        if not okc:
            return err("заглушка не применена: %s" % errc, 500)
    else:
        if not CTX.demo:
            templates.remove_site_disabled(site)
        okc, errc = templates.write_site_configs(site)
        if not okc:
            return err("конфиги не применены: %s" % errc, 500)
    node_now = bool(site.get("node", {}).get("enabled"))
    if old_node_enabled and not node_now:
        # выключили приложение — остановить юнит. apply() при enabled=False
        # выходит сразу, поэтому передаём временную копию с enabled=True
        tmp = dict(site)
        tmp["node"] = dict(site.get("node") or {}, enabled=True)
        nodejs.apply(tmp, "disable")
    elif node_now and site["enabled"]:
        nodejs.apply(site, "enable" if not old_node_enabled else "restart")
    msg = "настройки сайта %s сохранены" % site["domain"]
    if www_reissue:
        # certbot --expand в фоне: конфиг менять не нужно, серт обновится
        # в панелиной папке и сайт продолжит работать со старым до готовности
        import threading as _th
        CTX.store.notify("Перевыпускаю сертификат %s с www-именем…"
                         % site["domain"])

        def _reissue():
            from ..context import STATE_LOCK
            with STATE_LOCK:   # мутация state + save — только под замком
                oki, erri = ssl_mod.issue(site, "letsencrypt")
                if oki:
                    CTX.store.notify("Сертификат %s перевыпущен с www" %
                                     site["domain"])
                else:
                    CTX.store.notify("Перевыпуск сертификата %s не удался: %s"
                                     % (site["domain"], (erri or "")[:150]),
                                     "err")
                CTX.store.save()
        _th.Thread(target=_reissue, daemon=True).start()
        msg += "; сертификат перевыпускается с www-именем (уведомление придёт)"
    return done(msg)


def _auth_hash(password):
    if CTX.demo:
        return "$apr1$demo$" + secrets.token_hex(8)
    salt = secrets.token_hex(4)
    code, out, _err = run(
        ["openssl", "passwd", "-apr1", "-salt", salt, "-stdin"],
        input_text=password + "\n", timeout=15)
    if code == 0 and (out or "").startswith("$apr1$"):
        return out.strip()
    raise RuntimeError("не удалось создать htpasswd-хэш (openssl)")


def _auth_path(value):
    path = "/" + str(value or "").strip().strip("/") + "/"
    if path == "//" or path == "/":
        return None, "укажите каталог, например /admin/"
    if len(path) > 120 or ".." in path:
        return None, "некорректный путь каталога"
    if not re.match(r"^/[A-Za-z0-9._~!$&'()*+,;=:@%/\-]+/$", path):
        return None, ("путь: латиница, цифры и . _ - / (например, /admin/)")
    if path.startswith("/pma/"):
        return None, "/pma/ занят phpMyAdmin — выберите другой каталог"
    return path, ""


@post("/api/site/:sid/authdir/save")
def authdir_save(handler, body, sid):
    """Добавить/изменить пользователя защищённого каталога."""
    site = CTX.store.find_site(sid)
    if not site:
        return err("сайт не найден", 404)
    path, perr = _auth_path(body.get("path"))
    if perr:
        return err(perr, 400)
    login = str(body.get("login") or "").strip()
    if not re.match(r"^[A-Za-z0-9._-]{1,32}$", login):
        return err("логин: латиница, цифры, . _ -, до 32 символов")
    password = str(body.get("password") or "")
    if len(password) < 6:
        return err("пароль короче 6 символов")
    try:
        pwhash = _auth_hash(password)
    except RuntimeError as e:
        return err(str(e), 500)
    before = copy.deepcopy(site.get("auth_dirs") or [])
    dirs = site.setdefault("auth_dirs", [])
    dir_id = str(body.get("dir_id") or "")
    d = next((x for x in dirs if x.get("id") == dir_id), None)
    if d is None:
        d = next((x for x in dirs if x.get("path") == path), None)
    if d is None:
        d = {"id": secrets.token_hex(6), "path": path, "users": []}
        dirs.append(d)
    d["path"] = path
    users = d.setdefault("users", [])
    row = next((u for u in users if u.get("login") == login), None)
    if row is None:
        users.append({"login": login, "hash": pwhash})
    else:
        row["hash"] = pwhash
    okc, errc = templates.write_site_configs(site)
    if not okc:
        site["auth_dirs"] = before
        try:
            templates.write_site_configs(site)
        except Exception:  # noqa: BLE001
            pass
        return err("конфиг не применён: %s" % errc, 500)
    CTX.store.save()
    CTX.store.log_action("Сайт %s: защищён каталог %s (пользователь %s)"
                         % (site["domain"], path, login))
    return done("каталог %s защищён, пользователь %s добавлен"
                % (path, login))


@post("/api/site/:sid/authdir/user_delete")
def authdir_user_delete(handler, body, sid):
    site = CTX.store.find_site(sid)
    if not site:
        return err("сайт не найден", 404)
    dirs = site.get("auth_dirs") or []
    d = next((x for x in dirs if x.get("id") == str(
        body.get("dir_id") or "")), None)
    if not d:
        return err("каталог не найден", 404)
    login = str(body.get("login") or "")
    before = copy.deepcopy(dirs)
    d["users"] = [u for u in (d.get("users") or [])
                  if u.get("login") != login]
    if not d["users"]:
        dirs.remove(d)
    site["auth_dirs"] = dirs
    okc, errc = templates.write_site_configs(site)
    if not okc:
        site["auth_dirs"] = before
        return err("конфиг не применён: %s" % errc, 500)
    CTX.store.save()
    return done("пользователь %s удалён" % login)


@post("/api/site/:sid/authdir/delete")
def authdir_delete(handler, body, sid):
    site = CTX.store.find_site(sid)
    if not site:
        return err("сайт не найден", 404)
    dir_id = str(body.get("dir_id") or "")
    before = copy.deepcopy(site.get("auth_dirs") or [])
    site["auth_dirs"] = [x for x in (site.get("auth_dirs") or [])
                         if x.get("id") != dir_id]
    if len(site["auth_dirs"]) == len(before):
        return err("каталог не найден", 404)
    okc, errc = templates.write_site_configs(site)
    if not okc:
        site["auth_dirs"] = before
        return err("конфиг не применён: %s" % errc, 500)
    CTX.store.save()
    return done("защита каталога снята")


@post("/api/sites/toggle")
def toggle_site(handler, body):
    """Отключение сайта: вместо снятия конфига ставится заглушка
    «Сайт отключён» (HTTP 503), файлы и конфиги остаются на месте."""
    site, e = site_or_404(body)
    if e:
        return e
    site["enabled"] = not site["enabled"]
    if not CTX.demo:
        if site["enabled"]:
            templates.remove_site_disabled(site)
            okc, errc = templates.write_site_configs(site)
            if not okc:
                return err("конфиги не применены: %s" % errc, 500)
        else:
            okc, errc = templates.write_site_disabled(site)
            if not okc:
                return err("заглушка не применена: %s" % errc, 500)
    return done("сайт %s %s" % (site["domain"],
                                "включён" if site["enabled"]
                                else "отключён — показывает заглушку "
                                     "«Сайт отключён» (HTTP 503)"))


@post("/api/sites/maintenance")
def maintenance(handler, body):
    site, e = site_or_404(body)
    if e:
        return e
    enabled = bool(body.get("enabled"))
    okc, errc = templates.set_maintenance(site, enabled)
    if not okc:
        return err("режим обслуживания не применён: %s" % errc, 500)
    return done("режим обслуживания %s: %s"
                % (site["domain"], "включён (HTTP 503)" if enabled
                   else "выключен"))


@post("/api/sites/delete")
def delete_site(handler, body):
    site, e = site_or_404(body)
    if e:
        return e
    domain = site["domain"]
    # поддомены родителя удаляются отдельно
    children = [s for s in CTX.store.data["sites"]
                if s.get("parent") == site["id"]]
    if children and not body.get("force_with_children"):
        return err("у сайта есть поддомены (%s); удалите их сначала или "
                   "передайте force_with_children"
                   % ", ".join(c["domain"] for c in children), 400)
    errors = []
    for child in children:
        errors += _remove_site(child, body.get("delete_files"))
    errors += _remove_site(site, body.get("delete_files"))
    msg = ("сайт %s удалён%s" % (domain,
                                 " с поддоменами" if children else ""))
    if errors:
        msg += ("; предупреждения: " + "; ".join(errors[:3]))
    return done(msg)


def _remove_site(site, delete_files):
    """Удаляет сайт; возвращает список того, что удалить не удалось."""
    errors = []
    # приложения сайта: их БД/пароли не должны переживать сам сайт
    try:
        from ..core import webmail as webmail_mod, pma as pma_mod
        errors += webmail_mod.cleanup_site(site, bool(delete_files))
        errors += pma_mod.cleanup_site(site, bool(delete_files))
    except Exception as e:  # noqa: BLE001
        errors.append("приложения сайта: %s" % str(e)[:150])
    templates.remove_site_configs(site)
    f2b_mod.reload_if_enabled()
    nodejs.remove_unit(site)
    # связанные аккаунты доступа: сайта не будет — оставлять вход нельзя
    for acc in ftp_mod.accounts_for_site(site["id"]):
        okc, e = ftp_mod.delete_account(acc.get("id"))
        if not okc:
            errors.append("FTP %s: %s" % (acc.get("login"), e))
    for acc in sftp_mod.accounts_for_site(site["id"]):
        okc, e = sftp_mod.delete_account(acc.get("id"))
        if not okc:
            errors.append("SFTP %s: %s" % (acc.get("login"), e))
    if (site.get("ssl") or {}).get("kind") not in ("", "none", None):
        try:
            ssl_mod.delete(site)
        except Exception as e:  # noqa: BLE001
            errors.append("SSL: %s" % str(e)[:150])
    CTX.store.data.get("health", {}).pop(site["domain"], None)
    if site.get("db_id"):
        errors.append("база данных сайта не удалена автоматически")
    dns_zone = next((z for z in CTX.store.data.get("dns", {}).get(
        "zones", []) if z.get("domain") == site["domain"]), None)
    if dns_zone:
        mail_domains = {d.get("domain")
                        for d in (CTX.store.data.get("mail", {})
                                  .get("domains") or [])}
        if site["domain"] in mail_domains:
            errors.append("DNS-зона %s оставлена: домен используется почтой"
                          % site["domain"])
        else:
            okc, derr = dns_mod.delete_zone(site["domain"])
            if not okc:
                errors.append("DNS %s: %s" % (site["domain"], derr))
    if delete_files:
        try:
            root = os.path.realpath(
                site_docroot_abs(site) if not CTX.demo
                else os.path.join(CTX.home, site["docroot"]))
            base = os.path.realpath(
                CTX.www_root if not CTX.demo
                else os.path.join(CTX.home, "demo_www"))
            # Стандартный docroot — <base>/<домен>/public_html: удаляем папку
            # домена. Но НИКОГДА не поднимаемся выше base: docroot вида
            # /var/www раньше приводил к удалению /var целиком.
            target = root
            parent = os.path.dirname(root)
            if os.path.dirname(parent) == base and \
                    os.path.basename(root) == "public_html":
                target = parent
            if target == base or not target.startswith(base + os.sep):
                msg = ("файлы сайта %s не удалены: папка вне %s"
                       % (site["domain"], base))
                CTX.store.notify(msg, "warn")
                errors.append(msg)
            elif os.path.exists(target):
                try:
                    shutil.rmtree(target)
                except OSError as e:
                    msg = "файлы %s: %s" % (target, e)
                    CTX.store.notify(msg, "warn")
                    errors.append(msg)
        except OSError as e:
            errors.append("файлы сайта: %s" % e)
    CTX.store.data["sites"] = [s for s in CTX.store.data["sites"]
                               if s["id"] != site["id"]]
    CTX.store.notify("Сайт %s удалён" % site["domain"], "warn")
    return errors


@post("/api/sites/ssl")
def issue_ssl(handler, body):
    site, e = site_or_404(body)
    if e:
        return e
    okc, errc = ssl_mod.issue(site, body.get("kind", "letsencrypt"),
                              body.get("email", ""))
    if okc:
        # применяем listen 443 ssl к конфигу веб-сервера
        okc2, errc2 = templates.write_site_configs(site)
        if not okc2:
            return err("сертификат выпущен, но конфиг не применён: %s"
                       % errc2, 500)
        return done("сертификат для %s выпущен" % site["domain"])
    return err(errc, 500)


@post("/api/sites/ssl_custom")
def upload_ssl_custom(handler, body):
    """Загрузка своего сертификата (в т.ч. wildcard) из PEM."""
    site, e = site_or_404(body)
    if e:
        return e
    cert = str(body.get("cert") or "")
    key = str(body.get("key") or "")
    chain = str(body.get("chain") or "")
    if not cert or not key:
        return err("укажите сертификат и приватный ключ", 400)
    okc, errc = ssl_mod.issue_custom(site, cert, key, chain)
    if not okc:
        return err(errc, 400)
    okc2, errc2 = templates.write_site_configs(site)
    if not okc2:
        return err("сертификат сохранён, но конфиг не применён: %s"
                   % errc2, 500)
    return done("свой сертификат для %s применён" % site["domain"])


@post("/api/sites/ssl_delete")
def delete_ssl(handler, body):
    site, e = site_or_404(body)
    if e:
        return e
    ssl_mod.delete(site)
    # убираем 443-блок, иначе nginx останется со ссылками на удалённые файлы
    okc, errc = templates.write_site_configs(site)
    if not okc:
        return err("сертификат удалён, но конфиг не применён: %s"
                   % errc, 500)
    return done("сертификат %s удалён" % site["domain"])


@post("/api/sites/node")
def node_action(handler, body):
    site, e = site_or_404(body)
    if e:
        return e
    action = body.get("action", "restart")
    if action not in ("restart", "stop", "enable", "disable"):
        return err("недопустимое действие")
    if action == "enable":
        site["node"]["enabled"] = True
    # apply вызываем ДО переключения флага: при выключенном enabled она
    # выходит сразу, и «disable» не останавливал процесс приложения
    okc, errc = nodejs.apply(site, action)
    if action in ("enable", "disable"):
        site["node"]["enabled"] = action == "enable"
        # конфиг nginx (proxy_pass на порт приложения) надо перегенерировать
        okc2, errc2 = templates.write_site_configs(site)
        if not okc2:
            return err("конфиг не применён: %s" % errc2, 500)
    if okc:
        return done("Node.js: %s — %s" % (site["domain"], action))
    return err(errc, 500)


@post("/api/sites/npm")
def npm_install(handler, body):
    site, e = site_or_404(body)
    if e:
        return e
    from ..context import run
    if CTX.demo:
        return done("демо: npm install выполнен")
    code, out, errs = run(["npm", "install", "--prefix",
                           site_docroot_abs(site)], timeout=600)
    return done("npm install завершён" if code == 0
                else "npm: ошибка: %s" % errs[:300])


# -- данные сайта -----------------------------------------------------------

@get("/api/site/:sid/stats")
def site_stats_api(handler, qs, sid):
    site = CTX.store.find_site(sid)
    if not site:
        return err("сайт не найден", 404)
    try:
        days = int(qs.get("days", ["14"])[0] or 14)
    except (TypeError, ValueError):
        return err("некорректный параметр days", 400)
    days = max(1, min(90, days))
    filtr = {}
    for key in ("code", "ip", "url", "since", "until"):
        if qs.get(key, [""])[0]:
            filtr[key] = qs[key][0]
    if qs.get("errors_only", ["0"])[0] in ("1", "true"):
        filtr["errors_only"] = True
    if qs.get("bots_only", ["0"])[0] in ("1", "true"):
        filtr["bots_only"] = True
    bot = (qs.get("bot", [""])[0] or "").strip()
    if bot:
        filtr["bot"] = bot[:80]
    raw_period = (qs.get("period", [""])[0] or "").strip().lower()
    if raw_period:
        if raw_period == "all":
            days = 90
        elif raw_period == "today":
            days = 1
            filtr["since"] = dt.date.today().isoformat()
        elif raw_period in ("7", "14", "30", "90"):
            days = int(raw_period)
            filtr["since"] = (dt.date.today() - dt.timedelta(
                days=days - 1)).isoformat()
        else:
            return err("некорректный период", 400)
    if filtr.get("code") and not str(filtr["code"]).isdigit():
        return err("некорректный код статуса")
    return ok(stats=stats.site_stats(site, days,
                                     filtr or None))


@get("/api/site/:sid/logs")
def site_logs(handler, qs, sid):
    site = CTX.store.find_site(sid)
    if not site:
        return err("сайт не найден", 404)
    kind = "error" if qs.get("type", ["access"])[0] == "error" else "access"
    filtr = {}
    for key in ("q", "code", "ip", "url", "since", "until"):
        if qs.get(key, [""])[0]:
            filtr[key] = qs[key][0]
    if qs.get("errors_only", ["0"])[0] in ("1", "true"):
        filtr["errors_only"] = True
    if qs.get("bots_only", ["0"])[0] in ("1", "true"):
        filtr["bots_only"] = True
    if filtr.get("code") and not str(filtr["code"]).isdigit():
        return err("некорректный код статуса")
    if filtr.get("ip") and not utils.valid_ip(filtr["ip"]):
        return err("некорректный IP")
    try:
        limit = int(qs.get("limit", ["300"])[0] or 300)
    except (TypeError, ValueError):
        return err("некорректный параметр limit", 400)
    limit = min(limit, 1000)
    lines, total = stats.read_log(site, kind, filtr=filtr, limit=limit)
    lp = templates.site_log_paths(site)
    return ok(lines=lines, total=total, filtered=len(lines),
              path=lp[kind])


@get("/api/site/:sid/node_logs")
def node_logs(handler, qs, sid):
    site = CTX.store.find_site(sid)
    if not site:
        return err("сайт не найден", 404)
    return ok(lines=nodejs.logs(site))


@get("/api/site/:sid/health")
def site_health(handler, qs, sid):
    site = CTX.store.find_site(sid)
    if not site:
        return err("сайт не найден", 404)
    return ok(report=health.site_report(site))


@post("/api/site/:sid/health_reset")
def site_health_reset(handler, body, sid):
    """Сбрасывает проверки/инциденты сайта (полезно после починки)."""
    site = CTX.store.find_site(sid)
    if not site:
        return err("сайт не найден", 404)
    from ..context import STATE_LOCK
    with STATE_LOCK:
        h = CTX.store.data.setdefault("health", {}).setdefault(
            site["domain"], {"checks": [], "incidents": []})
        h["checks"] = []
        h["incidents"] = []
        CTX.store.save()
    return done("история проверок %s сброшена" % site["domain"])


@get("/api/site/:sid/dns_check")
def site_dns_check(handler, qs, sid):
    """Проверка: указывает ли домен на этот сервер (перед выпуском SSL)."""
    site = CTX.store.find_site(sid)
    if not site:
        return err("сайт не найден", 404)
    from ..context import run
    domain = site["domain"]
    ipv4 = [ip for ip in _dig(domain, "A") if ":" not in ip]
    ipv6 = [ip for ip in _dig(domain, "AAAA") if ":" in ip]
    code2, out2, _ = run(["hostname", "-I"], timeout=10)
    server_ips = out2.split() if code2 == 0 else []
    dns_ok, via = _a_ok(site, ipv4, server_ips)
    return ok(domain=domain, ipv4=ipv4, ipv6=ipv6,
              server_ips=server_ips, dns_ok=dns_ok, via=via)


@get("/api/site/:sid/load")
def site_load_api(handler, qs, sid):
    site = CTX.store.find_site(sid)
    if not site:
        return err("сайт не найден", 404)
    return ok(load=stats.site_load(site))


# -- чек-лист здоровья сайта -------------------------------------------------

# дата окончания поддержки PHP (EOL); истёкшие версии помечаются fail
PHP_EOL = {"7.4": "2022-11-28", "8.0": "2023-11-26", "8.1": "2025-12-31",
           "8.2": "2026-12-31", "8.3": "2027-12-31", "8.4": "2028-12-31",
           "8.5": "2029-12-31"}



def _audit_fetch(path, host, https=False, gzip=False, no_redirect=False,
                 ip=None):
    """GET на собственный веб-сервер по нужному адресу с Host —
    работает даже если DNS домена ещё не настроен. ip берём из
    привязки сайта: 127.0.0.1 попадал в default-vhost и давал 404."""
    import ssl as _ssl
    import urllib.error
    import urllib.request
    target = ip or "127.0.0.1"
    url = ("https://" if https else "http://") + target + path
    headers = {"Host": host, "User-Agent": "HostPanel/audit"}
    if gzip:
        headers["Accept-Encoding"] = "gzip"
    req = urllib.request.Request(url, headers=headers)
    ctx = _ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = _ssl.CERT_NONE

    class _NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *a, **k):
            return None

    # Всегда без редиректов: иначе HTTP→HTTPS уводит проверку с origin
    # на публичный домен (а локально он может резолвиться в 127.0.1.1
    # и давать 404 от заглушки панели).
    opener = urllib.request.build_opener(
        _NoRedirect, urllib.request.HTTPSHandler(context=ctx))
    try:
        with opener.open(req, timeout=10) as resp:
            return resp.status, dict(resp.headers)
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers or {})
    except Exception as e:  # noqa: BLE001 — сетевые ошибки
        return 0, {"error": str(e)}


@get("/api/site/:sid/audit")
def site_audit(handler, qs, sid):
    """Чек-лист здоровья сайта: HTTPS, редирект, сжатие, кэш статики,
    заголовки безопасности, версия PHP, доля ошибок 5xx."""
    site = CTX.store.find_site(sid)
    if not site:
        return err("сайт не найден", 404)
    import datetime as _dt
    domain = site["domain"]
    checks = []

    def add(name, status, detail="", hint=""):
        checks.append({"name": name, "status": status,
                       "detail": detail, "hint": hint})

    if not site.get("enabled"):
        add("Сайт включён", "fail", "сайт отключён в панели",
            "Включите сайт кнопкой «Вкл/выкл» в списке сайтов.")
        return ok(checks=checks, score=0, demo=CTX.demo)

    perf = site.get("perf") or {}
    ssl_info = site.get("ssl") or {}
    has_ssl = ssl_info.get("kind") not in ("", "none")
    check_ip = health._site_check_ip(site)

    # в демо нет веб-сервера — синтезируем результаты из состояния
    if CTX.demo:
        add("DNS домена", "ok", "домен указывает на этот сервер")
        add("Сайт отвечает по HTTP", "ok", "HTTP 200")
        if has_ssl:
            add("Сайт отвечает по HTTPS", "ok", "HTTP 200")
            add("Срок сертификата", "ok", "67 дн. до истечения")
            add("Редирект HTTP → HTTPS", "ok", "HTTP 301")
        else:
            add("HTTPS (SSL)", "warn", "сертификат не выпущен",
                "Выпустите бесплатный Let's Encrypt во вкладке «SSL» — "
                "сайт откроется по https:// с замочком.")
        if perf.get("gzip"):
            add("Сжатие ответов (gzip)", "ok", "включено в профиле сайта")
        else:
            add("Сжатие ответов (gzip)", "warn", "не включено",
                "Включите галочку «Сжатие (gzip)» во вкладке «Основное» — "
                "страницы станут загружаться быстрее.")
        if perf.get("static_cache"):
            add("Кэш статики в браузере", "ok", "включено в профиле сайта")
        else:
            add("Кэш статики в браузере", "warn", "заголовки кэша не выдаются",
                "Включите «Кэш картинок и стилей (30 дней)» во вкладке "
                "«Основное» — повторные посещения станут заметно быстрее.")
        if has_ssl:
            if perf.get("hsts"):
                add("Заголовок HSTS", "ok", "включён в профиле сайта")
            else:
                add("Заголовок HSTS", "warn", "не установлен",
                    "Включите «HSTS» во вкладке «Основное» — браузер будет "
                    "ходить на сайт только по HTTPS.")
        if site.get("php"):
            add("Версия PHP", "ok", "PHP %s, поддержка актуальна"
                % site["php"])
        add("Ошибки 5xx", "ok", "ошибок сервера нет (0%)")
        score = round(100.0 * sum(1 for c in checks if c["status"] == "ok") /
                      max(1, len([c for c in checks if c["status"] != "skip"])))
        return ok(checks=checks, score=score, demo=True)

    # 1. DNS (публичный резолв, Cloudflare-прокси учитывается)
    from ..context import run as _run
    a_records = [ip for ip in _dig(domain, "A") if ":" not in ip]
    code2, out2, _ = _run(["hostname", "-I"], timeout=10)
    server_ips = out2.split() if code2 == 0 else []
    dns_ok, via = _a_ok(site, a_records, server_ips)
    if dns_ok:
        add("DNS домена", "ok",
            "домен за Cloudflare" if via == "cloudflare"
            else "домен указывает на этот сервер")
    else:
        add("DNS домена", "fail", "домен не указывает на сервер",
            "Добавьте у регистратора A-запись: %s → %s. "
            "Изменения применяются до нескольких часов."
            % (domain, ", ".join(server_ips[:2]) or "IP сервера"))

    # 2. HTTP-ответ
    code, _h = _audit_fetch("/", domain, ip=check_ip)
    if 200 <= code < 400:
        add("Сайт отвечает по HTTP", "ok", "HTTP %d" % code)
    elif code == 503 and site.get("maintenance"):
        add("Сайт отвечает", "warn", "HTTP 503 — включён режим обслуживания")
    else:
        add("Сайт отвечает по HTTP", "fail", "код %s" % (code or "нет связи"),
            "Проверьте конфиг веб-сервера и журнал сайта (вкладка «Логи»).")

    # 3. HTTPS + сертификат + редирект
    if not has_ssl:
        add("HTTPS (SSL)", "warn", "сертификат не выпущен",
            "Выпустите бесплатный Let's Encrypt во вкладке «SSL» — "
            "сайт откроется по https:// с замочком.")
    else:
        hcode, _ = _audit_fetch("/", domain, https=True, ip=check_ip)
        if 200 <= hcode < 400:
            add("Сайт отвечает по HTTPS", "ok", "HTTP %d" % hcode)
        else:
            add("Сайт отвечает по HTTPS", "fail",
                "код %s" % (hcode or "нет связи"),
                "Проверьте, что сертификат выпущен и конфиг сайта применён.")
        try:
            days = (_dt.date.fromisoformat(ssl_info.get("expires", "")) -
                    _dt.date.today()).days
        except ValueError:
            days = 0
        if days > 20:
            add("Срок сертификата", "ok", "%d дн. до истечения" % days)
        else:
            add("Срок сертификата", "fail", "%d дн. до истечения" % max(days, 0),
                "Перевыпустите сертификат во вкладке «SSL» (Let's Encrypt "
                "продлевается автоматически, если включено «Автопродление» "
                "на странице «Планировщик»).")
        rcode, _ = _audit_fetch("/", domain, no_redirect=True, ip=check_ip)
        if rcode in (301, 302, 308):
            add("Редирект HTTP → HTTPS", "ok", "HTTP %d" % rcode)
        else:
            add("Редирект HTTP → HTTPS", "warn",
                "HTTP по-прежнему открывается без перенаправления",
                "Пересохраните настройки сайта — панель добавит редирект "
                "в конфиг nginx при действующем SSL.")

    base_https = has_ssl

    # 4. Сжатие (gzip)
    code, h = _audit_fetch("/", domain, https=base_https, gzip=True,
                           ip=check_ip)
    enc = (h.get("Content-Encoding") or "").lower()
    if "gzip" in enc or "br" in enc:
        add("Сжатие ответов (gzip)", "ok", enc)
    elif perf.get("gzip"):
        add("Сжатие ответов (gzip)", "ok", "включено в профиле сайта")
    else:
        add("Сжатие ответов (gzip)", "warn", "не включено",
            "Включите галочку «Сжатие (gzip)» во вкладке «Основное» — "
            "страницы станут загружаться быстрее.")

    # 5. Кэш статики
    code, h = _audit_fetch("/hostpanel-audit-check.css", domain,
                           https=base_https, no_redirect=True, ip=check_ip)
    cc = h.get("Cache-Control") or h.get("Expires") or ""
    if "max-age" in cc or h.get("Expires"):
        add("Кэш статики в браузере", "ok", cc[:60])
    elif perf.get("static_cache"):
        add("Кэш статики в браузере", "ok", "включено в профиле сайта")
    else:
        add("Кэш статики в браузере", "warn", "заголовки кэша не выдаются",
            "Включите «Кэш картинок и стилей (30 дней)» во вкладке "
            "«Основное» — повторные посещения станут заметно быстрее.")

    # 6. Заголовки безопасности
    if has_ssl:
        code, h = _audit_fetch("/", domain, https=True, ip=check_ip)
        hsts = h.get("Strict-Transport-Security") or ""
        if hsts:
            add("Заголовок HSTS", "ok", hsts[:50])
        elif perf.get("hsts"):
            add("Заголовок HSTS", "ok", "включён в профиле сайта")
        else:
            add("Заголовок HSTS", "warn", "не установлен",
                "Включите «HSTS» во вкладке «Основное» — браузер будет "
                "ходить на сайт только по HTTPS.")

    # 7. Версия PHP (EOL)
    if site.get("php"):
        eol = PHP_EOL.get(site["php"])
        if not eol:
            add("Версия PHP", "warn", "PHP %s — срок поддержки неизвестен"
                % site["php"])
        else:
            try:
                days = (_dt.date.fromisoformat(eol) -
                        _dt.date.today()).days
            except ValueError:
                days = 9999
            if days < 0:
                add("Версия PHP", "fail",
                    "PHP %s больше не получает обновления безопасности"
                    % site["php"],
                    "Переключите сайт на новую версию PHP во вкладке "
                    "«PHP и FPM» (предварительно проверьте совместимость).")
            elif days < 180:
                add("Версия PHP", "warn",
                    "PHP %s: поддержка закончится %s" % (site["php"], eol),
                    "Запланируйте переход на более новую версию PHP.")
            else:
                add("Версия PHP", "ok", "PHP %s, поддержка до %s"
                    % (site["php"], eol))

    # 8. Доля ошибок 5xx в свежем журнале
    lp = templates.site_log_paths(site)
    err_rate = _recent_5xx(lp["access"])
    if err_rate is None:
        add("Ошибки 5xx", "skip", "журнал пуст или недоступен")
    elif err_rate > 5:
        add("Ошибки 5xx", "fail", "%.0f%% запросов в свежем журнале — "
            "ошибки сервера" % err_rate,
            "Посмотрите журнал во вкладке «Логи» с фильтром "
            "«только ошибки».")
    elif err_rate > 0.5:
        add("Ошибки 5xx", "warn", "%.1f%% запросов — ошибки сервера"
            % err_rate)
    else:
        add("Ошибки 5xx", "ok", "ошибок сервера почти нет (%.1f%%)"
            % err_rate)

    score = round(100.0 * sum(1 for c in checks if c["status"] == "ok") /
                  max(1, len([c for c in checks
                              if c["status"] != "skip"])))
    return ok(checks=checks, score=score, demo=CTX.demo)


def _recent_5xx(path, max_bytes=300_000):
    """Доля 5xx в хвосте access-лога или None, если данных нет."""
    import os
    import re
    try:
        size = os.path.getsize(path)
    except OSError:
        return None
    try:
        with open(path, "rb") as f:
            if size > max_bytes:
                f.seek(-max_bytes, os.SEEK_END)
            data = f.read().decode("utf-8", "replace")
    except OSError:
        return None
    lines = [ln for ln in data.splitlines() if '" ' in ln]
    if len(lines) < 20:
        return None
    total = err = 0
    for ln in lines:
        m = re.search(r'"\s+(\d{3})\s', ln)
        if not m:
            continue
        total += 1
        if m.group(1).startswith("5"):
            err += 1
    return round(100.0 * err / total, 1) if total else None


@get("/api/site/:sid/conf")
def site_conf(handler, qs, sid):
    """Чтение конфигов сайта для встроенного редактора."""
    site = CTX.store.find_site(sid)
    if not site:
        return err("сайт не найден", 404)
    kind = qs.get("kind", ["nginx"])[0]
    domain = site["domain"]
    paths = {"nginx": lambda: confeditor.ensure_demo_nginx(site),
             "apache": lambda: confeditor.ensure_demo_apache(site),
             "fpm": lambda: confeditor.ensure_demo_fpm(site),
             "php": lambda: confeditor.php_ini_path(site.get("php") or "8.2",
                                                    site)}
    if kind not in paths or (kind == "apache" and
                             "apache" not in site["webserver"]):
        return err("конфиг недоступен для этого сайта")
    path = paths[kind]()
    if not os.path.exists(path) and kind in ("nginx", "apache"):
        okc, _ = templates.write_site_configs(site)
        if not okc or not os.path.exists(path):
            return err("конфиг ещё не сгенерирован")
    if not os.path.exists(path):
        return err("конфиг не найден", 404)
    from ..core import files as files_mod
    text, e = files_mod.read(path)
    if e:
        return err(e, 400)
    return ok(path=path, content=text, kind=kind)


@post("/api/site/:sid/conf")
def site_conf_save(handler, body, sid):
    """Сохранение конфига с валидацией и откатом при ошибке."""
    site = CTX.store.find_site(sid)
    if not site:
        return err("сайт не найден", 404)
    kind = body.get("kind", "")
    content = body.get("content", "")
    if not isinstance(kind, str) or not isinstance(content, str):
        return err("некорректный запрос")
    if len(content) > 1_000_000:
        return err("конфиг слишком большой")
    domain = site["domain"]
    savers = {"nginx": (lambda: confeditor.ensure_demo_nginx(site),
                        confeditor.save_nginx),
              "apache": (lambda: confeditor.ensure_demo_apache(site),
                         confeditor.save_apache),
              "fpm": (lambda: confeditor.ensure_demo_fpm(site),
                      confeditor.save_fpm),
              "php": (lambda: confeditor.php_ini_path(
                  site.get("php") or "8.2", site),
                  confeditor.save_php_ini)}
    if kind not in savers:
        return err("неизвестный тип конфига")
    path_fn, saver = savers[kind]
    path = path_fn()
    okc, errc = saver(path, content)
    if not okc:
        return err("конфиг не сохранён: %s" % errc, 400)
    return done("конфиг %s (%s) сохранён и проверен" % (domain, kind))


# -- безопасность сайта (гео/IP/WAF/боты/rate) --------------------------------

@post("/api/sites/security")
def save_security(handler, body):
    site, e = site_or_404(body)
    if e:
        return e
    from ..state import default_security
    sec = site.setdefault("security", default_security())
    updates = body.get("security") or {}
    # валидация
    if updates.get("geo_mode") not in (None, "off", "allow", "deny"):
        return err("некорректный режим гео-фильтра")
    countries = [c.upper() for c in (updates.get("geo_countries") or [])]
    for c in countries:
        if not utils.valid_country(c) or c not in config.COUNTRIES:
            return err("неизвестная страна: %s" % c)
    ip_allow = [ip.strip() for ip in (updates.get("ip_allow") or [])
                if ip.strip()]
    ip_deny = [ip.strip() for ip in (updates.get("ip_deny") or [])
               if ip.strip()]
    for ip in ip_allow + ip_deny:
        if not utils.valid_ip_net(ip):
            return err("некорректный IP или подсеть: %s" % ip)
    try:
        rate = int(updates.get("rate_limit") or 0)
        burst = int(updates.get("rate_burst") or 20)
    except (TypeError, ValueError):
        return err("лимит запросов должен быть числом")
    if not (0 <= rate <= 10000) or not (1 <= burst <= 10000):
        return err("лимит запросов вне допустимого диапазона")
    # --- WAF 2.0: комбинированные гео-списки ---
    geo_allow = [c.upper() for c in (updates.get("geo_allow") or [])]
    geo_deny = [c.upper() for c in (updates.get("geo_deny") or [])]
    for c in geo_allow + geo_deny:
        if not utils.valid_country(c) or c not in config.COUNTRIES:
            return err("неизвестная страна: %s" % c)
    if "geo_allow" in updates or "geo_deny" in updates:
        # новая схема: оба списка пусты = гео-фильтр выключен
        sec.pop("geo_mode", None)
        sec.pop("geo_countries", None)
    elif updates.get("geo_mode") in ("allow", "deny") and not countries:
        return err("выберите хотя бы одну страну")

    # --- WAF 2.0: категории ботов и UA-правила ---
    ua_categories = [str(c) for c in (updates.get("ua_categories") or [])]
    for c in ua_categories:
        if c not in config.BOT_CATEGORIES:
            return err("неизвестная категория ботов: %s" % c)
    import re as _re
    ua_rules = []
    for r in (updates.get("ua_rules") or [])[:100]:
        pat = str(r.get("pattern") or "").strip()
        if not pat:
            continue
        if len(pat) > 150 or any(ch in pat
                                 for ch in '"\\{};\r\n'):
            return err("недопустимый шаблон User-Agent: %s" % pat[:60])
        try:
            _re.compile(pat)
        except _re.error:
            return err("некорректный regex в User-Agent: %s" % pat[:60])
        ua_rules.append({"pattern": pat,
                         "note": str(r.get("note") or "")[:200]})
    ref_block = [d.strip().lower() for d in
                 (updates.get("ref_block") or [])[:200] if d.strip()]
    ref_allow = [d.strip().lower() for d in
                 (updates.get("ref_allow") or [])[:200] if d.strip()]
    for d in ref_block + ref_allow:
        if not utils.valid_domain(d):
            return err("некорректный домен источника: %s" % d)
    block_empty_ua = bool(updates.get("block_empty_ua"))
    block_empty_ref = bool(updates.get("block_empty_ref"))

    # применение
    if "geo_mode" in updates:
        sec["geo_mode"] = updates["geo_mode"]
    if "geo_countries" in updates:
        sec["geo_countries"] = countries
    if "geo_allow" in updates:
        sec["geo_allow"] = geo_allow[:100]
    if "geo_deny" in updates:
        sec["geo_deny"] = geo_deny[:100]
    if "ip_allow" in updates:
        sec["ip_allow"] = ip_allow[:200]
    if "ip_deny" in updates:
        sec["ip_deny"] = ip_deny[:200]
    if "rate_limit" in updates:
        sec["rate_limit"] = rate
    if "rate_burst" in updates:
        sec["rate_burst"] = burst
    if "block_bots" in updates:
        sec["block_bots"] = bool(updates["block_bots"])
    if "waf" in updates:
        sec["waf"] = bool(updates["waf"])
    if "ua_categories" in updates:
        sec["ua_categories"] = ua_categories
        sec["ua_rules"] = ua_rules
        sec["block_empty_ua"] = block_empty_ua
    if "ref_block" in updates:
        sec["ref_block"] = ref_block
        sec["ref_allow"] = ref_allow
        sec["block_empty_ref"] = block_empty_ref
    okc, errc = security.apply_security(site)
    if not okc:
        return err("фильтры не применены: %s" % errc, 500)
    # причины блокировок в статистике зависят от правил — сбрасываем
    # накопленный агрегат, чтобы следующий отчёт пересчитался
    try:
        CTX.store.data.setdefault("stats", {}).pop(site.get("domain"), None)
    except Exception:  # noqa: BLE001
        pass
    return done("фильтры доступа %s обновлены" % site["domain"])


@get("/api/site/:sid/security")
def get_security(handler, qs, sid):
    site = CTX.store.find_site(sid)
    if not site:
        return err("сайт не найден", 404)
    from ..state import default_security
    sec = site.setdefault("security", default_security())
    return ok(security=sec, countries=config.COUNTRIES,
              bot_categories={cid: {"name": cat[1], "desc": cat[2]}
                              for cid, cat in config.BOT_CATEGORIES.items()},
              geo_available=security.geo_module_available())


# -- резервные копии конкретного сайта --------------------------------------
def _db_key(rec):
    if not rec:
        return ""
    return "%s:%s" % (rec.get("engine") or "mysql", rec.get("name") or "")


def _site_db_key(site, dbs):
    did = site.get("db_id") or 0
    if not did:
        return ""
    rec = next((d for d in dbs if d.get("id") == did), None)
    return _db_key(rec) if rec else ""


@get("/api/site/:sid/backup")
def site_backup_get(handler, qs, sid):
    site = CTX.store.find_site(sid)
    if not site:
        return err("сайт не найден", 404)
    from ..state import default_site_backup
    from ..core import db as db_mod
    cfg = site.setdefault("backup", default_site_backup())
    st_dbs = CTX.store.data.get("dbs")
    if not isinstance(st_dbs, list):
        st_dbs = []
    linked = next((d for d in st_dbs
                   if d.get("id") == (site.get("db_id") or 0)), None)
    db_key = _db_key(linked)
    actual = db_mod.list_dbs("mysql") + db_mod.list_dbs("pg")
    actual_keys = set()
    dbs = []
    for d in actual:
        eng = (d.get("engine") or "mysql").lower()
        nm = d.get("name") or ""
        key = "%s:%s" % (eng, nm)
        if not nm or key in actual_keys:
            continue
        actual_keys.add(key)
        rec = next((x for x in st_dbs if x.get("name") == nm and
                    (x.get("engine") or "mysql") == eng), None)
        owner = next((s for s in CTX.store.data.get("sites", [])
                      if s.get("id") != sid and
                      _site_db_key(s, st_dbs) == key), None)
        dbs.append({"key": key,
                    "id": rec.get("id") if rec else 0,
                    "name": nm, "engine": eng,
                    "owner": owner.get("domain", "") if owner else ""})
    if db_key and db_key not in actual_keys and linked:
        dbs.insert(0, {"key": db_key, "id": linked.get("id") or 0,
                       "name": linked.get("name") or db_key.split(":", 1)[-1],
                       "engine": linked.get("engine") or "mysql",
                       "owner": "", "missing": True})
    return ok(backup=cfg, remote=backup_mod.remote_settings(),
              backups=backup_mod.history(sites=[site["domain"]]),
              db_id=site.get("db_id") or 0, db_key=db_key, dbs=dbs)


@post("/api/site/:sid/backup/save")
def site_backup_save(handler, body, sid):
    site = CTX.store.find_site(sid)
    if not site:
        return err("сайт не найден", 404)
    upd = body.get("backup") or {}
    if not isinstance(upd, dict):
        return err("некорректные настройки бэкапа")
    from ..core import services as svc_mod
    from ..core import db as db_mod
    cron = str(upd.get("cron") or "0 3 * * *").strip()
    if not svc_mod.valid_cron_expr(cron):
        return err("некорректное расписание бэкапа")
    try:
        keep = int(upd.get("keep") or 7)
    except (TypeError, ValueError):
        return err("количество копий должно быть числом")
    if not 1 <= keep <= 100:
        return err("количество копий: от 1 до 100")
    remote = str(upd.get("remote") or "inherit")
    if remote not in ("inherit", "local", "remote"):
        return err("хранение: inherit, local или remote")
    st_dbs = CTX.store.data.get("dbs")
    if not isinstance(st_dbs, list):
        st_dbs = []
        CTX.store.data["dbs"] = st_dbs
    new_db_id = site.get("db_id") or 0
    raw_key = body.get("db_key")
    if raw_key is not None:
        key = str(raw_key or "").strip().lower()
        if not key:
            new_db_id = 0
        else:
            eng, _, nm = key.partition(":")
            if not nm:
                eng, nm = "mysql", eng
            if eng not in ("mysql", "pg") or not db_mod.valid_name(nm, eng):
                return err("некорректная база данных")
            actual = {"%s:%s" % ((d.get("engine") or "mysql").lower(),
                                 d.get("name") or "")
                      for d in (db_mod.list_dbs("mysql") +
                                db_mod.list_dbs("pg"))}
            if key not in actual:
                return err("база %s не найдена" % nm, 404)
            rec = next((d for d in st_dbs if d.get("name") == nm and
                        (d.get("engine") or "mysql").lower() == eng), None)
            if rec is None:
                ids = [int(d.get("id") or 0) for d in st_dbs]
                rec = {"id": max(ids + [0]) + 1, "name": nm,
                       "engine": eng, "user": "", "size_bytes": 0,
                       "tables": 0}
                st_dbs.append(rec)
            owner = next((s for s in CTX.store.data.get("sites", [])
                          if s.get("id") != sid and
                          _site_db_key(s, st_dbs) == key), None)
            if owner:
                return err("база уже привязана к сайту %s"
                           % owner.get("domain", ""), 409)
            new_db_id = int(rec.get("id") or 0)
    old = {"backup": dict(site.get("backup") or {}),
           "db_id": site.get("db_id") or 0}
    site["db_id"] = new_db_id
    site["backup"] = {
        "enabled": bool(upd.get("enabled")), "cron": cron,
        "keep": keep, "remote": remote,
        "with_db": bool(upd.get("with_db", True)) and new_db_id != 0,
    }
    okc, cerr = svc_mod.cron_write_system(
        svc_mod._cron_system_jobs(CTX.store.data))
    if not okc:
        site["backup"] = old["backup"]
        site["db_id"] = old["db_id"]
        svc_mod.cron_write_system(
            svc_mod._cron_system_jobs(CTX.store.data))
        return err("не удалось записать crontab: %s" % cerr, 500)
    return done("настройки бэкапа сайта сохранены")


@get("/api/countries")
def countries(handler, qs):
    return ok(countries=config.COUNTRIES)


# -- DNS-диагностика домена --------------------------------------------------

def _dig(name, rtype):
    """DNS через публичные резолверы, а не systemd-resolved.

    systemd-resolved отдаёт записи из /etc/hosts (там домен сервера
    часто привязан к 127.0.1.1), из-за чего проверка DNS ложно падала.
    """
    from ..context import run as _run, have as _have
    import ipaddress as _ip
    if _have("dig"):
        for server in ("1.1.1.1", "8.8.8.8"):
            code, out, _ = _run(
                ["dig", "+short", "+time=3", "+tries=1",
                 "@" + server, name, rtype], timeout=15)
            if code != 0:
                continue
            vals = [x.strip() for x in (out or "").splitlines() if x.strip()]
            if vals:
                return vals
        # последняя попытка — системный DNS, но без loopback/private
        code, out, _ = _run(["dig", "+short", name, rtype], timeout=15)
        vals = [x.strip() for x in (out or "").splitlines() if x.strip()]
        if rtype == "A":
            good = []
            for v in vals:
                try:
                    if _ip.ip_address(v).is_global:
                        good.append(v)
                except ValueError:
                    pass
            return good
        return vals
    if rtype == "A":
        code, out, _ = _run(["getent", "ahosts", name], timeout=15)
        good = []
        for line in (out or "").splitlines():
            parts = line.split()
            if not parts or ":" in parts[0]:
                continue
            try:
                if _ip.ip_address(parts[0]).is_global:
                    good.append(parts[0])
            except ValueError:
                pass
        return sorted(set(good))
    return []


def _a_ok(site, ips, server_ips):
    """A-запись ведёт на этот сервер или на Cloudflare-прокси."""
    if any(ip in server_ips for ip in ips if ":" not in ip):
        return True, "server"
    if site.get("cdn") == "cloudflare" and any(
            cdn_mod.is_cloudflare_ip(ip) for ip in ips):
        return True, "cloudflare"
    return False, ""


@get("/api/site/:sid/dns_full")
def site_dns_full(handler, qs, sid):
    """Полная диагностика DNS: A/AAAA/MX/NS/TXT/SPF — «что есть» рядом
    с «что должно быть»."""
    site = CTX.store.find_site(sid)
    if not site:
        return err("сайт не найден", 404)
    domain = site["domain"]
    if CTX.demo:
        return ok(demo=True, domain=domain, server_ips=["203.0.113.10"],
                  a={"current": ["203.0.113.10"], "ok": True},
                  aaaa={"current": []},
                  www={"current": ["203.0.113.10"], "ok": True},
                  mx={"current": ["10 mail.example.ru."]},
                  ns={"current": ["ns1.example.ru."]},
                  spf={"current": ["v=spf1 a mx -all"],
                       "ok": True,
                       "recommended": "v=spf1 a mx -all"})
    from ..context import run as _run
    code, out, _ = _run(["hostname", "-I"], timeout=10)
    server_ips = [x for x in (out or "").split() if ":" not in x]
    a = _dig(domain, "A")
    aaaa = _dig(domain, "AAAA")
    www = _dig("www." + domain, "A")
    mx = _dig(domain, "MX")
    ns = _dig(domain, "NS")
    txt = _dig(domain, "TXT")
    spf = [t for t in txt if t.lower().startswith("v=spf1")]
    a_match, a_via = _a_ok(site, a, server_ips)
    www_ok, www_via = _a_ok(site, www, server_ips) if www else (False, "")
    recommended_spf = "v=spf1 a mx -all"
    return ok(domain=domain, server_ips=server_ips,
              a={"current": a, "ok": a_match, "via": a_via},
              aaaa={"current": aaaa},
              www={"current": www, "ok": www_ok, "via": www_via},
              mx={"current": mx}, ns={"current": ns},
              spf={"current": spf, "ok": bool(spf),
                   "recommended": recommended_spf})


# -- подбор лимитов FPM ------------------------------------------------------

@get("/api/site/:sid/fpm_reco")
def site_fpm_reco(handler, qs, sid):
    """Рекомендация pm.max_children: свободная RAM × 25% ÷ средний вес
    воркера (реальный, из site_load)."""
    site = CTX.store.find_site(sid)
    if not site:
        return err("сайт не найден", 404)
    if CTX.demo:
        return ok(demo=True, avail_mb=812, avg_mb=38,
                  max_children=20, start_servers=5, min_spare=3,
                  max_spare=9,
                  note="демо-расчёт: свободная RAM 812 МБ × 25% ÷ "
                       "средний воркер 38 МБ")
    try:
        info = {}
        with open("/proc/meminfo") as f:
            for line in f:
                k, v = line.split(":", 1)
                info[k] = int(v.strip().split()[0]) * 1024
        avail_mb = info.get("MemAvailable", 0) // (1024 * 1024)
    except (OSError, ValueError):
        avail_mb = 0
    load = stats.site_load(site)
    workers = load.get("php") or []
    avg_mb = (round(sum(w["mem_mb"] for w in workers) / len(workers), 1)
              if workers else 0.0)
    if avg_mb < 16:
        avg_mb = 40.0  # типичный воркер WordPress-типа до «прогрева»
    budget = max(avail_mb * 0.25, 96)
    max_children = max(2, int(budget // avg_mb))
    return ok(avail_mb=avail_mb, avg_mb=avg_mb,
              max_children=max_children,
              start_servers=max(2, max_children // 4),
              min_spare=max(1, max_children // 10),
              max_spare=max(3, max_children // 10 * 2),
              note="свободная RAM %d МБ × 25%% ÷ средний воркер %s МБ "
                   "(замер живых процессов пула)" % (avail_mb, avg_mb))


# -- очистка журналов сайта --------------------------------------------------

@post("/api/site/:sid/logs_clear")
def site_logs_clear(handler, body, sid):
    site = CTX.store.find_site(sid)
    if not site:
        return err("сайт не найден", 404)
    kind = body.get("kind") or "access"
    if kind not in ("access", "error"):
        return err("некорректный тип журнала")
    if CTX.demo:
        return done("демо: журнал очищен")
    lp = templates.site_log_paths(site)
    path = lp[kind]
    try:
        with open(path, "w", encoding="utf-8"):
            pass
    except OSError as e:
        return err("не удалось очистить: %s" % e, 500)
    return done("журнал %s сайта %s очищен" % (kind, site["domain"]))
