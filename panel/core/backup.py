# -*- coding: utf-8 -*-
"""Резервное копирование: tar.gz с файлами сайтов, дампами MySQL/
PostgreSQL, почтой и state."""
import datetime as dt
import json
import os
import secrets
import shlex
import shutil
import tarfile
import tempfile

from .. import utils
from ..context import CTX, run, have


def create(site_ids=None, with_db=True, include_mail=False):
    store = CTX.store
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    bid = stamp + "-" + secrets.token_hex(3)
    bdir = os.path.join(store.home, "backups")
    os.makedirs(bdir, exist_ok=True)
    # bid в имени: две копии в одну секунду больше не перезаписывают друг
    # друга (retention потом могла удалить файл живого бэкапа)
    path = os.path.join(bdir, "backup-%s.tar.gz" % bid)
    sites = [s for s in store.data["sites"]
             if not site_ids or s["id"] in site_ids]
    tmp = tempfile.mkdtemp(prefix="hp-dump-")
    sql_path = None
    dumped = False
    pg_dumped = 0
    mail_dumped = False
    try:
        mysql_dbs = [d["name"] for d in (store.data.get("dbs") or [])
                     if d.get("engine", "mysql") == "mysql"]
        if with_db and not CTX.demo and have("mysqldump") and mysql_dbs:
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
        pg_dbs = [d["name"] for d in (store.data.get("dbs") or [])
                  if d.get("engine") == "pg"]
        if with_db and not CTX.demo and have("pg_dump") and pg_dbs:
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
        with tarfile.open(path, "w:gz") as tar:
            for s in sites:
                root = os.path.join(store.home, s["docroot"]) if CTX.demo \
                    else s["docroot"]
                if os.path.isdir(root):
                    tar.add(root, arcname=os.path.join("www", s["domain"]))
            if sql_path and os.path.exists(sql_path):
                tar.add(sql_path, arcname="databases.sql")
            pg_dir = os.path.join(tmp, "pg")
            if os.path.isdir(pg_dir):
                tar.add(pg_dir, arcname="databases-pg")
            # почта: только письма и Maildir; пароли/карты не перезаписываем
            if include_mail and not CTX.demo and os.path.isdir("/var/vmail"):
                tar.add("/var/vmail", arcname="mail/vmail")
                mail_dumped = True
            tar.add(store.path, arcname="state.json")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    try:
        os.chmod(path, 0o600)  # в архиве state.json с паролями и дампы БД
    except OSError:
        pass
    meta = {"id": bid, "file": path,
            "size": os.path.getsize(path) if os.path.exists(path) else 0,
            "created": utils.now_str(),
            "sites": [s["domain"] for s in sites],
            "with_db": bool(dumped), "with_pg": bool(pg_dumped),
            "with_mail": bool(mail_dumped), "status": "готов"}
    store.data.setdefault("backups", []).insert(0, meta)
    _retention()
    store.notify("Резервная копия создана (%s)" % utils.human_size(meta["size"]))
    try:
        from . import notify as _notify
        _notify.send_event("backup", "HostPanel: резервная копия создана",
                           "Размер: %s" % utils.human_size(meta["size"]))
    except Exception:
        pass
    store.save()
    return meta


def _retention():
    limit = int(CTX.store.data["settings"].get("backup_retention", 7) or 7)
    store = CTX.store
    backups = store.data.get("backups", [])
    while len(backups) > limit:
        old = backups.pop()
        try:
            if old.get("file") and os.path.exists(old["file"]):
                os.remove(old["file"])
        except OSError:
            pass
        store.notify("Удалена старая резервная копия от %s" % old["created"])


def restore(bid, target_domains=None):
    store = CTX.store
    meta = next((b for b in store.data["backups"] if b["id"] == bid), None)
    if not meta or not os.path.exists(meta["file"]):
        return False, "архив не найден"
    tmp = tempfile.mkdtemp(prefix="hp-restore-")
    try:
        with tarfile.open(meta["file"], "r:gz") as tar:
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
                    if os.path.isdir(dst):
                        os.rename(dst, old)  # старую папку пока не удаляем
                    try:
                        os.rename(staging, dst)
                    except OSError:
                        if os.path.isdir(old):  # откат: вернуть старую папку
                            os.rename(old, dst)
                        raise
                    shutil.rmtree(old, ignore_errors=True)
                    if not CTX.demo:
                        run(["chown", "-R", "www-data:www-data", dst],
                            timeout=300, as_root=True)
                    restored.append(dom)
                except (OSError, shutil.Error) as e:
                    shutil.rmtree(staging, ignore_errors=True)
                    errors.append("%s: %s" % (dom, str(e)[:120]))
        sql = os.path.join(tmp, "databases.sql")
        if os.path.exists(sql) and not CTX.demo and have("mysql"):
            with open(sql, encoding="utf-8") as f:
                # root через unix-socket (как остальные операции с БД):
                # /etc/mysql/debian.cnf есть не на всех установках MySQL 8
                code, _out, err = run(
                    ["mysql"], timeout=600, input_text=f.read(), as_root=True)
            if code != 0:
                errors.append("БД не восстановлена: %s"
                              % ((err or "код %s" % code)[:150])[:200])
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
                    errors.append("PostgreSQL %s: %s"
                                  % (db, (err or "ошибка psql")[:150]))
                else:
                    restored.append("PG:" + db)
        # Почта: файлы писем добавляются в /var/vmail, не удаляя новые
        mail_dir = os.path.join(tmp, "mail", "vmail")
        if os.path.isdir(mail_dir) and not CTX.demo:
            try:
                os.makedirs("/var/vmail", exist_ok=True)
                shutil.copytree(mail_dir, "/var/vmail", dirs_exist_ok=True)
                run(["chown", "-R", "vmail:vmail", "/var/vmail"],
                    as_root=True, timeout=300)
                restored.append("почта")
            except (OSError, shutil.Error) as e:
                errors.append("почта: %s" % str(e)[:150])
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
