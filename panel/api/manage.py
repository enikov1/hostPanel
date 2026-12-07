# -*- coding: utf-8 -*-
"""API: бэкапы, базы данных, cron, брандмауэр, файловый менеджер."""
import copy
import json
import os
import re
import urllib.parse

from .. import config, utils
from ..context import CTX, STATE_LOCK, fm_allowed, run, site_docroot_abs
from ..core import backup
from ..core import notify as notify_mod, db as db_mod, services, files as files_mod
from .router import get, post, ok, err, done


# ------------------------------------------------------------- бэкапы ---
@get("/api/backups")
def backups_list(handler, qs):
    return ok(backups=CTX.store.data.get("backups", []))


@post("/api/backups/create")
def backups_create(handler, body):
    site_ids = body.get("site_ids")
    if site_ids is not None:
        if not isinstance(site_ids, list):
            return err("site_ids должен быть списком")
        try:
            site_ids = [int(x) for x in site_ids]
        except (TypeError, ValueError):
            return err("некорректный site_ids")
    db_names = body.get("db_names")
    if db_names is not None:
        if not isinstance(db_names, list):
            return err("db_names должен быть списком")
        db_names = [str(x) for x in db_names if str(x).strip()]
    with_db = body.get("with_db")
    include_mail = bool(body.get("include_mail"))
    use_remote = body.get("use_remote")
    keep = body.get("keep")
    kind, scope = "full", ""
    cfg = {}
    if site_ids:
        kind, scope = "site", ", ".join(str(x) for x in site_ids)
        site = CTX.store.find_site(site_ids[0]) if len(site_ids) == 1 \
            else None
        if site:
            cfg = site.get("backup") or {}
            scope = site.get("domain", scope)
    elif db_names:
        kind, scope = "db", ", ".join(db_names)
        if len(db_names) == 1:
            eng, _, nm = db_names[0].partition(":")
            if not nm:
                eng, nm = "mysql", eng
            cfg = backup.db_backup_cfg(eng, nm)
    if with_db is None:
        with_db = cfg.get("with_db", True) if kind == "site" else True
    if use_remote is None and cfg:
        use_remote = cfg.get("remote")
    if use_remote == "inherit":
        use_remote = None
    if keep is None and cfg:
        keep = cfg.get("keep")
    okc, message = backup.start_create(
        site_ids=site_ids, db_names=db_names, with_db=bool(with_db),
        include_mail=include_mail, use_remote=use_remote, keep=keep,
        kind=kind, scope=scope)
    if not okc:
        return err(message, 409)
    # не вызываем done(): фоновая задача сама сохранит state и метаданные;
    # иначе два save конкурируют за state.json (на Windows это заметно)
    try:
        CTX.store.log_action(message)
    except Exception:  # noqa: BLE001
        pass
    return ok(message=message, task=backup.task_status())


@get("/api/backups/task")
def backups_task(handler, qs):
    return ok(task=backup.task_status())


@post("/api/backups/restore")
def backups_restore(handler, body):
    okc, msg = backup.restore(body.get("id"), body.get("domains"))
    if okc:
        return done(msg)
    # отсутствие архива — ошибка ввода, а не сбой сервера
    return err(msg, 404 if "не найден" in str(msg) else 500)


@get("/api/backups/encryption")
def backups_encryption_get(handler, qs):
    return ok(enabled=backup.encryption_enabled(),
              key_exists=os.path.isfile(backup.key_path()))


@post("/api/backups/encryption")
def backups_encryption_save(handler, body):
    enabled = bool(body.get("enabled"))
    if enabled:
        try:
            backup.ensure_key()
        except OSError as e:
            return err("не удалось создать ключ: %s" % e)
    CTX.store.data.setdefault("settings", {})["backup_encrypt"] = enabled
    CTX.store.save()
    return done("шифрование резервных копий %s"
                % ("включено" if enabled else "выключено"))


@post("/api/backups/verify")
def backups_verify(handler, body):
    okc, msg = backup.verify(str(body.get("id") or ""))
    if not okc:
        return err(msg, 404 if "не найден" in msg else 409)
    return done(msg)


@post("/api/backups/delete")
def backups_delete(handler, body):
    okc, msg = backup.delete(body.get("id"))
    if not okc:
        return err(msg, 404)
    return done("копия удалена")


@get("/api/backups/remote")
def backups_remote_get(handler, qs):
    return ok(**backup.remote_settings())


@post("/api/backups/remote/save")
def backups_remote_save(handler, body):
    okc, msg = backup.save_remote(body)
    if not okc:
        return err(msg, 400)
    return done(msg)


@post("/api/backups/remote/test")
def backups_remote_test(handler, body):
    okc, msg = backup.remote_test(body)
    if not okc:
        return err(msg, 400)
    return ok(message=msg)


# ------------------------------------------------------------------ БД ---
@get("/api/db")
def db_list(handler, qs):
    # обе СУБД одним списком: у каждой записи поле engine, UI фильтрует
    dbs = db_mod.list_dbs("mysql") + db_mod.list_dbs("pg")
    for d in dbs:
        d["backup"] = backup.db_backup_cfg(d.get("engine", "mysql"),
                                           d.get("name", ""))
    return ok(dbs=dbs, engines=db_mod.engines(),
              charsets=db_mod.charsets("mysql"),
              mysql_available=db_mod.available())


@post("/api/db/create")
def db_create(handler, body):
    name = str(body.get("name") or "").lower()
    user = str(body.get("user") or "").lower()
    engine = str(body.get("engine") or "mysql")
    if not db_mod.engine_ok(engine):
        return err("СУБД %s не установлена" %
                   db_mod.engine_name(engine), 400)
    if not db_mod.valid_name(name, engine) or \
            not db_mod.valid_name(user, engine):
        return err("имя базы и пользователя: латиница, цифры, _, "
                   "до 63 симв.")
    okc, errs = db_mod.create(name, user, body.get("password") or
                              utils.gen_password(), engine,
                              charset=str(body.get("charset") or ""))
    if okc:
        return done("база %s создана (%s)"
                    % (name, db_mod.engine_name(engine)))
    return err(errs, 500)


@get("/api/db/info")
def db_info(handler, qs):
    name = (qs.get("name", [""])[0] or "").lower()
    engine = (qs.get("engine", ["mysql"])[0] or "mysql")
    if not db_mod.valid_name(name, engine):
        return err("некорректное имя базы")
    data, e = db_mod.info(name, engine)
    if e:
        return err(e, 500)
    return ok(info=data)


@get("/api/db/tables")
def db_tables(handler, qs):
    name = (qs.get("name", [""])[0] or "").lower()
    engine = (qs.get("engine", ["mysql"])[0] or "mysql")
    if not db_mod.valid_name(name, engine):
        return err("некорректное имя базы")
    return ok(tables=db_mod.tables(name, engine))


@post("/api/db/clear")
def db_clear(handler, body):
    """Удаляет все таблицы базы, сама база остаётся."""
    name = str(body.get("name") or "").lower()
    engine = str(body.get("engine") or "mysql")
    if not db_mod.valid_name(name, engine):
        return err("некорректное имя базы")
    okc, msg = db_mod.clear(name, engine)
    if okc:
        return done(msg)
    return err(msg, 500)


@post("/api/db/maintenance")
def db_maintenance(handler, body):
    """Оптимизация/анализ/проверка/починка таблиц."""
    name = str(body.get("name") or "").lower()
    engine = str(body.get("engine") or "mysql")
    action = str(body.get("action") or "")
    if not db_mod.valid_name(name, engine):
        return err("некорректное имя базы")
    okc, msg = db_mod.maintenance(name, action, engine)
    if okc:
        return done(msg)
    return err(msg, 500)


@post("/api/db/charset")
def db_charset(handler, body):
    """Смена кодировки/коллации базы (MySQL/MariaDB)."""
    name = str(body.get("name") or "").lower()
    engine = str(body.get("engine") or "mysql")
    preset = str(body.get("charset") or "")
    if not db_mod.valid_name(name, engine):
        return err("некорректное имя базы")
    okc, msg = db_mod.set_charset(name, preset, engine)
    if okc:
        return done(msg)
    return err(msg, 400 if "неизвестная кодировка" in str(msg) else 500)


@post("/api/db/delete")
def db_delete(handler, body):
    name = str(body.get("name") or "").lower()
    engine = str(body.get("engine") or "mysql")
    if not db_mod.valid_name(name, engine):
        return err("некорректное имя базы")
    okc, msg = db_mod.delete(name, engine)
    if okc:
        # снимаем расписание/настройки бэкапа удалённой базы
        try:
            with STATE_LOCK:
                CTX.store.data.setdefault("settings", {}).setdefault(
                    "db_backups", {}).pop("%s:%s" % (engine, name), None)
                CTX.store.save()
            services.cron_write_system(
                services._cron_system_jobs(CTX.store.data))
        except Exception:  # noqa: BLE001
            pass
        return done("база %s удалена" % name)
    return err(msg, 500)


@get("/api/db/backup")
def db_backup_get(handler, qs):
    """Настройки бэкапов конкретной базы + история."""
    name = (qs.get("name", [""])[0] or "").lower()
    engine = (qs.get("engine", ["mysql"])[0] or "mysql")
    if not name:
        from ..state import default_db_backup
        return ok(backup=default_db_backup(),
                  remote=backup.remote_settings(), backups=[])
    if not db_mod.valid_name(name, engine):
        return err("некорректное имя базы")
    if name not in {d["name"] for d in db_mod.list_dbs(engine)}:
        return err("база не найдена", 404)
    key = "%s:%s" % (engine, name)
    return ok(backup=backup.db_backup_cfg(engine, name),
              remote=backup.remote_settings(),
              backups=backup.history(dbs=[key]))


@post("/api/db/backup/save")
def db_backup_save(handler, body):
    """Расписание/хранение бэкапов базы."""
    name = str(body.get("name") or "").lower()
    engine = str(body.get("engine") or "mysql")
    if not db_mod.valid_name(name, engine):
        return err("некорректное имя базы")
    if name not in {d["name"] for d in db_mod.list_dbs(engine)}:
        return err("база не найдена", 404)
    upd = body.get("backup") or {}
    if not isinstance(upd, dict):
        return err("некорректные настройки бэкапа")
    cron = str(upd.get("cron") or "0 3 * * *").strip()
    if not services.valid_cron_expr(cron):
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
    old = backup.db_backup_cfg(engine, name)
    cfg = backup.save_db_backup_cfg(engine, name, {
        "enabled": bool(upd.get("enabled")), "cron": cron,
        "keep": keep, "remote": remote})
    okc, cerr = services.cron_write_system(
        services._cron_system_jobs(CTX.store.data))
    if not okc:
        backup.save_db_backup_cfg(engine, name, old)
        services.cron_write_system(
            services._cron_system_jobs(CTX.store.data))
        return err("не удалось записать crontab: %s" % cerr, 500)
    return done("настройки бэкапа базы сохранены")


@get("/api/db/users")
def db_users(handler, qs):
    name = (qs.get("name", [""])[0] or "").lower()
    engine = (qs.get("engine", ["mysql"])[0] or "mysql")
    if not db_mod.valid_name(name, engine):
        return err("некорректное имя базы")
    return ok(users=db_mod.users(name, engine))


@get("/api/db/users_full")
def db_users_full(handler, qs):
    name = (qs.get("name", [""])[0] or "").lower()
    engine = (qs.get("engine", ["mysql"])[0] or "mysql")
    if not db_mod.valid_name(name, engine):
        return err("некорректное имя базы")
    return ok(users=db_mod.db_users_detail(name, engine),
              priv_labels=db_mod.PRIV_LABELS)


@post("/api/db/users/create")
def db_user_create(handler, body):
    name = str(body.get("name") or "").lower()
    user = str(body.get("user") or "").lower()
    engine = str(body.get("engine") or "mysql")
    okc, msg = db_mod.create_db_user(
        name, user, str(body.get("password") or ""), engine,
        str(body.get("host") or "localhost"),
        str(body.get("privs") or "all"))
    if not okc:
        return err(msg, 400)
    return done(msg)


@post("/api/db/users/privs")
def db_user_privs(handler, body):
    name = str(body.get("name") or "").lower()
    user = str(body.get("user") or "").lower()
    engine = str(body.get("engine") or "mysql")
    okc, msg = db_mod.set_db_user_privs(
        name, user, engine, str(body.get("host") or "localhost"),
        str(body.get("privs") or "all"))
    if not okc:
        return err(msg, 400)
    return done("права пользователя %s обновлены" % user)


@post("/api/db/users/drop")
def db_user_drop(handler, body):
    name = str(body.get("name") or "").lower()
    user = str(body.get("user") or "").lower()
    engine = str(body.get("engine") or "mysql")
    okc, msg = db_mod.drop_db_user(
        name, user, engine, str(body.get("host") or "localhost"))
    if not okc:
        return err(msg, 400)
    return done("пользователь %s удалён" % user)


@post("/api/db/pass")
def db_pass(handler, body):
    """Смена пароля пользователя базы данных."""
    name = str(body.get("name") or "").lower()
    user = str(body.get("user") or "").lower()
    engine = str(body.get("engine") or "mysql")
    okc, errs = db_mod.change_password(name, user,
                                       body.get("password") or "", engine)
    if okc:
        return done("пароль пользователя %s изменён" % user)
    return err(errs, 400)


def db_export_file(qs):
    """Готовит временный файл дампа; вызывается из server (do_GET).

    Возвращает (path, filename, error, code)."""
    import datetime
    import tempfile
    name = (qs.get("name", [""])[0] or "").lower()
    engine = (qs.get("engine", ["mysql"])[0] or "mysql")
    if not db_mod.valid_name(name, engine):
        return None, None, "некорректное имя базы", 400
    if not db_mod.engine_ok(engine):
        return None, None, ("СУБД %s не установлена"
                            % db_mod.engine_name(engine)), 400
    okc, data = db_mod.dump(name, engine)
    if not okc:
        return None, None, ("дамп не создан: %s" % (data or
                            "ошибка mysqldump/pg_dump"))[:400], 500
    fd, path = tempfile.mkstemp(prefix="hp-export-", suffix=".sql")
    with os.fdopen(fd, "wb") as f:
        f.write(data.encode("utf-8", "replace"))
    fname = "%s_%s.sql" % (name,
                           datetime.datetime.now().strftime("%Y%m%d-%H%M"))
    return path, fname, "", 0


@post("/api/db/import")
def db_import(handler, body):
    """Импорт SQL-дампа в базу (multipart: name, engine, file).

    Тело читается из handler напрямую (как в /api/files/upload)."""
    if getattr(handler, "_oversized", False):
        return err("файл слишком большой", 413)
    ctype = handler.headers.get("Content-Type", "")
    parts = utils.parse_multipart(handler.read_body(), ctype)
    name, engine, data, fname = "", "mysql", None, ""
    for part in parts:
        if part["name"] == "name":
            name = part["data"].decode("utf-8", "replace").strip().lower()
        elif part["name"] == "engine":
            engine = (part["data"].decode("utf-8", "replace").strip()
                      or "mysql")
        elif part["name"] == "file" and part["filename"]:
            data, fname = part["data"], part["filename"]
    if data is None:
        return err("файл не найден в запросе", 400)
    if len(data) > config.MAX_UPLOAD_BODY:
        return err("файл больше 200 МБ", 400)
    if not db_mod.engine_ok(engine):
        return err("СУБД %s не установлена" % db_mod.engine_name(engine),
                   400)
    if not db_mod.valid_name(name, engine):
        return err("некорректное имя базы", 400)
    okc, msg = db_mod.import_dump(name, data, fname, engine)
    if okc:
        return done(msg)
    return err(msg, 500)


@post("/api/cron/run")
def cron_run(handler, body):
    """Разовый запуск задачи планировщика — «проверить, что работает»."""
    import time as _time
    try:
        idx = int(body.get("index", -1))
    except (TypeError, ValueError):
        return err("некорректный номер задачи")
    jobs = CTX.store.data.get("cron", [])
    if not (0 <= idx < len(jobs)):
        return err("задача не найдена")
    cmd = str(jobs[idx].get("command") or "").strip()
    if not cmd:
        return err("у задачи нет команды")
    CTX.store.log_action("Ручной запуск задачи cron: %s" % cmd)
    # cron выполняет команду через /bin/sh — так же и здесь: работают
    # перенаправления, конвейеры и &&, как в настоящем расписании
    t0 = _time.time()
    code, out, errtxt = run(["/bin/sh", "-c", cmd], timeout=120)
    took = max(1, int((_time.time() - t0) * 1000))
    tail = ((out or "") + ("\n" + errtxt if errtxt else "")).strip()
    _append_manual_log(cmd, code, tail, took)
    return ok(code=code, output=tail[-2000:])


def _append_manual_log(cmd, code, tail, took_ms):
    """Ручной запуск пишется в журнал задачи — как настоящий запуск."""
    import datetime
    try:
        from ..core import services
        path = services.cron_log_slot(cmd)
        if not path:
            return
        os.makedirs(os.path.dirname(path), exist_ok=True)
        stamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with open(path, "a", encoding="utf-8") as f:
            f.write("=== %s запускаю: %s (вручную)\n" % (stamp, cmd))
            if tail:
                f.write("\n".join(tail.splitlines()[-25:]) + "\n")
            f.write("[код завершения: %d, время: %d мс]\n" % (code, took_ms))
    except OSError:
        pass


@get("/api/cron/log")
def cron_log(handler, qs):
    """Журнал запусков задачи (последние 60 строк)."""
    command = qs.get("command", [""])[0]
    if not command:
        return err("не указана команда")
    from ..core import services
    return ok(lines=services.cron_read_log(command))


@post("/api/db/query")
def db_query(handler, body):
    """SQL-консоль: произвольный запрос к выбранной базе."""
    name = str(body.get("db") or "").lower()
    sql = str(body.get("sql") or "")
    engine = str(body.get("engine") or "mysql")
    if len(sql) > 200_000:
        return err("запрос слишком длинный (>200 КБ)")
    okc, columns, rows, info = db_mod.query(name, sql, engine)
    if not okc:
        return err(info, 400)
    return ok(columns=columns, rows=rows, info=info)


# --------------------------------------------------------------- cron ---
@get("/api/cron")
def cron_list(handler, qs):
    st = CTX.store.data
    return ok(jobs=st.get("cron", []),
              system_jobs=services.cron_read_system(),
              auto=st["settings"].get("auto_backup_enabled", False),
              auto_cron=st["settings"].get("auto_backup_cron", ""),
              ssl_auto=st["settings"].get("ssl_autorenew_enabled", True),
              ssl_auto_cron=st["settings"].get("ssl_renew_cron",
                                               "30 3,15 * * *"))


@post("/api/cron/save")
def cron_save(handler, body):
    st = CTX.store.data
    jobs = body.get("jobs", [])
    if not isinstance(jobs, list):
        return err("некорректный список задач")
    for j in jobs:
        if not isinstance(j, dict):
            return err("некорректная задача")
        if not services.valid_cron_expr(j.get("expr") or ""):
            return err("некорректное расписание: %s" % j.get("expr"))
        cmd = str(j.get("command") or "")
        if not cmd or len(cmd) > 500 or "\n" in cmd or "\r" in cmd:
            return err("некорректная команда")
    auto_expr = ssl_expr = None
    if body.get("auto") is not None:
        auto_expr = body.get("auto_cron") or "0 3 * * *"
        if not services.valid_cron_expr(auto_expr):
            return err("некорректное расписание автобэкапа: %s" % auto_expr)
    if body.get("ssl_auto") is not None:
        ssl_expr = body.get("ssl_auto_cron") or "30 3,15 * * *"
        if not services.valid_cron_expr(ssl_expr):
            return err("некорректное расписание автопродления SSL: %s"
                       % ssl_expr)
    sset = st["settings"]
    old = {
        "cron": copy.deepcopy(st.get("cron", [])),
        "auto_backup_enabled": sset.get("auto_backup_enabled"),
        "auto_backup_cron": sset.get("auto_backup_cron"),
        "ssl_autorenew_enabled": sset.get("ssl_autorenew_enabled"),
        "ssl_renew_cron": sset.get("ssl_renew_cron"),
    }
    st["cron"] = jobs
    if auto_expr is not None:
        sset["auto_backup_enabled"] = bool(body["auto"])
        sset["auto_backup_cron"] = auto_expr
    if ssl_expr is not None:
        sset["ssl_autorenew_enabled"] = bool(body["ssl_auto"])
        sset["ssl_renew_cron"] = ssl_expr
    # в crontab пишем ВСЕ служебные задачи (пользовательские + автобэкап +
    # автопродление SSL) — единый источник: services._cron_system_jobs
    okc, cerr = services.cron_write_system(
        services._cron_system_jobs(st))
    if not okc:
        # не оставляем state с «сохранённым» планировщиком, которого нет
        st["cron"] = old["cron"]
        for k in ("auto_backup_enabled", "auto_backup_cron",
                  "ssl_autorenew_enabled", "ssl_renew_cron"):
            sset[k] = old[k]
        return err("не удалось записать crontab: %s" % cerr, 500)
    return done("планировщик сохранён")


# --------------------------------------------------------- брандмауэр ---
@get("/api/firewall")
def firewall(handler, qs):
    return ok(**services.firewall_status())


@post("/api/firewall/add")
def firewall_add(handler, body):
    okc, errs = services.firewall_add(
        body.get("port"), body.get("action", "allow"),
        str(body.get("proto", "tcp") or "tcp"),
        body.get("comment", ""), body.get("source", ""),
        body.get("direction", "in"))
    if okc:
        return done("правило добавлено")
    # некорректный порт/адрес — ошибка ввода, а не сбой сервера
    return err(errs, 400 if "некорректн" in str(errs).lower() else 500)


@post("/api/firewall/update")
def firewall_update(handler, body):
    okc, msg = services.firewall_update(
        body.get("number"), body.get("port"),
        body.get("action", "allow"),
        str(body.get("proto", "tcp") or "tcp"),
        body.get("comment", ""), body.get("source", ""),
        body.get("direction", "in"))
    if okc:
        return done(msg)
    return err(msg, 400)


@post("/api/firewall/delete")
def firewall_delete(handler, body):
    okc, msg = services.firewall_delete(body.get("number"))
    if okc:
        return done(msg)
    return err(msg, 400)


# ---------------------------------------------------------------- файлы ---
@get("/api/files")
def files_list(handler, qs):
    path = qs.get("path", [""])[0] or (
        os.path.join(CTX.home, "demo_www") if CTX.demo else CTX.www_root)
    if not fm_allowed(path):
        return err("путь недоступен", 403)
    data, e = files_mod.list_dir(path)
    if e:
        return err(e, 400)
    return ok(**data)


@get("/api/files/read")
def files_read(handler, qs):
    path = qs.get("path", [""])[0]
    if not fm_allowed(path):
        return err("путь недоступен", 403)
    text, e = files_mod.read(path)
    if e:
        return err(e, 400)
    return ok(content=text)


@post("/api/files/mkdir")
def files_mkdir(handler, body):
    path = body.get("path", "")
    if not isinstance(path, str) or not path:
        return err("путь не указан")
    if not fm_allowed(os.path.join(path, "x")):
        return err("путь недоступен", 403)
    okc, e = files_mod.mkdir(path)
    if okc:
        return done("папка создана")
    return err(e, 500)


@post("/api/files/save")
def files_save(handler, body):
    path = body.get("path", "")
    content = body.get("content", "")
    if not isinstance(path, str) or not path:
        return err("путь не указан")
    if not isinstance(content, str):
        return err("содержимое должно быть строкой")
    if not fm_allowed(path):
        return err("путь недоступен", 403)
    okc, e = files_mod.save(path, content)
    if okc:
        return done("файл сохранён")
    return err(e, 500)


@post("/api/files/delete")
def files_delete(handler, body):
    paths = body.get("paths", [])
    if not isinstance(paths, list) or \
            not all(isinstance(p, str) for p in paths):
        return err("некорректный список путей")
    if len(paths) > 500:
        # UI удаляет пакетами; защита от гигантских запросов
        return err("слишком много путей за один раз: %d (максимум 500)"
                   % len(paths))
    errs = []
    for path in paths:
        if not fm_allowed(path):
            errs.append("%s: путь недоступен" % path)
            continue
        okc, e = files_mod.delete(path)
        if not okc:
            errs.append("%s: %s" % (path, e))
    if errs:
        return err("; ".join(errs[:5]), 400)
    return done("удалено объектов: %d" % len(paths))


@get("/api/files/exists")
def files_exists(handler, qs):
    """Проверка существования файла/папки (для шаблонов cron)."""
    path = (qs.get("path", [""])[0] or "").strip()
    if not path:
        return err("путь не указан")
    if not fm_allowed(path):
        return err("путь недоступен", 403)
    real = os.path.realpath(path)
    return ok(exists=os.path.exists(real), is_dir=os.path.isdir(real),
              path=real)


@post("/api/files/rename")
def files_rename(handler, body):
    path = body.get("path", "")
    new_name = body.get("new_name", "")
    if not isinstance(path, str) or not path:
        return err("путь не указан")
    if not isinstance(new_name, str) or not new_name:
        return err("некорректное новое имя")
    if not fm_allowed(path):
        return err("путь недоступен", 403)
    okc, res = files_mod.rename(path, new_name)
    if okc:
        return done("переименовано в %s" % res)
    return err(res, 400)


@post("/api/files/move")
def files_move(handler, body):
    """Перемещение объектов в папку (drag&drop, вырезать/вставить)."""
    paths = body.get("paths", [])
    dest_dir = body.get("dest", "")
    if not isinstance(paths, list) or \
            not all(isinstance(p, str) for p in paths) or \
            not isinstance(dest_dir, str) or not dest_dir or \
            not fm_allowed(dest_dir):
        return err("некорректный запрос")
    errs = []
    moved = 0
    for path in paths:
        if not fm_allowed(path):
            errs.append("%s: путь недоступен" % path)
            continue
        okc, e = files_mod.move(path, dest_dir)
        if okc:
            moved += 1
        else:
            errs.append("%s: %s" % (os.path.basename(path), e))
    if errs:
        return err("; ".join(errs[:5]), 400)
    return done("перемещено объектов: %d" % moved)


@post("/api/files/copy")
def files_copy(handler, body):
    """Копирование объектов в папку."""
    paths = body.get("paths", [])
    dest_dir = body.get("dest", "")
    if not isinstance(paths, list) or \
            not all(isinstance(p, str) for p in paths) or \
            not isinstance(dest_dir, str) or not dest_dir or \
            not fm_allowed(dest_dir):
        return err("некорректный запрос")
    errs = []
    copied = 0
    for path in paths:
        if not fm_allowed(path):
            errs.append("%s: путь недоступен" % path)
            continue
        okc, e = files_mod.copy(path, dest_dir)
        if okc:
            copied += 1
        else:
            errs.append("%s: %s" % (os.path.basename(path), e))
    if errs:
        return err("; ".join(errs[:5]), 400)
    return done("скопировано объектов: %d" % copied)


@post("/api/files/chmod")
def files_chmod(handler, body):
    path = body.get("path", "")
    if not isinstance(path, str) or not path:
        return err("путь не указан")
    if not fm_allowed(path):
        return err("путь недоступен", 403)
    octal = str(body.get("octal", "644"))
    if len(octal) > 4 or not all(c in "01234567" for c in octal):
        return err("некорректные права")
    okc, e = files_mod.chmod(path, octal)
    if okc:
        return done("права изменены")
    return err(e, 500)


@post("/api/files/extract")
def files_extract(handler, body):
    path = body.get("path", "")
    if not isinstance(path, str) or not path:
        return err("путь не указан")
    if not fm_allowed(path):
        return err("путь недоступен", 403)
    okc, res = files_mod.extract(path)
    if okc:
        return done("распаковано в %s" % res, {"dest": res})
    return err(res, 400)


@post("/api/files/zip")
def files_zip(handler, body):
    paths = body.get("paths", [])
    dest = body.get("dest", "archive.zip")
    if not isinstance(paths, list) or \
            not all(isinstance(p, str) for p in paths):
        return err("некорректный список путей")
    if not isinstance(dest, str) or not dest:
        return err("некорректный путь архива")
    for p in paths:
        if not fm_allowed(p):
            return err("путь недоступен: %s" % p, 403)
    if not fm_allowed(dest):
        return err("путь недоступен", 403)
    okc, res = files_mod.zip_paths(paths, dest)
    if okc:
        return done("архив создан: %s" % res, {"dest": res})
    return err(res, 400)


@post("/api/files/upload")
def files_upload(handler, body):
    if getattr(handler, "_oversized", False):
        return err("файл слишком большой", 413)
    ctype = handler.headers.get("Content-Type", "")
    parts = utils.parse_multipart(handler.read_body(), ctype)
    dest_dir = urllib.parse.parse_qs(
        urllib.parse.urlparse(handler.path).query).get("dest", [""])[0]
    if not dest_dir or not fm_allowed(dest_dir):
        return err("путь недоступен", 403)
    saved = 0
    for part in parts:
        if part["name"] != "file" or not part["filename"]:
            continue
        okc, e = files_mod.upload(dest_dir, part["filename"], part["data"])
        if okc:
            saved += 1
        else:
            return err("загрузка %s: %s" % (part["filename"], e), 500)
    if saved:
        return done("загружено файлов: %d" % saved)
    return err("файл не найден в запросе", 400)


# ------------------------------------------------- заглушка IP-адреса ---
@get("/api/default-site")
def default_site_get(handler, qs):
    """Содержимое заглушки для IP-адреса сервера (редактируется в панели)."""
    path = os.path.join(config.DEFAULT_SITE_DIR, "placeholder.html")
    if CTX.demo:
        return ok(content=config.DEFAULT_PLACEHOLDER_HTML, path=path,
                  demo=True)
    content = ""
    try:
        with open(path, encoding="utf-8") as f:
            content = f.read()
    except OSError:
        content = config.DEFAULT_PLACEHOLDER_HTML
    return ok(content=content, path=path)


@post("/api/default-site")
def default_site_save(handler, body):
    content = str(body.get("content") or "")
    if len(content) > 300_000:
        return err("страница слишком большая (>300 КБ)")
    if CTX.demo:
        return done("демо: заглушка сохранена (на диске ничего не менялось)")
    d = config.DEFAULT_SITE_DIR
    os.makedirs(d, exist_ok=True)
    path = os.path.join(d, "placeholder.html")
    tmp = path + ".hp-tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(content)
    os.replace(tmp, path)
    return done("заглушка для IP-адреса сохранена — перезагрузка nginx "
                "не нужна, страница статическая")


# ------------------------------------------------------------ настройки ---
@get("/api/settings")
def settings_get(handler, qs):
    st = CTX.store.data
    disk_total = sum(utils.dir_size(site_docroot_abs(s) if not CTX.demo
                                    else os.path.join(CTX.home, s["docroot"]))
                     for s in st["sites"])
    # Секреты не отдаём в браузер: только флаг «задан». Пустое поле при
    # сохранении означает «не менять» (см. settings_save).
    sset = copy.deepcopy(st["settings"])
    notify = sset.get("notify") or {}
    email = notify.get("email")
    if isinstance(email, dict):
        email["pass_set"] = bool(email.get("pass"))
        email["pass"] = ""
    tg = notify.get("tg")
    if isinstance(tg, dict):
        tg["token_set"] = bool(tg.get("token"))
        tg["token"] = ""
    br = sset.get("backup_remote")
    if isinstance(br, dict):
        br["pass_set"] = bool(br.get("pass"))
        br["pass"] = ""
        br["s3_secret_set"] = bool(br.get("s3_secret"))
        br["s3_secret"] = ""
    return ok(settings=sset, disk_total_sites=disk_total)


@get("/api/settings/export")
def settings_export(handler, qs):
    """Слепок настроек для переноса на другой сервер."""
    from ..core import migrate
    return ok(data=migrate.export_data())


@post("/api/settings/import")
def settings_import(handler, body):
    """Применение слепка настроек (создаёт отсутствующие сайты)."""
    from ..core import migrate
    data = body.get("data")
    okc, summary, report = migrate.import_data(data)
    if not okc:
        return err("; ".join(report), 400)
    CTX.store.log_action("Импорт настроек: %s" % summary)
    return ok(summary=summary, report=report)


@post("/api/settings/save")
def settings_save(handler, body):
    sset = CTX.store.data["settings"]
    # Валидируем и меняем копию: иначе {"theme":"light","panel_port":80}
    # отвечает 400, но theme уже изменён и сохранится следующим save().
    new = copy.deepcopy(sset)
    if "theme" in body and body["theme"] in ("dark", "light"):
        new["theme"] = body["theme"]
    if "backup_retention" in body:
        try:
            v = int(body["backup_retention"])
            if not (1 <= v <= 365):
                return err("хранение копий: 1–365")
            new["backup_retention"] = v
        except (TypeError, ValueError):
            return err("хранение копий должно быть числом")
    if "panel_port" in body:
        try:
            v = int(body["panel_port"])
            if not (1024 <= v <= 65535):
                return err("порт: 1024–65535")
            new["panel_port"] = v
        except (TypeError, ValueError):
            return err("порт должен быть числом")
    if "health_interval" in body:
        try:
            v = int(body["health_interval"])
            if not (15 <= v <= 3600):
                return err("интервал проверок: 15–3600 сек")
            new["health_interval"] = v
        except (TypeError, ValueError):
            return err("интервал проверок должен быть числом")
    if "fm_restricted" in body:
        new["fm_restricted"] = bool(body["fm_restricted"])
    if isinstance(body.get("password_policy"), dict):
        src = body["password_policy"]
        cur = new.setdefault("password_policy", {})
        try:
            ml = int(src.get("min_len", cur.get("min_len", 10)))
        except (TypeError, ValueError):
            return err("минимальная длина пароля — число")
        if not (8 <= ml <= 64):
            return err("минимальная длина пароля: 8–64")
        cur["min_len"] = ml
        for k in ("upper", "digit", "special"):
            if k in src:
                cur[k] = bool(src[k])
        new["password_policy"] = cur
    if "panel_allow_ips" in body:
        import ipaddress
        raw = body.get("panel_allow_ips") or []
        if isinstance(raw, str):
            raw = re.split(r"[\s,;]+", raw)
        if not isinstance(raw, list):
            return err("некорректный список IP")
        nets = []
        for item in raw[:50]:
            item = str(item or "").strip()
            if not item:
                continue
            try:
                net = ipaddress.ip_network(item, strict=False)
            except ValueError:
                return err("некорректный IP/CIDR: %s" % item[:60])
            if net.prefixlen == 0:
                continue  # 0.0.0.0/0 = разрешены все, это пустой фильтр
            text = str(net)
            if text not in nets:
                nets.append(text)
        new["panel_allow_ips"] = nets
    if "expert_mode" in body:
        new["expert_mode"] = bool(body["expert_mode"])
    # эти галочки раньше не сохранялись вовсе: UI показывал «сохранено»,
    # а после перезагрузки значения возвращались к false
    if "weekly_report_enabled" in body:
        new["weekly_report_enabled"] = bool(body["weekly_report_enabled"])
    if "public_status" in body:
        new["public_status"] = bool(body["public_status"])
    if isinstance(body.get("notify"), dict):
        src = body["notify"]
        cur = new.setdefault("notify", {})
        cur.setdefault("email", {})
        cur.setdefault("tg", {})
        for k in ("enabled", "host", "port", "user", "pass", "from", "to"):
            if k in (src.get("email") or {}):
                v = src["email"][k]
                if k == "enabled":
                    cur["email"][k] = bool(v)
                elif k == "port":
                    cur["email"][k] = int(v) if str(v).isdigit() else 587
                elif k == "pass":
                    # пусто = не менять сохранённый пароль
                    if str(v or ""):
                        cur["email"][k] = str(v)
                else:
                    cur["email"][k] = str(v or "")
        for k in ("enabled", "token", "chat"):
            if k in (src.get("tg") or {}):
                v = src["tg"][k]
                if k == "enabled":
                    cur["tg"][k] = bool(v)
                elif k == "token":
                    if str(v or ""):
                        cur["tg"][k] = str(v)
                else:
                    cur["tg"][k] = str(v or "")
        if "security" in src:
            cur["security"] = {"enabled": bool(
                (src.get("security") or {}).get("enabled"))}
    # события уведомлений приходят отдельным ключом notify_events
    # (на верхнем уровне — чтобы работало и без блока notify)
    if isinstance(body.get("notify_events"), dict):
        cur = new.setdefault("notify", {})
        allowed = set(notify_mod.EVENTS)
        merged = dict(cur.get("events") or {})
        merged.update({k: bool(v) for k, v in
                       body["notify_events"].items() if k in allowed})
        cur["events"] = merged
    # еженедельный отчёт живёт в системном cron: обновляем его ДО
    # применения настроек, иначе UI сохранит галочку без задания.
    if "weekly_report_enabled" in body:
        from ..core import services as _svc
        tmp_data = dict(CTX.store.data)
        tmp_data["settings"] = new
        okc, cerr = _svc.cron_write_system(
            _svc._cron_system_jobs(tmp_data))
        if not okc:
            return err("не удалось обновить cron: %s" % cerr, 500)
    # Все поля проверены — только теперь применяем к реальному state.
    sset.clear()
    sset.update(new)
    return done("настройки сохранены")




@post("/api/notify/test")
def notify_test(handler, body):
    """Тестовая отправка во включённые каналы — проверка настройки."""
    from ..core import notify
    errors = notify.send("HostPanel: тест уведомлений",
                         "Это тестовое сообщение из панели. "
                         "Если оно пришло — уведомления работают.")
    if errors:
        return err("не ушло: " + "; ".join(errors), 400)
    return done("тестовое уведомление отправлено")


def _password_policy_error(pw):
    pol = CTX.store.data.get("settings", {}).get("password_policy") or {}
    try:
        min_len = int(pol.get("min_len", 10))
    except (TypeError, ValueError):
        min_len = 10
    min_len = max(8, min(64, min_len))
    if len(pw or "") < min_len:
        return "пароль слишком короткий — минимум %d символов" % min_len
    if pol.get("upper", True) and not any(c.isupper() for c in pw):
        return "пароль должен содержать заглавную букву"
    if pol.get("digit", True) and not any(c.isdigit() for c in pw):
        return "пароль должен содержать цифру"
    if pol.get("special", False) and not re.search(r"[^A-Za-zА-Яа-я0-9]", pw):
        return "пароль должен содержать специальный символ"
    return ""


@post("/api/password/change")
def password_change(handler, body):
    store = CTX.store
    from ..api import auth
    if not auth.verify(body.get("old", ""), store.creds):
        return err("текущий пароль указан неверно", 400)
    new_pw = body.get("new", "")
    pol_err = _password_policy_error(new_pw)
    if pol_err:
        return err(pol_err, 400)
    if new_pw == "admin":
        return err("пароль «admin» запрещён — придумайте надёжный", 400)
    from ..state import pbkdf2
    import secrets as _secrets
    store.creds["salt"] = _secrets.token_hex(16)
    store.creds["hash"] = pbkdf2(new_pw, store.creds["salt"])
    store.creds.pop("must_change_password", None)
    store.creds.pop("is_default", None)
    pw_file = os.path.join(store.home, "admin.txt")
    if os.path.exists(pw_file):
        try:
            os.remove(pw_file)
        except OSError:
            pass
    store._write_json(store.cred_path, store.creds, indent=2)
    # старые сессии (украденная cookie/токен) больше не должны работать
    from . import auth as _auth
    cur = _auth.check_session(handler)
    _auth.drop_other_sessions(cur or "")
    return done("пароль изменён")
