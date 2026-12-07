# -*- coding: utf-8 -*-
"""Резервное копирование: tar.gz с файлами сайтов, дампами MySQL/
PostgreSQL, почтой и state."""
import datetime as dt
import hashlib
import json
import os
import secrets
import shlex
import shutil
import tarfile
import tempfile
import threading

from .. import utils
from ..context import CTX, STATE_LOCK, run, have, state_unlocked

# Фоновая задача создания копии: один процесс, прогресс для UI.
TASK = {"running": False, "kind": "", "scope": "", "progress": 0,
        "phase": "", "log": [], "started": "", "error": "", "done": False,
        "backup": None}
TASK_LOCK = threading.RLock()
BACKUP_KEY = "backup.key"  # файл в home панели, 0600


def task_status():
    with TASK_LOCK:
        out = dict(TASK)
        out["log"] = list(TASK["log"])
        return out


def _task_log(line):
    with TASK_LOCK:
        TASK["log"].append("[%s] %s"
                           % (dt.datetime.now().strftime("%H:%M:%S"), line))
        del TASK["log"][:-200]


def _task_progress(phase, pct, line=None):
    with TASK_LOCK:
        TASK["phase"] = phase
        TASK["progress"] = max(0, min(100, int(pct)))
    if line:
        _task_log(line)


def start_create(site_ids=None, db_names=None, with_db=True,
                 include_mail=False, use_remote=None, keep=None,
                 kind="full", scope=""):
    """Запускает создание копии в фоне. (ok, message)."""
    with TASK_LOCK:
        if TASK["running"]:
            return False, "резервное копирование уже выполняется"
        TASK.update(running=True, kind=kind, scope=scope, progress=0,
                    phase="подготовка", log=[], started=utils.now_str(),
                    error="", done=False, backup=None)
    _task_log("старт: %s" % (scope or "полная копия"))

    def worker():
        try:
            meta = create(site_ids, with_db=with_db,
                          include_mail=include_mail, db_names=db_names,
                          use_remote=use_remote, keep=keep,
                          on_progress=_task_progress)
            with TASK_LOCK:
                TASK["backup"] = meta
                TASK["progress"] = 100
                TASK["phase"] = "готово"
            _task_log("готово: %s" % utils.human_size(meta.get("size", 0)))
        except Exception as e:  # noqa: BLE001 — показываем ошибку в UI
            with TASK_LOCK:
                TASK["error"] = str(e)[:400]
            _task_log("ошибка: %s" % str(e)[:400])
        finally:
            with TASK_LOCK:
                TASK["running"] = False
                TASK["done"] = True
    if CTX.demo:
        # демо: выполняем сразу, иначе фоновая запись state.json
        # пересекается со следующими POST в smoke/тестах (Windows)
        worker()
        return True, "резервное копирование завершено"
    threading.Thread(target=worker, daemon=True).start()
    return True, "резервное копирование запущено"


def remote_target_label():
    cfg = remote_settings(mask=False)
    if not cfg.get("enabled"):
        return ""
    if cfg.get("kind") == "s3":
        return "S3 %s" % (cfg.get("s3_bucket") or "bucket")
    return "%s:%s" % (cfg.get("host") or "FTP", cfg.get("path") or "/")


def db_backup_cfg(engine, name):
    from ..state import default_db_backup
    cfg = default_db_backup()
    key = "%s:%s" % (engine or "mysql", name)
    raw = (CTX.store.data.get("settings", {}).get("db_backups")
           or {}).get(key)
    if isinstance(raw, dict):
        cfg.update({k: raw[k] for k in default_db_backup() if k in raw})
    cfg["_key"] = key
    return cfg


def save_db_backup_cfg(engine, name, cfg):
    key = "%s:%s" % (engine or "mysql", name)
    clean = {"enabled": bool(cfg.get("enabled")),
             "cron": str(cfg.get("cron") or "0 3 * * *"),
             "keep": int(cfg.get("keep") or 7),
             "remote": str(cfg.get("remote") or "inherit")}
    with STATE_LOCK:
        CTX.store.data.setdefault("settings", {}).setdefault(
            "db_backups", {})[key] = clean
        CTX.store.save()
    return clean


def history(sites=None, dbs=None, limit=20):
    out = []
    for b in CTX.store.data.get("backups", []):
        # сайт/БД показывают только свои копии, а не общие или чужие,
        # внутри которых они просто оказались
        if sites is not None and (b.get("scope") != "site" or
                                  b.get("sites") != sites):
            continue
        if dbs is not None and (b.get("scope") != "db" or
                                b.get("dbs") != dbs):
            continue
        out.append(b)
    return out[:limit]


def encryption_enabled():
    return bool((CTX.store.data.get("settings") or {}).get(
        "backup_encrypt"))


def key_path():
    return os.path.join(CTX.store.home, BACKUP_KEY)


def ensure_key():
    path = key_path()
    if os.path.isfile(path):
        return path
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="ascii") as f:
        f.write(secrets.token_hex(32) + "\n")
    os.chmod(path, 0o600)
    return path


def _encrypt_file(path):
    """AES-256-CBC + PBKDF2, ключ в отдельном файле 0600."""
    key = ensure_key()
    out = path + ".enc"
    code, _o, err = run(
        ["openssl", "enc", "-aes-256-cbc", "-pbkdf2", "-iter", "200000",
         "-salt", "-in", path, "-out", out, "-pass", "file:" + key],
        timeout=3600)
    if code != 0:
        try:
            os.remove(out)
        except OSError:
            pass
        raise RuntimeError("шифрование архива: %s"
                           % ((err or "openssl")[:200]))
    os.chmod(out, 0o600)
    os.remove(path)
    return out


def _decrypt_file(path, dest):
    key = key_path()
    if not os.path.isfile(key):
        return False, "ключ шифрования не найден"
    code, _o, err = run(
        ["openssl", "enc", "-d", "-aes-256-cbc", "-pbkdf2", "-iter",
         "200000", "-in", path, "-out", dest, "-pass", "file:" + key],
        timeout=3600)
    if code != 0:
        try:
            os.remove(dest)
        except OSError:
            pass
        return False, "расшифровка архива: %s" % ((err or "openssl")[:200])
    return True, ""


def _sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            chunk = f.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def create(site_ids=None, with_db=True, include_mail=False, db_names=None,
           use_remote=None, keep=None, on_progress=None):
    def report(phase, pct, line=None):
        if on_progress:
            on_progress(phase, pct, line)

    report("prepare", 2, "подготовка копии…")
    store = CTX.store
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    bid = stamp + "-" + secrets.token_hex(3)
    bdir = os.path.join(store.home, "backups")
    os.makedirs(bdir, exist_ok=True)
    # bid в имени: две копии в одну секунду больше не перезаписывают друг
    # друга (retention потом могла удалить файл живого бэкапа)
    path = os.path.join(bdir, "backup-%s.tar.gz" % bid)
    # Домен и docroot приходят из state, но проверяем ещё раз: они
    # участвуют в путях архива. Для копии базы сайты не упаковываем:
    # иначе «бэкап одной БД» незаметно включает все сайты.
    from . import db as db_mod
    sites = [] if db_names else [
        s for s in store.data["sites"]
        if (not site_ids or s["id"] in site_ids)
        and utils.valid_domain(s.get("domain") or "")]
    parsed_dbs = []
    for item in (db_names or []):
        eng, _, nm = str(item).partition(":")
        if not nm:
            eng, nm = "mysql", eng
        eng = (eng or "mysql").lower()
        if eng not in ("mysql", "pg") or not db_mod.valid_name(nm, eng):
            raise ValueError("некорректная база: %s" % str(item)[:80])
        parsed_dbs.append((eng, nm))
    tmp = tempfile.mkdtemp(prefix="hp-dump-")
    sql_path = None
    dumped = False
    pg_dumped = 0
    mail_dumped = False
    mysql_dbs = []
    pg_dbs = []
    try:
        if parsed_dbs:
            mysql_dbs = [nm for eng, nm in parsed_dbs if eng == "mysql"]
            pg_dbs = [nm for eng, nm in parsed_dbs if eng == "pg"]
        elif with_db and site_ids:
            # Копия сайта: только его база, а не все базы сервера.
            linked = []
            seen = set()
            for s in sites:
                rec = next((d for d in store.data.get("dbs", [])
                            if d.get("id") == s.get("db_id")), None)
                if not rec:
                    continue
                eng = (rec.get("engine") or "mysql").lower()
                nm = rec.get("name") or ""
                if eng not in ("mysql", "pg") or not nm:
                    continue
                if not db_mod.valid_name(nm, eng) or (eng, nm) in seen:
                    continue
                seen.add((eng, nm))
                linked.append((eng, nm))
            mysql_dbs = [nm for eng, nm in linked if eng == "mysql"]
            pg_dbs = [nm for eng, nm in linked if eng == "pg"]
        elif with_db:
            mysql_dbs = [d["name"] for d in db_mod.list_dbs("mysql")]
            pg_dbs = [d["name"] for d in db_mod.list_dbs("pg")]
        report("db", 8, "дамп баз данных…")
        if mysql_dbs and not CTX.demo and have("mysqldump"):
            args = ["mysqldump", "--single-transaction", "--databases"] + \
                mysql_dbs
            code, out, err = run(args, timeout=600, as_root=True)
            if code == 0 and out:
                sql_path = os.path.join(tmp, "databases.sql")
                with open(sql_path, "w", encoding="utf-8") as f:
                    f.write(out)
                dumped = True
            else:
                store.notify("Дамп баз не создан: %s"
                             % ((err or out or "ошибка mysqldump")[:200]),
                             "warn")
        # PostgreSQL: по одному дампу на базу + manifest для восстановления
        if pg_dbs and not CTX.demo and have("pg_dump"):
            pg_dir = os.path.join(tmp, "pg")
            os.makedirs(pg_dir, exist_ok=True)
            manifest = []
            for i, db in enumerate(pg_dbs[:200]):
                code, out, err = run(
                    ["su", "-", "postgres", "-c",
                     "pg_dump -d %s" % shlex.quote(db)],
                    timeout=900)
                if code == 0 and out:
                    fn = "db-%03d.sql" % i
                    with open(os.path.join(pg_dir, fn), "w",
                              encoding="utf-8") as f:
                        f.write(out)
                    manifest.append({"file": fn, "db": db})
                    pg_dumped += 1
                else:
                    store.notify("Дамп PostgreSQL %s не создан: %s"
                                 % (db, (err or out or "ошибка")[:160]),
                                 "warn")
            if manifest:
                with open(os.path.join(pg_dir, "manifest.json"), "w",
                          encoding="utf-8") as f:
                    json.dump(manifest, f, ensure_ascii=False)
            else:
                shutil.rmtree(pg_dir, ignore_errors=True)
        # Архив содержит state.json и дампы БД: создаём его сразу 0600,
        # иначе до os.chmod() он какое-то время читается локальными
        # пользователями (umask 022 → 0644).
        report("archive", 20, "упаковка файлов…")
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        # tar всех сайтов может идти минутами — не держим lock панели
        base = os.path.realpath(os.path.join(store.home, "demo_www")
                                if CTX.demo else CTX.www_root)
        with state_unlocked():
            with os.fdopen(fd, "wb") as raw:
                with tarfile.open(fileobj=raw, mode="w:gz") as tar:
                    total = max(1, len(sites))
                    for idx, s in enumerate(sites):
                        root = os.path.realpath(
                            os.path.join(store.home, s["docroot"])
                            if CTX.demo else s["docroot"])
                        inside = (root == base or
                                  root.startswith(base + os.sep))
                        if inside and os.path.isdir(root):
                            tar.add(root, arcname=os.path.join(
                                "www", s["domain"]))
                        report("archive",
                               20 + int(55 * (idx + 1) / total),
                               "упакован %s" % s["domain"])
                    if sql_path and os.path.exists(sql_path):
                        tar.add(sql_path, arcname="databases.sql")
                    pg_dir = os.path.join(tmp, "pg")
                    if os.path.isdir(pg_dir):
                        tar.add(pg_dir, arcname="databases-pg")
                    # почта: только письма и Maildir; пароли/карты не пишем
                    if include_mail and not CTX.demo and \
                            os.path.isdir("/var/vmail"):
                        tar.add("/var/vmail", arcname="mail/vmail")
                        mail_dumped = True
                    tar.add(store.path, arcname="state.json")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    try:
        os.chmod(path, 0o600)  # в архиве state.json с паролями и дампы БД
    except OSError:
        pass
    encrypted = False
    if encryption_enabled():
        report("encrypt", 78, "шифрование архива…")
        try:
            path = _encrypt_file(path)
            encrypted = True
        except Exception:
            try:
                os.remove(path)
            except OSError:
                pass
            raise
    db_keys = ["%s:%s" % (e, n) for e, n in parsed_dbs]
    if not parsed_dbs:
        db_keys = ["mysql:%s" % n for n in mysql_dbs] + \
            ["pg:%s" % n for n in pg_dbs]
    digest = _sha256(path) if os.path.exists(path) else ""
    meta = {"id": bid, "file": path,
            "sha256": digest, "encrypted": encrypted,
            "size": os.path.getsize(path) if os.path.exists(path) else 0,
            "created": utils.now_str(),
            "sites": [s["domain"] for s in sites],
            "dbs": db_keys,
            "scope": "site" if site_ids else ("db" if parsed_dbs else "full"),
            # в демо mysqldump не выполняется — помечаем дамп как включённый,
            # чтобы карточка сайта показывала реальный состав копии
            "with_db": bool(dumped or (CTX.demo and mysql_dbs)),
            "with_pg": bool(pg_dumped or (CTX.demo and pg_dbs)),
            "with_mail": bool(mail_dumped), "remote": "",
            "remote_target": "", "status": "готов"}
    # удалённое хранилище: локальная копия остаётся в любом случае
    report("remote", 85, "проверка удалённого хранилища…")
    remote_enabled = bool(remote_settings().get("enabled"))
    if use_remote is False:
        meta["remote"] = ""
    elif use_remote == "remote" and not remote_enabled:
        meta["remote"] = "удалённое хранилище не настроено"
    elif os.path.exists(path):
        rok, rmsg = remote_upload(path)
        if rok is None:
            meta["remote"] = ""
        elif rok:
            meta["remote"] = "ok"
            meta["remote_target"] = remote_target_label() or "хранилище"
        else:
            meta["remote"] = rmsg
            store.notify("Копия создана, но не загружена в хранилище: %s"
                         % rmsg, "warn")
    report("done", 100, "копия готова")
    store.data.setdefault("backups", []).insert(0, meta)
    _retention(meta, keep)
    store.notify("Резервная копия создана (%s)" % utils.human_size(meta["size"]))
    try:
        from . import notify as _notify
        _notify.send_event("backup", "HostPanel: резервная копия создана",
                           "Размер: %s" % utils.human_size(meta["size"]))
    except Exception:
        pass
    store.save()
    return meta


def _retention(meta=None, keep=None):
    store = CTX.store
    backups = store.data.get("backups", [])
    if meta and meta.get("scope") in ("site", "db"):
        if meta.get("scope") == "site":
            target = meta.get("sites") or []
            matching = [b for b in backups
                        if b.get("scope") == "site"
                        and (b.get("sites") or []) == target]
            if keep is None:
                site = next((s for s in store.data.get("sites", [])
                             if (s.get("sites") or [s.get("domain")])
                             == target), None)
                if site is None:
                    site = next((s for s in store.data.get("sites", [])
                                 if s.get("domain") in target), None)
                keep = int(((site or {}).get("backup") or {}).get(
                    "keep", 7) or 7)
        else:
            target = meta.get("dbs") or []
            matching = [b for b in backups
                        if b.get("scope") == "db"
                        and (b.get("dbs") or []) == target]
            if keep is None:
                cfg = (store.data.get("settings", {}).get(
                    "db_backups") or {}).get(
                        target[0] if target else "", {})
                keep = int(cfg.get("keep", 7) or 7)
        keep = max(1, min(100, int(keep or 7)))
    else:
        keep = int(store.data["settings"].get("backup_retention", 7) or 7)
        matching = [b for b in backups
                    if b.get("scope") in (None, "full")]
    while len(matching) > keep:
        old = matching.pop()
        try:
            backups.remove(old)
        except ValueError:
            pass
        try:
            if old.get("file") and os.path.exists(old["file"]):
                os.remove(old["file"])
        except OSError:
            pass
        store.notify("Удалена старая резервная копия от %s" % old["created"])


def verify(bid):
    meta = next((b for b in CTX.store.data.get("backups", [])
                 if b["id"] == bid), None)
    if not meta or not os.path.exists(meta.get("file") or ""):
        return False, "архив не найден"
    if not meta.get("sha256"):
        return False, "у старой копии нет контрольной суммы"
    return (True, "контрольная сумма совпала") if _sha256(meta["file"]) \
        == meta["sha256"] else (False, "контрольная сумма не совпала")


def restore(bid, target_domains=None):
    store = CTX.store
    meta = next((b for b in store.data["backups"] if b["id"] == bid), None)
    if not meta or not os.path.exists(meta["file"]):
        return False, "архив не найден"
    if meta.get("sha256") and _sha256(meta["file"]) != meta["sha256"]:
        return False, "контрольная сумма архива не совпала — восстановление отменено"
    tmp = tempfile.mkdtemp(prefix="hp-restore-")
    tar_path = meta["file"]
    if meta.get("encrypted"):
        tar_path = os.path.join(tmp, "backup.tar.gz")
        okc, err = _decrypt_file(meta["file"], tar_path)
        if not okc:
            shutil.rmtree(tmp, ignore_errors=True)
            return False, err
    try:
        with tarfile.open(tar_path, "r:gz") as tar:
            # защита от zip-slip: только обычные файлы/каталоги (без
            # симлинков и устройств), filter="data" — дополнительный слой
            members = [m for m in tar.getmembers()
                       if not os.path.isabs(m.name) and ".." not in m.name
                       and (m.isfile() or m.isdir())]
            try:
                tar.extractall(tmp, members=members, filter="data")
            except TypeError:  # Python < 3.12 без параметра filter
                tar.extractall(tmp, members=members)
        restored = []
        errors = []
        old_sites = []
        www = os.path.join(tmp, "www")
        if os.path.isdir(www):
            for dom in os.listdir(www):
                if target_domains and dom not in target_domains:
                    continue
                site = next((s for s in store.data["sites"]
                             if s["domain"] == dom), None)
                if not site:
                    continue
                src = os.path.join(www, dom)
                dst = os.path.join(store.home, site["docroot"]) if CTX.demo \
                    else site["docroot"]
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                # копируем РЯДОМ и только потом меняем местами: при сбое
                # копирования старые файлы сайта остаются на месте
                staging = dst + ".hp-restore-new"
                old = dst + ".hp-restore-old"
                shutil.rmtree(staging, ignore_errors=True)
                shutil.rmtree(old, ignore_errors=True)
                try:
                    shutil.copytree(src, staging)
                    had_old = os.path.isdir(dst)
                    if had_old:
                        os.rename(dst, old)  # старую папку пока не удаляем
                    try:
                        os.rename(staging, dst)
                    except OSError:
                        if had_old and os.path.isdir(old):
                            os.rename(old, dst)  # откат: вернуть старую
                        raise
                    # old удалим только после успешного импорта БД
                    old_sites.append((dst, old if had_old else ""))
                    if not CTX.demo:
                        run(["chown", "-R", "www-data:www-data", dst],
                            timeout=300, as_root=True)
                    restored.append(dom)
                except (OSError, shutil.Error) as e:
                    shutil.rmtree(staging, ignore_errors=True)
                    errors.append("%s: %s" % (dom, str(e)[:120]))
        db_failed = False
        sql = os.path.join(tmp, "databases.sql")
        if os.path.exists(sql) and not CTX.demo and have("mysql"):
            with open(sql, encoding="utf-8") as f:
                # root через unix-socket (как остальные операции с БД):
                # /etc/mysql/debian.cnf есть не на всех установках MySQL 8
                code, _out, err = run(
                    ["mysql"], timeout=600, input_text=f.read(), as_root=True)
            if code != 0:
                db_failed = True
                errors.append("БД не восстановлена: %s"
                              % ((err or "код %s" % code)[:150])[:200])
            else:
                restored.append("MySQL")
        # PostgreSQL: manifest из дампа, по одной базе
        pg_dir = os.path.join(tmp, "databases-pg")
        if os.path.isdir(pg_dir) and not CTX.demo and have("psql"):
            manifest = []
            try:
                with open(os.path.join(pg_dir, "manifest.json"),
                          encoding="utf-8") as f:
                    manifest = json.load(f)
            except (OSError, ValueError):
                manifest = []
            for item in manifest if isinstance(manifest, list) else []:
                fn = str(item.get("file") or "")
                db = str(item.get("db") or "")
                if not fn.startswith("db-") or not fn.endswith(".sql") or \
                        os.path.basename(fn) != fn or not db:
                    continue
                path_sql = os.path.join(pg_dir, fn)
                if not os.path.isfile(path_sql):
                    continue
                with open(path_sql, encoding="utf-8") as f:
                    sql_text = f.read()
                # базы может не быть на новом сервере — создаём
                code, exists, _e = run(
                    ["su", "-", "postgres", "-c",
                     "psql -tAc \"SELECT 1 FROM pg_database WHERE "
                     "datname=%s\"" % shlex.quote(db)], timeout=30)
                if code != 0 or "1" not in (exists or ""):
                    run(["su", "-", "postgres", "-c",
                         "createdb %s" % shlex.quote(db)], timeout=120)
                code, _out, err = run(
                    ["su", "-", "postgres", "-c",
                     "psql -v ON_ERROR_STOP=1 -d %s" % shlex.quote(db)],
                    timeout=900, input_text=sql_text)
                if code != 0:
                    db_failed = True
                    errors.append("PostgreSQL %s: %s"
                                  % (db, (err or "ошибка psql")[:150]))
                else:
                    restored.append("PG:" + db)
        if db_failed:
            # файлы сайтов уже заменены; возвращаем старые версии, чтобы
            # не оставить сайт на новом коде с невосстановленной БД
            for dst, old in reversed(old_sites):
                if old and os.path.isdir(old):
                    shutil.rmtree(dst, ignore_errors=True)
                    try:
                        os.rename(old, dst)
                    except OSError as e:
                        errors.append("откат %s: %s" % (dst, str(e)[:120]))
                elif not old:
                    shutil.rmtree(dst, ignore_errors=True)
            old_sites = []
            errors.append("файлы сайтов возвращены в прежнее состояние "
                          "из-за ошибки восстановления БД")
        # Почта: файлы писем добавляются в /var/vmail, не удаляя новые
        mail_dir = os.path.join(tmp, "mail", "vmail")
        if not db_failed and os.path.isdir(mail_dir) and not CTX.demo:
            try:
                os.makedirs("/var/vmail", exist_ok=True)
                shutil.copytree(mail_dir, "/var/vmail", dirs_exist_ok=True)
                run(["chown", "-R", "vmail:vmail", "/var/vmail"],
                    as_root=True, timeout=300)
                restored.append("почта")
            except (OSError, shutil.Error) as e:
                errors.append("почта: %s" % str(e)[:150])
        # БД восстановлена (или её не было) — старые папки больше не нужны
        for _dst, old in old_sites:
            if old:
                shutil.rmtree(old, ignore_errors=True)
        old_sites = []
        store.notify("Восстановлено из копии %s: %s"
                     % (meta["created"], ", ".join(restored) or "ничего"))
        if errors:
            return False, ("восстановлено: %s; ОШИБКИ: %s"
                           % (", ".join(restored) or "—", "; ".join(errors)))
        return True, "восстановлено: %s" % (", ".join(restored) or "—")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def delete(bid):
    store = CTX.store
    meta = next((b for b in store.data["backups"] if b["id"] == bid), None)
    if meta:
        try:
            if meta.get("file") and os.path.exists(meta["file"]):
                os.remove(meta["file"])
        except OSError:
            pass
        store.data["backups"].remove(meta)
        store.save()
        return True, ""
    return False, "копия не найдена"


# ------------------------------------------------- удалённое хранилище ----
REMOTE_DEFAULT = {
    "enabled": False, "kind": "ftp", "proto": "ftps", "host": "",
    "port": 21, "user": "", "pass": "", "path": "/hostpanel-backups",
    "s3_endpoint": "", "s3_region": "", "s3_bucket": "", "s3_access": "",
    "s3_secret": "", "s3_prefix": "hostpanel",
}


def remote_settings(mask=True):
    cfg = dict(REMOTE_DEFAULT)
    raw = CTX.store.data.get("settings", {}).get("backup_remote") or {}
    if isinstance(raw, dict):
        cfg.update({k: raw[k] for k in REMOTE_DEFAULT if k in raw})
    if mask:
        cfg = {k: v for k, v in cfg.items()
               if k not in ("pass", "s3_secret")}
        cfg["pass_set"] = bool(raw.get("pass") if isinstance(raw, dict)
                               else False)
        cfg["s3_secret_set"] = bool(
            raw.get("s3_secret") if isinstance(raw, dict) else False)
    return cfg


def _s3_endpoint_ok(endpoint):
    """Только https и публичный хост — без localhost/приватных адресов."""
    import ipaddress
    import socket
    from urllib.parse import urlsplit
    endpoint = (endpoint or "").strip()
    if not endpoint:
        return "", ""
    if "://" not in endpoint:
        endpoint = "https://" + endpoint
    p = urlsplit(endpoint)
    if p.scheme != "https" or not p.hostname:
        return None, "S3 endpoint должен быть https-адресом"
    if p.hostname.lower() in ("localhost", "localhost.localdomain"):
        return None, "недопустимый S3 endpoint"
    try:
        infos = socket.getaddrinfo(p.hostname, 443, proto=socket.IPPROTO_TCP)
    except OSError:
        return None, "S3 endpoint не резолвится: %s" % p.hostname
    for info in infos:
        try:
            ip = ipaddress.ip_address(info[4][0])
        except ValueError:
            continue
        if ip.is_private or ip.is_loopback or ip.is_link_local or \
                ip.is_reserved or ip.is_multicast:
            return None, "S3 endpoint указывает на внутренний адрес"
    return endpoint.rstrip("/"), ""


def _remote_validate(body):
    import re as _re
    kind = str(body.get("kind") or "ftp").lower()
    if kind not in ("ftp", "ftps", "s3"):
        return None, "тип хранилища: ftp, ftps или s3"
    enabled = bool(body.get("enabled"))
    if kind == "s3":
        bucket = str(body.get("s3_bucket") or "").strip()
        if not enabled and not bucket:
            return dict(REMOTE_DEFAULT, enabled=False, kind="s3"), ""
        if not _re.match(r"^[a-z0-9][a-z0-9.\-]{1,61}[a-z0-9]$", bucket) \
                or ".." in bucket:
            return None, "некорректное имя S3-бакета"
        endpoint, e = _s3_endpoint_ok(body.get("s3_endpoint"))
        if e:
            return None, e
        prefix = str(body.get("s3_prefix") or "hostpanel").strip().strip("/")
        if ".." in prefix or len(prefix) > 200:
            return None, "некорректный префикс S3"
        access = str(body.get("s3_access") or "").strip()[:200]
        secret = body.get("s3_secret")
        old = CTX.store.data.get("settings", {}).get("backup_remote", {})
        if secret in (None, ""):
            secret = old.get("s3_secret", "") if isinstance(old, dict) else ""
        if not access or not secret:
            return None, "для S3 укажите access key и secret key"
        return {"enabled": enabled, "kind": "s3", "s3_bucket": bucket,
                "s3_endpoint": endpoint,
                "s3_region": str(body.get("s3_region") or "").strip()[:64],
                "s3_access": access, "s3_secret": str(secret)[:500],
                "s3_prefix": prefix}, ""
    proto = str(body.get("proto") or "ftps").lower()
    if proto not in ("ftp", "ftps"):
        return None, "протокол: ftp или ftps"
    if "proto" not in body and kind in ("ftp", "ftps"):
        # старые клиенты присылали только kind
        proto = kind
    host = str(body.get("host") or "").strip()
    if not host and not enabled:
        return {"enabled": False, "kind": "ftp", "proto": proto,
                "host": "", "port": 21, "user": "", "pass": "",
                "path": "/hostpanel-backups"}, ""
    if not _re.match(r"^[A-Za-z0-9.\-]{1,253}$", host) or ".." in host:
        return None, "некорректный хост FTP"
    try:
        port = int(body.get("port") or 21)
    except (TypeError, ValueError):
        return None, "некорректный порт"
    if not (1 <= port <= 65535):
        return None, "порт вне диапазона"
    user = str(body.get("user") or "").strip()[:128]
    if not user:
        return None, "укажите пользователя FTP"
    path = str(body.get("path") or "/").strip() or "/"
    if not path.startswith("/") or ".." in path or len(path) > 400:
        return None, "путь должен начинаться с / и не содержать .."
    password = body.get("pass")
    if password is None or password == "":
        old = CTX.store.data.get("settings", {}).get("backup_remote", {})
        password = old.get("pass", "") if isinstance(old, dict) else ""
    if len(str(password)) > 500:
        return None, "слишком длинный пароль"
    return {"enabled": enabled, "kind": "ftp", "proto": proto,
            "host": host, "port": port, "user": user,
            "pass": str(password), "path": path}, ""


def save_remote(body):
    cfg, err = _remote_validate(body)
    if not cfg:
        return False, err
    with STATE_LOCK:
        CTX.store.data.setdefault("settings", {})["backup_remote"] = cfg
        CTX.store.save()
    CTX.store.log_action("Бэкапы: сохранено удалённое хранилище %s"
                         % (cfg.get("host") or cfg.get("s3_bucket") or ""))
    return True, "удалённое хранилище сохранено"


def _rclone_cfg(cfg):
    """Временный rclone.conf 0600: ключи не видны в ps/аргументах."""
    def q(v):
        return str(v).replace("\r", "").replace("\n", "")
    fd, path = tempfile.mkstemp(prefix="hp-rclone-", suffix=".conf")
    try:
        os.fchmod(fd, 0o600)
    except OSError:
        pass
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write("[hp]\n")
        f.write("type = s3\n")
        f.write("provider = %s\n" % ("AWS" if not cfg.get("s3_endpoint")
                                     else "Other"))
        f.write("access_key_id = %s\n" % q(cfg.get("s3_access")))
        f.write("secret_access_key = %s\n" % q(cfg.get("s3_secret")))
        if cfg.get("s3_endpoint"):
            f.write("endpoint = %s\n" % q(cfg["s3_endpoint"]))
        if cfg.get("s3_region"):
            f.write("region = %s\n" % q(cfg["s3_region"]))
    return path


def _rclone_target(cfg, filename=""):
    prefix = (cfg.get("s3_prefix") or "").strip("/")
    target = "hp:%s" % cfg.get("s3_bucket", "")
    if prefix:
        target += "/" + prefix
    if filename:
        target += "/" + filename
    return target


def _curl_cfg(cfg):
    """Временный curl-config 0600: пароль не виден в ps."""
    def q(v):
        return str(v).replace("\\", "\\\\").replace('"', '\\"')
    fd, path = tempfile.mkstemp(prefix="hp-curl-", suffix=".conf")
    try:
        os.fchmod(fd, 0o600)
    except OSError:
        pass
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write('user = "%s:%s"\n' % (q(cfg["user"]), q(cfg["pass"])))
        f.write("connect-timeout = 20\n")
        f.write("max-time = 1800\n")
        f.write("fail\n")
    return path


def _remote_url(cfg, filename=""):
    from urllib.parse import quote
    base = cfg["path"].rstrip("/")
    url = "ftp://%s:%d%s/" % (cfg["host"], cfg["port"],
                             quote(base, safe="/"))
    if filename:
        url += quote(filename)
    return url


def remote_test(cfg=None):
    if CTX.demo:
        return True, "демо: соединение с хранилищем успешно"
    if cfg is None:
        cfg = remote_settings(mask=False)
    okc, err = _remote_validate(cfg)
    if okc is None:
        return False, err
    if okc.get("kind") == "s3":
        if not have("rclone"):
            return False, "rclone не установлен — установите в «Установке ПО»"
        rcfg = _rclone_cfg(okc)
        try:
            code, out, errs = run(
                ["rclone", "lsd", "hp:" + okc["s3_bucket"],
                 "--config", rcfg], timeout=60)
            if code != 0:
                return False, (errs or out or "S3: ошибка соединения")[:300]
            return True, "S3-бакет %s доступен" % okc["s3_bucket"]
        finally:
            try:
                os.remove(rcfg)
            except OSError:
                pass
    curl_cfg = _curl_cfg(okc)
    try:
        cmd = ["curl", "--config", curl_cfg, "--silent", "--show-error",
               "--list-only"]
        if okc["proto"] == "ftps":
            cmd.append("--ssl-reqd")
        cmd.append(_remote_url(okc))
        code, out, errs = run(cmd, timeout=60)
        if code != 0:
            return False, (errs or out or "FTP: ошибка соединения")[:300]
        return True, "соединение установлено, файлов в папке: %d" % len(
            [x for x in (out or "").splitlines() if x.strip()])
    finally:
        try:
            os.remove(curl_cfg)
        except OSError:
            pass


def remote_upload(local_path):
    """Загружает готовый архив в удалённое хранилище. (ok, message)."""
    cfg = remote_settings(mask=False)
    if not cfg.get("enabled"):
        return None, ""
    okc, err = _remote_validate(cfg)
    if okc is None:
        return False, err
    if not os.path.isfile(local_path):
        return False, "локальный архив не найден"
    if okc.get("kind") == "s3":
        if not have("rclone"):
            return False, "rclone не установлен"
        rcfg = _rclone_cfg(okc)
        try:
            code, out, errs = run(
                ["rclone", "copyto", local_path,
                 _rclone_target(okc, os.path.basename(local_path)),
                 "--config", rcfg], timeout=1800)
            if code != 0:
                return False, (errs or out or "S3: ошибка загрузки")[:300]
            return True, "архив загружен в S3 %s" % okc["s3_bucket"]
        finally:
            try:
                os.remove(rcfg)
            except OSError:
                pass
    curl_cfg = _curl_cfg(okc)
    try:
        cmd = ["curl", "--config", curl_cfg, "--silent", "--show-error",
               "--ftp-create-dirs", "-T", local_path]
        if okc["proto"] == "ftps":
            cmd.append("--ssl-reqd")
        cmd.append(_remote_url(okc, os.path.basename(local_path)))
        code, out, errs = run(cmd, timeout=1800)
        if code != 0:
            return False, (errs or out or "FTP: ошибка загрузки")[:300]
        return True, "архив загружен в %s" % okc["host"]
    finally:
        try:
            os.remove(curl_cfg)
        except OSError:
            pass
