# -*- coding: utf-8 -*-
"""Базы данных: MySQL/MariaDB и PostgreSQL — единый набор операций.

СУБД выбирается параметром engine: "mysql" (по умолчанию) или "pg".
MySQL работает через клиент mysql от root (unix-socket), PostgreSQL —
через psql от системного пользователя postgres (peer-аутентификация).
"""
import gzip
import io
import os
import re
import tempfile
import zipfile

from ..context import CTX, run, have
from .. import utils

ENGINE_META = {
    "mysql": {"id": "mysql", "name": "MariaDB / MySQL", "bin": "mysql"},
    "pg": {"id": "pg", "name": "PostgreSQL", "bin": "psql"},
}
PG_SYSTEM_DBS = ("postgres", "template0", "template1")
MYSQL_SYSTEM_DBS = ("mysql", "information_schema", "performance_schema",
                    "sys")

# Кодировки/коллации для MySQL. Значение SQL — СТАТИЧЕСКОЕ: выбранный
# пресет только выбирает готовую команду, никакой внешний текст в SQL не
# попадает (имя базы передаётся mysql через -D как аргумент, не в запросе).
MYSQL_CHARSETS = (
    {"id": "utf8mb4_unicode_ci", "label": "utf8mb4 · Unicode (рекомендуется)",
     "charset": "utf8mb4", "collation": "utf8mb4_unicode_ci",
     "sql": "ALTER DATABASE CHARACTER SET utf8mb4 "
            "COLLATE utf8mb4_unicode_ci;"},
    {"id": "utf8mb4_general_ci", "label": "utf8mb4 · General",
     "charset": "utf8mb4", "collation": "utf8mb4_general_ci",
     "sql": "ALTER DATABASE CHARACTER SET utf8mb4 "
            "COLLATE utf8mb4_general_ci;"},
    {"id": "utf8mb4_bin", "label": "utf8mb4 · Binary (регистр важен)",
     "charset": "utf8mb4", "collation": "utf8mb4_bin",
     "sql": "ALTER DATABASE CHARACTER SET utf8mb4 COLLATE utf8mb4_bin;"},
    {"id": "utf8_general_ci", "label": "utf8 (старый) · General",
     "charset": "utf8", "collation": "utf8_general_ci",
     "sql": "ALTER DATABASE CHARACTER SET utf8 COLLATE utf8_general_ci;"},
    {"id": "cp1251_general_ci", "label": "cp1251 · Windows-кириллица",
     "charset": "cp1251", "collation": "cp1251_general_ci",
     "sql": "ALTER DATABASE CHARACTER SET cp1251 "
            "COLLATE cp1251_general_ci;"},
    {"id": "latin1_swedish_ci", "label": "latin1 · Western",
     "charset": "latin1", "collation": "latin1_swedish_ci",
     "sql": "ALTER DATABASE CHARACTER SET latin1 "
            "COLLATE latin1_swedish_ci;"},
)
MYSQL_CHARSET_BY_ID = {c["id"]: c for c in MYSQL_CHARSETS}


def charsets(engine="mysql"):
    if (engine or "mysql") == "mysql":
        return [{"id": c["id"], "label": c["label"],
                 "charset": c["charset"], "collation": c["collation"]}
                for c in MYSQL_CHARSETS]
    # PostgreSQL: смена кодировки существующей базы не поддерживается
    return [{"id": "utf8", "label": "UTF8 (PostgreSQL)",
             "charset": "UTF8", "collation": ""}]


def engines():
    """Список СУБД с признаком «установлена» — для выбора при создании."""
    out = []
    for eid, meta in ENGINE_META.items():
        out.append(dict(meta, available=bool(CTX.demo or have(meta["bin"]))))
    return out


def available():
    """Совместимость со старым кодом: есть ли хотя бы одна СУБД."""
    return CTX.demo or have("mysql") or have("psql")


def engine_ok(engine):
    engine = engine or "mysql"
    return engine in ENGINE_META and (CTX.demo or
                                      have(ENGINE_META[engine]["bin"]))


def engine_name(engine):
    return ENGINE_META.get(engine or "mysql", {}).get("name", "MariaDB")


def valid_name(name, engine="mysql"):
    """Имя базы/пользователя: латиница, цифры, _; у PG лимит 63."""
    limit = 63 if (engine or "mysql") == "pg" else 64
    return bool(re.match(r"^[a-z0-9_]{1,%d}$" % limit, name or ""))


def _pg_psql(sql_text, db="", timeout=60, csv_mode=False):
    """Выполняет SQL от имени postgres (peer-аутентификация по сокету).

    Служебные запросы: -tA -F '|' — без заголовков и хвостов «(N rows)»,
    значения разделены «|» (имена валидированы и «|» не содержат).
    Для SQL-консоли: --csv — корректное экранирование значений.
    """
    cmd = ("psql -X --csv -v ON_ERROR_STOP=1" if csv_mode
           else "psql -X -tA -F '|' -v ON_ERROR_STOP=1")
    if db:
        cmd += " -d " + db
    return run(["su", "-", "postgres", "-c", cmd], timeout=timeout,
               input_text=sql_text)


# ------------------------------------------------------------ список баз ---
def list_dbs(engine="mysql"):
    out = []
    engine = engine or "mysql"
    if CTX.demo:
        for d in CTX.store.data.get("dbs", []):
            if d.get("engine", "mysql") != engine:
                continue
            out.append(dict(d, engine=engine))
        return out
    if not engine_ok(engine):
        return out
    if engine == "mysql":
        # SHOW всех баз (включая пустые — без таблиц они не попадают в
        # information_schema.tables и база «пропадала» из списка)
        code, stdout, _ = run(
            ["mysql", "-N", "-B", "-e",
             "SELECT schema_name, default_character_set_name, "
             "default_collation_name FROM information_schema.schemata "
             "WHERE schema_name NOT IN %s ORDER BY schema_name;"
             % (repr(MYSQL_SYSTEM_DBS),)], as_root=True)
        sizes = {}
        code2, out2, _ = run(
            ["mysql", "-N", "-B", "-e",
             "SELECT table_schema, ROUND(SUM(data_length+index_length)), "
             "COUNT(*) FROM information_schema.tables WHERE table_schema "
             "NOT IN %s GROUP BY table_schema;" % (repr(MYSQL_SYSTEM_DBS),)],
            as_root=True)
        if code2 == 0:
            for line in out2.splitlines():
                parts = line.split("\t")
                if len(parts) == 3:
                    # DATA_LENGTH+INDEX_LENGTH уже в байтах; раньше здесь
                    # было *1024 — размер завышался ровно в 1024 раза
                    sizes[parts[0]] = (int(parts[1] or 0),
                                       int(parts[2] or 0))
        for line in stdout.splitlines():
            p = line.split("\t")
            name = (p[0] or "").strip() if p else ""
            if not name:
                continue
            size, tables = sizes.get(name, (0, 0))
            out.append({"name": name, "size_bytes": size, "tables": tables,
                        "user": "", "id": 0, "engine": "mysql",
                        "charset": p[1] if len(p) > 1 else "",
                        "collation": p[2] if len(p) > 2 else ""})
        return out
    # PostgreSQL: имя, владелец, размер одним запросом (вывод: a|b|c)
    code, stdout, err = _pg_psql(
        "SELECT datname || '|' || pg_get_userbyid(datdba) || '|' || "
        "pg_database_size(datname) FROM pg_database WHERE NOT datistemplate "
        "AND datname NOT IN %s ORDER BY 1;" % (repr(PG_SYSTEM_DBS),))
    if code != 0:
        return out
    for line in stdout.splitlines():
        parts = line.strip().split("|")
        if not parts or not parts[0]:
            continue
        try:
            size = int(parts[2] or 0)
        except (ValueError, IndexError):
            size = 0
        out.append({"name": parts[0], "user": parts[1] if len(parts) > 1
                    else "", "size_bytes": size, "tables": 0, "id": 0,
                    "engine": "pg"})
    # число таблиц считаем по каждой базе
    for row in out:
        c2, o2, _e = _pg_psql(
            "SELECT count(*) FROM information_schema.tables WHERE "
            "table_schema NOT IN ('pg_catalog','information_schema');",
            db=row["name"], timeout=30)
        if c2 == 0:
            try:
                row["tables"] = int(o2.strip().splitlines()[0])
            except (ValueError, IndexError):
                row["tables"] = 0
    return out


# ------------------------------------------------------------- создание ---
def create(name, user, password, engine="mysql", charset=""):
    engine = engine or "mysql"
    if CTX.demo:
        if any(d.get("name") == name
               for d in CTX.store.data.setdefault("dbs", [])):
            return False, "база %s уже существует" % name
        CTX.store.data.setdefault("dbs", []).append(
            {"id": int(utils.now_str().replace("-", "").replace(" ", "")
                       .replace(":", "")[-9:]), "name": name, "user": user,
             "size_bytes": 0, "tables": 0, "engine": engine})
        CTX.store.save()
        return True, "демо: база создана"
    if not engine_ok(engine):
        return False, ("СУБД %s не установлена — установите её в разделе "
                       "«Установка ПО»" % engine_name(engine))
    # имена уже валидированы (только [a-z0-9_]); пароль экранируем
    if engine == "mysql":
        # Повторный create не должен молча менять пароль существующего
        # пользователя: это ломает уже работающее приложение.
        code, out, err = run(
            ["mysql", "-N", "-B", "-e",
             "SELECT CONCAT('db:', SCHEMA_NAME) FROM "
             "information_schema.SCHEMATA WHERE SCHEMA_NAME='%s'; "
             "SELECT CONCAT('user:', User) FROM mysql.user "
             "WHERE User='%s' LIMIT 1;"
             % (name, user)], timeout=30, as_root=True)
        if code != 0:
            return False, (err or "не удалось подключиться к MySQL").strip()
        found = {x.strip() for x in (out or "").splitlines() if x.strip()}
        if "db:" + name in found:
            return False, "база %s уже существует" % name
        if "user:" + user in found:
            return False, ("пользователь %s уже существует — выберите "
                           "другое имя (пароль не изменён)" % user)
        safe_pw = password.replace("\\", "\\\\").replace("'", "\\'")
        sql = ("CREATE DATABASE `%s` CHARACTER SET utf8mb4 "
               "COLLATE utf8mb4_unicode_ci;\n"
               "CREATE USER '%s'@'localhost' IDENTIFIED BY '%s';\n"
               "GRANT ALL PRIVILEGES ON `%s`.* TO '%s'@'localhost';\n"
               "FLUSH PRIVILEGES;" % (name, user, safe_pw,
                                      name, user))
        code, _, err = run(["mysql"], timeout=60, input_text=sql,
                           as_root=True)
        ok = code == 0
        if ok:
            # выбранная в мастере кодировка применяется статической
            # командой через -D (внешний текст в SQL не попадает)
            c = MYSQL_CHARSET_BY_ID.get(charset or "")
            if c and c["id"] != "utf8mb4_unicode_ci":
                cc, _o, ce = _mysql_query(name, c["sql"], timeout=60)
                if cc != 0:
                    CTX.store.notify(
                        "База %s создана, но кодировку %s применить не "
                        "удалось: %s" % (name, c["charset"],
                                         (ce or "")[:150]), "warn")
            CTX.store.notify("Создана база данных %s" % name)
        return ok, ("" if ok else err)
    # PostgreSQL: роль и база создаются раздельно (без IF NOT EXISTS)
    safe_pw = password.replace("'", "''")
    exists_sql = ("SELECT EXISTS (SELECT 1 FROM pg_database WHERE "
                  "datname='%s')::int || '|' || EXISTS (SELECT 1 FROM "
                  "pg_roles WHERE rolname='%s')::int;" % (name, user))
    code, out, err = _pg_psql(exists_sql, timeout=30)
    if code != 0:
        return False, (err or "не удалось подключиться к PostgreSQL")
    db_exists, user_exists = "1", "1"
    try:
        db_exists, user_exists = out.strip().split("|")
    except ValueError:
        pass
    stmts = []
    if user_exists != "1":
        stmts.append("CREATE ROLE \"%s\" LOGIN;" % user)
    if db_exists != "1":
        stmts.append("CREATE DATABASE \"%s\" OWNER \"%s\";" % (name, user))
    elif user_exists != "1":
        stmts.append("ALTER DATABASE \"%s\" OWNER TO \"%s\";" % (name, user))
    if not stmts:
        return False, ("база %s уже существует (PostgreSQL)" % name)
    stmts.append("ALTER ROLE \"%s\" LOGIN PASSWORD '%s';" % (user, safe_pw))
    code, _, err = _pg_psql(";\n".join(stmts), timeout=60)
    ok = code == 0
    if ok:
        CTX.store.notify("Создана база данных %s (PostgreSQL)" % name)
    return ok, ("" if ok else (err or "").strip() or
                "не удалось создать базу")


# -------------------------------------------------------------- удаление ---
def delete(name, engine="mysql"):
    engine = engine or "mysql"
    if CTX.demo:
        CTX.store.data["dbs"] = [d for d in CTX.store.data.get("dbs", [])
                                 if not (d["name"] == name and
                                         d.get("engine", "mysql") == engine)]
        CTX.store.save()
        return True, "демо: база %s удалена" % name
    if not engine_ok(engine):
        return False, "СУБД %s не установлена" % engine_name(engine)
    if engine == "mysql":
        sql = "DROP DATABASE IF EXISTS `%s`;" % name
        code, _out, err = run(["mysql"], input_text=sql, as_root=True,
                              timeout=60)
        if code != 0:
            return False, (err or "код %s" % code)[:200]
        return True, ""
    code, _, err = _pg_psql("DROP DATABASE \"%s\" WITH (FORCE);" % name,
                            timeout=120)
    if code != 0 and "syntax" in (err or "").lower():
        # старые версии PostgreSQL без WITH (FORCE)
        code, _, err = _pg_psql("DROP DATABASE \"%s\";" % name, timeout=120)
    if code != 0 and "does not exist" in (err or "").lower():
        return True, ""
    if code != 0:
        return False, (err or "не удалось удалить базу").strip()
    return True, ""


# ------------------------------------------------- информация и сервис ---
# Все запросы ниже — статические. Имя базы передаётся клиенту через
# -D/-d (аргумент процесса, не часть SQL), поэтому внешний ввод не может
# попасть в текст запроса.
MYSQL_INFO_SQL = (
    "SELECT DEFAULT_CHARACTER_SET_NAME, DEFAULT_COLLATION_NAME "
    "FROM information_schema.SCHEMATA WHERE SCHEMA_NAME=DATABASE();")
MYSQL_SIZE_SQL = (
    "SELECT COUNT(*), IFNULL(ROUND(SUM(DATA_LENGTH+INDEX_LENGTH)),0) "
    "FROM information_schema.TABLES WHERE TABLE_SCHEMA=DATABASE();")
MYSQL_TABLES_SQL = (
    "SELECT TABLE_NAME, IFNULL(ENGINE,''), IFNULL(TABLE_ROWS,0), "
    "IFNULL(ROUND(DATA_LENGTH+INDEX_LENGTH),0), "
    "IFNULL(TABLE_COLLATION,'') FROM information_schema.TABLES "
    "WHERE TABLE_SCHEMA=DATABASE() ORDER BY TABLE_NAME;")
# Процедуры с курсором: имя таблицы берётся из information_schema и
# экранируется средствами MySQL (REPLACE обратных кавычек). Внешний ввод
# в SQL не попадает: скрипты — константы, база передаётся через -D.
MYSQL_CLEAR_SQL = """DROP PROCEDURE IF EXISTS hp_panel_clear_v1$$
CREATE PROCEDURE hp_panel_clear_v1()
BEGIN
  DECLARE done INT DEFAULT 0;
  DECLARE tname VARCHAR(255);
  DECLARE ttype VARCHAR(64);
  DECLARE cur CURSOR FOR
    SELECT TABLE_NAME, TABLE_TYPE FROM information_schema.TABLES
    WHERE TABLE_SCHEMA = DATABASE();
  DECLARE CONTINUE HANDLER FOR NOT FOUND SET done = 1;
  SET FOREIGN_KEY_CHECKS = 0;
  OPEN cur;
  read_loop: LOOP
    FETCH cur INTO tname, ttype;
    IF done = 1 THEN LEAVE read_loop; END IF;
    SET @hp_s = IF(ttype = 'VIEW',
      CONCAT('DROP VIEW IF EXISTS `', REPLACE(tname, '`', '``'), '`'),
      CONCAT('DROP TABLE IF EXISTS `', REPLACE(tname, '`', '``'), '`'));
    PREPARE hp_st FROM @hp_s;
    EXECUTE hp_st;
    DEALLOCATE PREPARE hp_st;
  END LOOP;
  CLOSE cur;
  SET FOREIGN_KEY_CHECKS = 1;
END$$
CALL hp_panel_clear_v1()$$
DROP PROCEDURE IF EXISTS hp_panel_clear_v1$$
"""
MYSQL_MAINT_DEF = """DROP PROCEDURE IF EXISTS hp_panel_maint_v1$$
CREATE PROCEDURE hp_panel_maint_v1(IN p_verb VARCHAR(16))
BEGIN
  DECLARE done INT DEFAULT 0;
  DECLARE tname VARCHAR(255);
  DECLARE cur CURSOR FOR
    SELECT TABLE_NAME FROM information_schema.TABLES
    WHERE TABLE_SCHEMA = DATABASE() AND TABLE_TYPE = 'BASE TABLE';
  DECLARE CONTINUE HANDLER FOR NOT FOUND SET done = 1;
  OPEN cur;
  read_loop: LOOP
    FETCH cur INTO tname;
    IF done = 1 THEN LEAVE read_loop; END IF;
    SET @hp_s = CONCAT(p_verb, ' TABLE `',
                       REPLACE(tname, '`', '``'), '`');
    PREPARE hp_st FROM @hp_s;
    EXECUTE hp_st;
    DEALLOCATE PREPARE hp_st;
  END LOOP;
  CLOSE cur;
END$$
"""
MYSQL_MAINT_DROP = "DROP PROCEDURE IF EXISTS hp_panel_maint_v1$$\n"
# CALL-запросы — константы для каждой разрешённой операции
MYSQL_MAINT_ACTION = {
    "optimize": "OPTIMIZE",
    "analyze": "ANALYZE",
    "check": "CHECK",
    "repair": "REPAIR",
}
MYSQL_MAINT_SCRIPT = {
    "optimize": MYSQL_MAINT_DEF +
                "CALL hp_panel_maint_v1('OPTIMIZE')$$\n" + MYSQL_MAINT_DROP,
    "analyze": MYSQL_MAINT_DEF +
               "CALL hp_panel_maint_v1('ANALYZE')$$\n" + MYSQL_MAINT_DROP,
    "check": MYSQL_MAINT_DEF +
             "CALL hp_panel_maint_v1('CHECK')$$\n" + MYSQL_MAINT_DROP,
    "repair": MYSQL_MAINT_DEF +
              "CALL hp_panel_maint_v1('REPAIR')$$\n" + MYSQL_MAINT_DROP,
}
PG_INFO_SQL = (
    "SELECT pg_encoding_to_char(encoding), datcollate FROM pg_database "
    "WHERE datname=current_database();")
PG_TABLES_SQL = (
    "SELECT n.nspname || '.' || c.relname, "
    "pg_total_relation_size(c.oid), "
    "GREATEST(c.reltuples::bigint,0), '' "
    "FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace "
    "WHERE n.nspname='public' AND c.relkind IN ('r','p') ORDER BY 1;")
PG_CLEAR_SQL = (
    "DO $$ DECLARE r RECORD; BEGIN "
    "FOR r IN SELECT tablename FROM pg_tables WHERE schemaname='public' "
    "LOOP EXECUTE format('DROP TABLE IF EXISTS public.%I CASCADE', "
    "r.tablename); END LOOP; END $$;")


def _mysql_query(db_name, sql, timeout=60):
    return run(["mysql", "-D", db_name, "-N", "-B", "-e", sql],
               as_root=True, timeout=timeout)


def info(name, engine="mysql"):
    """Кодировка, размер и число таблиц базы. -> (dict, error)."""
    engine = engine or "mysql"
    if not valid_name(name, engine):
        return None, "некорректное имя базы"
    if CTX.demo:
        return {"name": name, "engine": engine, "charset": "utf8mb4",
                "collation": "utf8mb4_unicode_ci", "tables": 15,
                "size_bytes": 560 * 1024 * 1024}, ""
    if not engine_ok(engine):
        return None, "СУБД не установлена"
    if engine == "mysql":
        code, out, err = _mysql_query(name, MYSQL_INFO_SQL, timeout=30)
        if code != 0:
            return None, (err or "не удалось прочитать кодировку").strip()
        parts = (out.strip().splitlines() or [""])[0].split("\t")
        charset = parts[0] if parts and parts[0] else ""
        collation = parts[1] if len(parts) > 1 else ""
        code2, out2, _e = _mysql_query(name, MYSQL_SIZE_SQL, timeout=30)
        tables, size = 0, 0
        if code2 == 0 and out2.strip():
            p2 = out2.strip().split("\t")
            try:
                tables = int(p2[0] or 0)
                size = int(p2[1] or 0)
            except (ValueError, IndexError):
                pass
        return {"name": name, "engine": "mysql", "charset": charset,
                "collation": collation, "tables": tables,
                "size_bytes": size}, ""
    code, out, err = _pg_psql(PG_INFO_SQL, db=name, timeout=30)
    if code != 0:
        return None, (err or "не удалось прочитать кодировку").strip()
    p = (out.strip().split("|") + ["", ""])[:2]
    code2, out2, _e = _pg_psql(
        "SELECT COUNT(*), IFNULL(SUM(pg_total_relation_size(c.oid)),0) "
        "FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace "
        "WHERE n.nspname='public' AND c.relkind IN ('r','p');",
        db=name, timeout=30)
    tables, size = 0, 0
    if code2 == 0 and out2.strip():
        p2 = out2.strip().split("|")
        try:
            tables = int(p2[0] or 0)
            size = int(p2[1] or 0)
        except (ValueError, IndexError):
            pass
    return {"name": name, "engine": "pg", "charset": p[0],
            "collation": p[1], "tables": tables, "size_bytes": size}, ""


def tables(name, engine="mysql"):
    """Список таблиц: имя, движок, строки, размер, коллация."""
    engine = engine or "mysql"
    if not valid_name(name, engine) or not engine_ok(engine):
        return []
    if CTX.demo:
        return [{"name": "wp_posts", "engine": "InnoDB", "rows": 1240,
                 "size_bytes": 82 * 1024 * 1024, "collation": "utf8mb4"},
                {"name": "wp_options", "engine": "InnoDB", "rows": 980,
                 "size_bytes": 12 * 1024 * 1024, "collation": "utf8mb4"}]
    if engine == "mysql":
        code, out, _e = _mysql_query(name, MYSQL_TABLES_SQL, timeout=60)
        if code != 0:
            return []
        rows = []
        for line in out.splitlines():
            p = line.split("\t")
            if not p or not p[0]:
                continue
            try:
                n = int(p[2] or 0)
            except (ValueError, IndexError):
                n = 0
            try:
                sz = int(p[3] or 0)
            except (ValueError, IndexError):
                sz = 0
            rows.append({"name": p[0], "engine": p[1] if len(p) > 1 else "",
                         "rows": n, "size_bytes": sz,
                         "collation": p[4] if len(p) > 4 else ""})
        return rows
    code, out, _e = _pg_psql(PG_TABLES_SQL, db=name, timeout=60)
    if code != 0:
        return []
    rows = []
    for line in out.splitlines():
        p = line.strip().split("|")
        if not p or not p[0]:
            continue
        try:
            sz = int(p[1] or 0)
        except (ValueError, IndexError):
            sz = 0
        try:
            n = int(p[2] or 0)
        except (ValueError, IndexError):
            n = 0
        rows.append({"name": p[0], "engine": "PostgreSQL", "rows": n,
                     "size_bytes": sz, "collation": ""})
    return rows


def clear(name, engine="mysql"):
    """Удаляет ВСЕ таблицы/представления базы, оставляя саму базу."""
    engine = engine or "mysql"
    if not valid_name(name, engine):
        return False, "некорректное имя базы"
    if engine == "mysql" and name in MYSQL_SYSTEM_DBS:
        return False, "системную базу очищать нельзя"
    if engine == "pg" and name in PG_SYSTEM_DBS:
        return False, "системную базу очищать нельзя"
    if CTX.demo:
        return True, "демо: база очищена (таблиц: 0)"
    if not engine_ok(engine):
        return False, "СУБД не установлена"
    before = len(tables(name, engine))
    if engine == "mysql":
        # --delimiter нужен для $$ в определении процедуры
        code, out, err = run(
            ["mysql", "-D", name, "--delimiter=$$"], as_root=True,
            timeout=300, input_text=MYSQL_CLEAR_SQL)
        if code != 0:
            return False, (err or out or "не удалось очистить базу")[:300]
    else:
        code, _o, err = _pg_psql(PG_CLEAR_SQL, db=name, timeout=300)
        if code != 0:
            return False, (err or "не удалось очистить базу")[:300]
    CTX.store.log_action("База %s очищена (таблиц удалено: %d)"
                         % (name, before))
    return True, "база %s очищена (удалено таблиц: %d)" % (name, before)


def maintenance(name, action, engine="mysql"):
    """Оптимизация/анализ/проверка/починка таблиц базы."""
    engine = engine or "mysql"
    action = (action or "").lower()
    if not valid_name(name, engine):
        return False, "некорректное имя базы"
    if CTX.demo:
        return True, "демо: %s выполнено" % action
    if not engine_ok(engine):
        return False, "СУБД не установлена"
    if engine == "mysql":
        script = MYSQL_MAINT_SCRIPT.get(action)
        if not script:
            return False, "неизвестная операция"
        code, out, err = run(
            ["mysql", "-D", name, "--delimiter=$$"], as_root=True,
            timeout=600, input_text=script)
        if code != 0:
            return False, (err or out or "операция не выполнена")[:300]
        return True, "база %s: %s завершено" % (name, action)
    if action not in ("optimize", "analyze"):
        return False, "для PostgreSQL доступны только оптимизация и анализ"
    code, _o, err = _pg_psql("VACUUM (ANALYZE);", db=name, timeout=600)
    if code != 0:
        return False, (err or "VACUUM не выполнен")[:300]
    return True, "база %s: VACUUM ANALYZE выполнено" % name


def set_charset(name, preset, engine="mysql"):
    """Меняет кодировку/коллацию пустой/существующей базы (MySQL)."""
    engine = engine or "mysql"
    if engine != "mysql":
        return False, "смена кодировки поддерживается только для MySQL/MariaDB"
    if not valid_name(name, engine):
        return False, "некорректное имя базы"
    c = MYSQL_CHARSET_BY_ID.get(preset or "")
    if not c:
        return False, "неизвестная кодировка"
    if CTX.demo:
        return True, "демо: кодировка изменена на %s" % c["charset"]
    if not engine_ok(engine):
        return False, "СУБД не установлена"
    code, _o, err = _mysql_query(name, c["sql"], timeout=120)
    if code != 0:
        return False, (err or "не удалось изменить кодировку")[:300]
    CTX.store.log_action("База %s: кодировка %s / %s"
                         % (name, c["charset"], c["collation"]))
    return True, "кодировка базы %s: %s (%s)" % (name, c["charset"],
                                                 c["collation"])


# ---------------------------------------------------------- пользователи ---
def users(name, engine="mysql"):
    """Пользователи с правами на базу (для показа/смены пароля)."""
    engine = engine or "mysql"
    if CTX.demo:
        return ["demo_user"]
    if not engine_ok(engine) or not valid_name(name, engine):
        return []
    if engine == "mysql":
        code, out, _ = run(["mysql", "-N", "-B", "-e",
                            "SELECT DISTINCT User FROM mysql.db WHERE "
                            "Db='%s';" % name], as_root=True)
        if code != 0:
            return []
        return [u.strip() for u in out.splitlines() if u.strip()]
    # PostgreSQL: роли с правом CONNECT к базе (владелец тоже с CONNECT),
    # системного postgres исключаем — панель ходит через peer без пароля
    code, out, _e = _pg_psql(
        "SELECT rolname FROM pg_roles WHERE rolcanlogin AND "
        "has_database_privilege(rolname, '%s', 'CONNECT') AND rolname <> "
        "'postgres' ORDER BY 1;" % name, timeout=30)
    if code != 0:
        return []
    return [ln.strip() for ln in out.splitlines() if ln.strip()]


def change_password(name, user, password, engine="mysql"):
    """Меняет пароль пользователя базы."""
    engine = engine or "mysql"
    if CTX.demo:
        return True, "демо: пароль изменён"
    if not engine_ok(engine):
        return False, "СУБД %s не установлена" % engine_name(engine)
    if not valid_name(name, engine) or not valid_name(user, engine):
        return False, "некорректное имя базы или пользователя"
    if len(password or "") < 8:
        return False, "пароль короче 8 символов"
    if engine == "mysql":
        if user not in users(name):
            return False, ("у базы нет пользователя %s — создайте базу "
                           "заново или выберите существующего пользователя"
                           % user)
        safe_pw = password.replace("\\", "\\\\").replace("'", "\\'")
        sql = ("ALTER USER '%s'@'localhost' IDENTIFIED BY '%s'; "
               "FLUSH PRIVILEGES;" % (user, safe_pw))
        code, _, err = run(["mysql"], timeout=60, input_text=sql,
                           as_root=True)
        ok = code == 0
        if ok:
            CTX.store.notify("Изменён пароль пользователя MySQL %s" % user)
        return ok, ("" if ok else err)
    code, out, err = _pg_psql(
        "SELECT 1 FROM pg_roles WHERE rolname='%s';" % user, timeout=30)
    if code != 0 or not out.strip():
        return False, ("роль %s не найдена в PostgreSQL" % user)
    safe_pw = password.replace("'", "''")
    code, _, err = _pg_psql(
        "ALTER ROLE \"%s\" LOGIN PASSWORD '%s';" % (user, safe_pw),
        timeout=60)
    ok = code == 0
    if ok:
        CTX.store.notify("Изменён пароль роли PostgreSQL %s" % user)
    return ok, ("" if ok else (err or "").strip())


# --------------------------------------------------- пользователи БД -------
USER_PRIVS = ("all", "write", "read")
PRIV_LABELS = {"all": "Все права", "write": "Чтение и запись",
               "read": "Только чтение"}


def _valid_host(host):
    host = (host or "localhost").strip().lower()
    if host in ("localhost", "127.0.0.1", "%"):
        return host
    if utils.valid_ip(host):
        return host
    return ""


def db_users_detail(name, engine="mysql"):
    """Пользователи базы: логин, хост, уровень прав."""
    engine = engine or "mysql"
    if not valid_name(name, engine):
        return []
    if CTX.demo:
        return [{"user": name.replace("-", "_")[:14] + "_u",
                 "host": "localhost", "privs": "all"},
                {"user": "readonly", "host": "localhost", "privs": "read"}]
    if not engine_ok(engine):
        return []
    if engine == "mysql":
        code, out, _ = run(
            ["mysql", "-N", "-B", "-e",
             "SELECT User,Host,"
             "IF(Select_priv='Y' AND Insert_priv='Y' AND Update_priv='Y' "
             "AND Delete_priv='Y' AND Create_priv='Y' AND Drop_priv='Y' "
             "AND Alter_priv='Y' AND Index_priv='Y' AND "
             "Create_view_priv='Y' AND Show_view_priv='Y',"
             "'all',"
             "IF(Select_priv='Y' AND Insert_priv='N' AND Update_priv='N' "
             "AND Delete_priv='N','read','write')) "
             "FROM mysql.db WHERE Db='%s' ORDER BY User,Host;" % name],
            as_root=True, timeout=30)
        if code != 0:
            return []
        rows = []
        for line in (out or "").splitlines():
            p = line.split("\t")
            if len(p) >= 3:
                rows.append({"user": p[0], "host": p[1],
                             "privs": p[2] or "write"})
        return rows
    code, out, _ = _pg_psql(
        "SELECT rolname, 'localhost', "
        "CASE WHEN has_database_privilege(rolname, '%s', 'CREATE') "
        "THEN 'all' WHEN has_database_privilege(rolname, '%s', 'INSERT') "
        "THEN 'write' ELSE 'read' END "
        "FROM pg_roles WHERE rolcanlogin AND rolname <> 'postgres' AND "
        "has_database_privilege(rolname, '%s', 'CONNECT') ORDER BY 1;"
        % (name, name, name), timeout=30)
    if code != 0:
        return []
    return [{"user": ln.split("|")[0], "host": "localhost",
             "privs": (ln.split("|")[2] if len(ln.split("|")) > 2
                       else "read")}
            for ln in (out or "").splitlines() if ln.strip()]


def _mysql_grant_sql(db, user, host, privs):
    if privs == "all":
        rights = "ALL PRIVILEGES"
    elif privs == "read":
        rights = "SELECT, SHOW VIEW"
    else:
        rights = "SELECT, INSERT, UPDATE, DELETE"
    return ("GRANT %s ON `%s`.* TO '%s'@'%s'; FLUSH PRIVILEGES;"
            % (rights, db, user, host))


def create_db_user(name, user, password, engine="mysql", host="localhost",
                   privs="all"):
    """Создаёт отдельного пользователя базы. (ok, message)."""
    engine = engine or "mysql"
    if not valid_name(name, engine) or not valid_name(user, engine):
        return False, ("имя базы/пользователя: латиница, цифры, «_», "
                       "до 63 символов")
    if privs not in USER_PRIVS:
        return False, "недопустимый уровень прав"
    if len(password or "") < 8:
        return False, "пароль короче 8 символов"
    host = _valid_host(host)
    if not host:
        return False, "некорректный хост (localhost, IP или %)"
    if CTX.demo:
        return True, "демо: пользователь создан"
    if not engine_ok(engine):
        return False, "СУБД %s не установлена" % engine_name(engine)
    if engine == "mysql":
        safe_pw = password.replace("\\", "\\\\").replace("'", "\\'")
        sql = ("CREATE USER IF NOT EXISTS '%s'@'%s' IDENTIFIED BY '%s';\n"
               "ALTER USER '%s'@'%s' IDENTIFIED BY '%s';\n%s"
               % (user, host, safe_pw, user, host, safe_pw,
                  _mysql_grant_sql(name, user, host, privs)))
        code, _, err = run(["mysql"], timeout=60, input_text=sql,
                           as_root=True)
        if code != 0:
            return False, (err or "MySQL отклонил запрос").strip()
        CTX.store.notify("Создан пользователь MySQL %s@%s для базы %s"
                         % (user, host, name))
        return True, "пользователь %s@%s создан" % (user, host)
    # PostgreSQL: роли общие, хост определяется pg_hba.conf
    safe_pw = password.replace("'", "''")
    exists = _pg_psql("SELECT 1 FROM pg_roles WHERE rolname='%s';" % user,
                      timeout=30)
    create = "CREATE ROLE" if not (exists[1] or "").strip() else "ALTER ROLE"
    stmts = ['%s "%s" LOGIN PASSWORD \'%s\';' % (create, user, safe_pw),
             'GRANT CONNECT ON DATABASE "%s" TO "%s";' % (name, user),
             'GRANT USAGE ON SCHEMA public TO "%s";' % user]
    if privs == "read":
        stmts += ['GRANT SELECT ON ALL TABLES IN SCHEMA public TO "%s";'
                  % user,
                  'GRANT SELECT ON ALL SEQUENCES IN SCHEMA public TO "%s";'
                  % user]
    else:
        stmts += ['GRANT %s ON ALL TABLES IN SCHEMA public TO "%s";'
                  % ("ALL PRIVILEGES" if privs == "all" else
                     "SELECT, INSERT, UPDATE, DELETE", user),
                  'GRANT %s ON ALL SEQUENCES IN SCHEMA public TO "%s";'
                  % ("ALL PRIVILEGES" if privs == "all" else
                     "USAGE, SELECT", user)]
    code, _out, err = _pg_psql("\n".join(stmts), db=name, timeout=60)
    if code != 0:
        return False, (err or "PostgreSQL отклонил запрос").strip()
    CTX.store.notify("Создан пользователь PostgreSQL %s для базы %s"
                     % (user, name))
    return True, "пользователь %s создан (PostgreSQL)" % user


def set_db_user_privs(name, user, engine="mysql", host="localhost",
                      privs="all"):
    """Меняет набор прав существующего пользователя."""
    engine = engine or "mysql"
    if privs not in USER_PRIVS:
        return False, "недопустимый уровень прав"
    if not valid_name(name, engine) or not valid_name(user, engine):
        return False, "некорректное имя базы или пользователя"
    host = _valid_host(host)
    if not host:
        return False, "некорректный хост"
    if CTX.demo:
        return True, "демо: права изменены"
    if not engine_ok(engine):
        return False, "СУБД не установлена"
    if engine == "mysql":
        sql = ("REVOKE ALL PRIVILEGES ON `%s`.* FROM '%s'@'%s'; %s"
               % (name, user, host,
                  _mysql_grant_sql(name, user, host, privs)))
        code, _, err = run(["mysql"], timeout=60, input_text=sql,
                           as_root=True)
        return (code == 0,
                "" if code == 0 else (err or "MySQL отклонил запрос").strip())
    stmts = [('REVOKE ALL PRIVILEGES ON ALL TABLES IN SCHEMA public '
              'FROM "%s";' % user)]
    if privs == "read":
        stmts.append('GRANT SELECT ON ALL TABLES IN SCHEMA public TO "%s";'
                     % user)
    else:
        stmts.append('GRANT %s ON ALL TABLES IN SCHEMA public TO "%s";'
                     % ("ALL PRIVILEGES" if privs == "all" else
                        "SELECT, INSERT, UPDATE, DELETE", user))
    code, _out, err = _pg_psql("\n".join(stmts), db=name, timeout=60)
    return (code == 0,
            "" if code == 0 else (err or "PostgreSQL отклонил запрос").strip())


def drop_db_user(name, user, engine="mysql", host="localhost"):
    """Удаляет пользователя БД, не трогая саму базу."""
    engine = engine or "mysql"
    if not valid_name(name, engine) or not valid_name(user, engine):
        return False, "некорректное имя базы или пользователя"
    host = _valid_host(host)
    if not host:
        return False, "некорректный хост"
    if CTX.demo:
        return True, "демо: пользователь удалён"
    if not engine_ok(engine):
        return False, "СУБД не установлена"
    if engine == "mysql":
        if user == name:
            return False, ("нельзя удалить основного пользователя базы — "
                           "он создан вместе с базой")
        sql = "DROP USER IF EXISTS '%s'@'%s'; FLUSH PRIVILEGES;" % (
            user, host)
        code, _, err = run(["mysql"], timeout=60, input_text=sql,
                           as_root=True)
        return (code == 0,
                "" if code == 0 else (err or "MySQL отклонил запрос").strip())
    if user == name:
        return False, "нельзя удалить владельца базы"
    code, _out, err = _pg_psql('DROP ROLE "%s";' % user, timeout=60)
    return (code == 0,
            "" if code == 0 else (err or "роль владеет объектами").strip())


# ----------------------------------------------------------- дамп/импорт ---
def dump(name, engine="mysql"):
    """Дамп базы (SQL-текст) — для скачивания из панели."""
    engine = engine or "mysql"
    if CTX.demo:
        return True, ("-- демо: дамп базы %s (%s)\n"
                      "-- в рабочем режиме здесь будет содержимое базы\n"
                      % (name, engine_name(engine)))
    if not engine_ok(engine) or not valid_name(name, engine):
        return False, ""
    if engine == "mysql":
        code, out, err = run(["mysqldump", "--single-transaction", name],
                             timeout=600, as_root=True)
        return code == 0, (out or err or "")
    code, out, err = run(["su", "-", "postgres", "-c",
                          "pg_dump --no-owner --no-privileges '%s'" % name],
                         timeout=1800)
    if code != 0:
        return False, (err or out or "")
    return True, out


def _decode_import(data, filename):
    """Распознаёт .sql / .sql.gz / .zip (один .sql внутри) -> SQL-текст."""
    name = (filename or "").lower()
    if data[:2] == b"\x1f\x8b" or name.endswith(".gz"):
        try:
            return gzip.decompress(data).decode("utf-8", "replace"), ""
        except OSError as e:
            return None, "не удалось распаковать gzip: %s" % e
    if name.endswith(".zip") or data[:2] == b"PK":
        try:
            zf = zipfile.ZipFile(io.BytesIO(data))
        except zipfile.BadZipFile:
            return None, "битый zip-архив"
        members = [m for m in zf.namelist()
                   if m.lower().endswith(".sql") and not m.startswith("__")]
        if not members:
            return None, "в архиве нет .sql-файла"
        if len(members) > 1:
            return None, ("в архиве несколько .sql (%s) — распакуйте и "
                          "загрузите нужный файл отдельно"
                          % ", ".join(members[:3]))
        return zf.read(members[0]).decode("utf-8", "replace"), ""
    return data.decode("utf-8", "replace"), ""


def _supported_collations():
    """Collations, которые реально знает текущая СУБД."""
    code, out, _e = run(["mysql", "-N", "-B", "-e",
                         "SELECT COLLATION_NAME FROM "
                         "information_schema.COLLATIONS;"],
                        as_root=True, timeout=30)
    if code != 0:
        return set()
    return {ln.strip().lower() for ln in out.splitlines() if ln.strip()}


def _fallback_collation(bad, supported):
    """Ближайшая совместимая collation для неподдерживаемой."""
    b = (bad or "").lower()
    if b.startswith("utf8mb4"):
        cands = ["utf8mb4_unicode_ci", "utf8mb4_general_ci",
                 "utf8mb4_bin"]
    elif b.startswith("utf8mb3") or b.startswith("utf8_"):
        cands = ["utf8mb3_general_ci", "utf8_general_ci",
                 "utf8mb4_unicode_ci"]
    elif b.startswith("latin1"):
        cands = ["latin1_swedish_ci", "latin1_general_ci"]
    elif b.startswith("cp1251"):
        cands = ["cp1251_general_ci"]
    elif b.startswith("ascii"):
        cands = ["ascii_general_ci"]
    else:
        cands = ["utf8mb4_unicode_ci", "utf8mb4_general_ci"]
    for c in cands:
        if c in supported:
            return c
    return next(iter(supported)) if supported else bad


def _fix_mysql_collations(sql_text):
    """Заменяет collations из MySQL 8 на совместимые с MariaDB.

    Дампы, снятые на MySQL 8, содержат utf8mb4_0900_ai_ci и подобные —
    MariaDB их не знает и падает с ERROR 1273, не создав таблицу.
    Возвращает (исправленный текст, {старое: новое}).
    """
    supported = _supported_collations()
    if not supported:
        return sql_text, {}
    # COLLATE name / COLLATE=name / COLLATE='name' / COLLATE = "name"
    rx = re.compile(r"(COLLATE\s*=?\s*)(['\"]?)([A-Za-z0-9_]+)(\2)",
                    re.IGNORECASE)
    replaced = {}

    def repl(m):
        name = m.group(3)
        if name.lower() in supported:
            return m.group(0)
        good = _fallback_collation(name, supported)
        if good.lower() == name.lower():
            return m.group(0)
        replaced[name] = good
        return m.group(1) + m.group(2) + good + m.group(4)

    return rx.sub(repl, sql_text), replaced


def import_dump(name, data, filename, engine="mysql"):
    """Импорт SQL-дампа в существующую базу. Возвращает (ok, сообщение)."""
    engine = engine or "mysql"
    if CTX.demo:
        return True, ("демо: импорт выполнен (%s, %s)"
                      % (filename or "без имени", utils.human_size(
                          len(data))))
    if not engine_ok(engine):
        return False, "СУБД %s не установлена" % engine_name(engine)
    if not valid_name(name, engine):
        return False, "некорректное имя базы"
    if name not in {d["name"] for d in list_dbs(engine)}:
        return False, "база %s не найдена — сначала создайте её" % name
    sql_text, e = _decode_import(data, filename)
    if e:
        return False, e
    if not sql_text.strip():
        return False, "файл пустой"
    replaced = {}
    if engine == "mysql":
        # дампы MySQL 8 → MariaDB: чиним неизвестные collations до импорта
        sql_text, replaced = _fix_mysql_collations(sql_text)
        # внешние ключи не должны ломать порядок вставки
        sql_text = ("SET FOREIGN_KEY_CHECKS=0;\n" + sql_text +
                    "\nSET FOREIGN_KEY_CHECKS=1;\n")
    fd, path = tempfile.mkstemp(prefix="hp-import-", suffix=".sql")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(sql_text)
        # 0600 от mkstemp сохраняем: дамп с данными, чтение идёт от root
        # (перенаправление < file выполняет root-шелл, postgres не читает)
        if engine == "mysql":
            code, out, err = run(["/bin/sh", "-c",
                                  "mysql '%s' < '%s'" % (name, path)],
                                 timeout=1800, as_root=True)
        else:
            code, out, err = run(["/bin/sh", "-c",
                                  "su - postgres -c \"psql -X -q -v "
                                  "ON_ERROR_STOP=1 -d '%s'\" < '%s'"
                                  % (name, path)], timeout=1800)
        if code != 0:
            tail = ((err or "") + "\n" + (out or "")).strip()
            tail = "\n".join(tail.splitlines()[-8:])
            return False, "ошибка импорта: %s" % (tail or
                                                  "невозможно выполнить")
        CTX.store.notify("Импорт дампа в базу %s (%s, %s)"
                         % (name, engine_name(engine),
                            utils.human_size(len(data))))
        msg = ("импорт выполнен (%s, %s)"
               % (filename or "без имени", utils.human_size(len(data))))
        if replaced:
            pairs = ", ".join("%s → %s" % (a, b)
                              for a, b in list(replaced.items())[:3])
            msg += ("; несовместимые collations заменены: %s%s"
                    % (pairs, " …" if len(replaced) > 3 else ""))
        return True, msg
    finally:
        try:
            os.remove(path)
        except OSError:
            pass


# ------------------------------------------------------------- SQL-консоль ---
def query(dbname, sql, engine="mysql"):
    """Произвольный SQL в выбранной базе — для консоли панели.

    Возвращает (ok, columns, rows, info); вывод читается через табуляцию
    (mysql --batch) или CSV (psql --csv).
    """
    engine = engine or "mysql"
    if CTX.demo:
        return True, ["demo"], [["демо-режим: SQL не выполняется"]], "демо"
    if not engine_ok(engine):
        return False, [], [], "СУБД %s не установлена" % engine_name(engine)
    if not valid_name(dbname, engine):
        return False, [], [], "некорректное имя базы"
    sql = (sql or "").strip()
    if not sql:
        return False, [], [], "пустой запрос"
    if engine == "mysql":
        code, out, err = run(["mysql", "--batch", "-D", dbname],
                             timeout=120, input_text=sql, as_root=True)
    else:
        code, out, err = _pg_psql(sql, db=dbname, timeout=120, csv_mode=True)
    if code != 0:
        tail_lines = ((err or "") + "\n" + (out or "")).strip().splitlines()
        tail = tail_lines[-1] if tail_lines else "ошибка выполнения запроса"
        return False, [], [], tail[:500]
    lines = out.splitlines()
    if not lines:
        return True, [], [], "выполнено, данных нет"
    if engine == "pg":
        # psql --csv: первая строка — заголовок, значения с экранированием
        import csv as _csv
        import io as _io
        parsed = list(_csv.reader(_io.StringIO(out)))
        if len(parsed) < 2:
            return True, parsed[0] if parsed else [], \
                [], "выполнено, данных нет"
        return True, parsed[0], parsed[1:], "%d строк(и)" % (len(parsed) - 1)
    # mysql --batch: первая строка — заголовок колонок, ячейки через \t
    columns = lines[0].split("\t")
    rows = [ln.split("\t") for ln in lines[1:]]
    return True, columns, rows, "%d строк(и)" % len(rows)
