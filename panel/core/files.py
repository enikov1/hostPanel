# -*- coding: utf-8 -*-
"""Файловый менеджер: операции над файлами с проверкой допустимости путей."""
import datetime as dt
import mimetypes
import os
from pathlib import Path
try:
    import pwd            # Linux: имена владельцев файлов
except ImportError:       # демо на другой ОС — владелец остаётся числом
    pwd = None
import shutil
import stat as statmod
import tarfile
import zipfile

from .. import config
from .. import utils
from ..context import CTX, fm_allowed, run

TEXT_EXT = (".txt", ".log", ".conf", ".json", ".yaml", ".yml", ".xml",
            ".html", ".htm", ".css", ".js", ".php", ".py", ".sh", ".sql",
            ".ini", ".env", ".htaccess", ".md", ".csv", ".toml", ".service",
            ".cnf")


def is_link(path):
    """Симлинк или Windows junction (islink() junction не всегда ловит)."""
    try:
        if os.path.islink(path):
            return True
        if hasattr(os.path, "isjunction") and os.path.isjunction(path):
            return True
    except OSError:
        pass
    return False


def _entry_stat(full, name):
    st = os.lstat(full)
    is_dir = statmod.S_ISDIR(st.st_mode)
    is_link = statmod.S_ISLNK(st.st_mode)
    target = ""
    if is_link:
        try:
            target = os.readlink(full)
        except OSError:
            target = "?"
    try:
        owner = pwd.getpwuid(st.st_uid).pw_name if pwd else str(st.st_uid)
    except KeyError:
        owner = str(st.st_uid)
    ext = os.path.splitext(name)[1].lower()
    editable = (not is_dir and st.st_size <= config.EDITOR_MAX_FILE and
                (ext in TEXT_EXT or ext == "" or ext == "." + name.lstrip(".")))
    return {"name": name + ("/" if is_dir else ""),
            "type": "dir" if is_dir else "link" if is_link else "file",
            "size": 0 if is_dir else st.st_size,
            "mtime": dt.datetime.fromtimestamp(st.st_mtime).strftime(
                "%Y-%m-%d %H:%M"),
            "perms": statmod.filemode(st.st_mode),
            "octal": format(statmod.S_IMODE(st.st_mode), "o").zfill(3),
            "owner": owner, "target": target, "editable": bool(editable)}


def list_dir(path):
    full = os.path.realpath(path)
    if not os.path.exists(full):
        return None, "путь не найден"
    if not os.path.isdir(full):
        return None, "это не папка"
    items = []
    try:
        for name in os.listdir(full):
            if name in (".", ".."):
                continue
            try:
                items.append(_entry_stat(os.path.join(full, name), name))
            except OSError:
                continue
    except PermissionError:
        return None, "отказано в доступе"
    items.sort(key=lambda x: (x["type"] != "dir", x["name"].lower()))
    parent = os.path.dirname(full) if full != "/" else ""
    return {"path": full, "parent": parent, "items": items}, ""


def _www_path(raw):
    """Путь внутри /var/www (после resolve) или None.

    is_relative_to + проверка частей исключают ../ и выход за корень.
    """
    if CTX.demo:
        return None
    try:
        root = Path(config.WWW_ROOT).resolve()
        p = Path(raw).resolve()
        if not p.is_relative_to(root):
            return None
        if ".." in p.relative_to(root).parts:
            return None
        if not fm_allowed(str(p)):
            return None
        return p
    except (OSError, ValueError):
        return None


def _fix_owner(raw):
    p = _www_path(raw)
    if p is not None:
        run(["chown", "-R", "www-data:www-data", str(p)],
            as_root=True, timeout=60)


def mkdir(path):
    p = Path(path).resolve()
    if not fm_allowed(str(p)):
        return False, "путь недоступен"
    try:
        p.mkdir(parents=True, exist_ok=True)
        _fix_owner(str(p))
        return True, ""
    except OSError as e:
        return False, str(e)


def save(path, content):
    p = Path(path).resolve()
    if not fm_allowed(str(p)):
        return False, "путь недоступен"
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
        _fix_owner(str(p))
        return True, ""
    except OSError as e:
        return False, str(e)


def read(path):
    try:
        if os.path.getsize(path) > config.EDITOR_MAX_FILE:
            return None, "файл слишком большой для редактора (>1,5 МБ)"
        text = utils.read_text_file(path)
        if text is None:
            return None, "двоичный файл — предпросмотр недоступен"
        return text, ""
    except OSError as e:
        return None, str(e)


def delete(path):
    full = os.path.realpath(path)
    # запрещаем удалять корень ФС (на любой ОС: "/", "C:\")
    drive, tail = os.path.splitdrive(full)
    if tail in ("", "/", "\\"):
        return False, "нельзя удалить корень"
    try:
        if os.path.isdir(full) and not os.path.islink(full):
            shutil.rmtree(full)
        else:
            os.remove(full)
        return True, ""
    except OSError as e:
        return False, str(e)


def rename(src, new_name):
    new_name = os.path.basename(new_name.replace("/", "").replace("\\", ""))
    if not new_name or new_name in (".", ".."):
        return False, "некорректное имя"
    try:
        dst = os.path.join(os.path.dirname(os.path.realpath(src)), new_name)
        os.rename(src, dst)
        return True, os.path.basename(dst)
    except OSError as e:
        return False, str(e)


def chmod(path, octal):
    try:
        os.chmod(path, int(octal, 8))
        return True, ""
    except (OSError, ValueError) as e:
        return False, str(e)


def download_info(path):
    full = os.path.realpath(path)
    if not os.path.isfile(full):
        return None
    mime = mimetypes.guess_type(full)[0] or "application/octet-stream"
    return {"path": full, "size": os.path.getsize(full), "mime": mime,
            "name": os.path.basename(full)}


def move(src, dest_dir):
    """Перемещение файла/папки в другую папку (drag&drop проводника)."""
    base = os.path.basename(src.rstrip("/"))
    dest = os.path.join(dest_dir, base)
    real_src = os.path.realpath(src)
    real_dest = os.path.realpath(dest_dir)
    # нельзя перемещать папку внутрь самой себя или своего потомка
    if real_dest == real_src or real_dest.startswith(real_src + os.sep):
        return False, "нельзя переместить папку внутрь самой себя"
    if os.path.exists(dest):
        return False, "в папке уже есть объект с именем " + base
    try:
        shutil.move(src, dest)
        _fix_owner(dest)
        return True, dest
    except OSError as e:
        return False, str(e)


def copy_tree_safe(src_root, dst_root):
    """Копия дерева с отказом от симлинков.

    Код сайта/PHP может создать в docroot ссылку на /etc или state.json;
    shutil.copytree(symlinks=False) следует таким ссылкам и выносит
    root-файлы в новый docroot. Здесь ссылки пропускаются, а их список
    возвращается вызывающему для предупреждения.
    """
    skipped = []

    def walk(src, dst):
        os.makedirs(dst, exist_ok=True)
        with os.scandir(src) as it:
            for entry in it:
                sp = entry.path
                dp = os.path.join(dst, entry.name)
                try:
                    st = entry.stat(follow_symlinks=False)
                except OSError:
                    continue
                if is_link(sp):
                    skipped.append(os.path.relpath(sp, src_root))
                elif statmod.S_ISDIR(st.st_mode):
                    walk(sp, dp)
                elif statmod.S_ISREG(st.st_mode):
                    try:
                        shutil.copy2(sp, dp, follow_symlinks=False)
                    except OSError:
                        skipped.append(os.path.relpath(sp, src_root))

    walk(src_root, dst_root)
    return skipped


def copy(src, dest_dir):
    """Копирование файла/папки в другую папку."""
    base = os.path.basename(src.rstrip("/"))
    dest = os.path.join(dest_dir, base)
    real_src = os.path.realpath(src)
    real_dest = os.path.realpath(dest_dir)
    # нельзя копировать папку в саму себя или в своего потомка: copytree
    # в этом случае рекурсивно копирует создаваемое дерево до ENAMETOOLONG
    if os.path.isdir(real_src) and \
            (real_dest == real_src or real_dest.startswith(real_src + os.sep)):
        return False, "нельзя копировать папку внутрь самой себя"
    if os.path.exists(dest):
        return False, "в папке уже есть объект с именем " + base
    if is_link(src):
        return False, "копирование симлинков отключено"
    try:
        if os.path.isdir(src):
            skipped = copy_tree_safe(src, dest)
            if skipped:
                return True, ("%s (пропущено симлинков: %d)"
                              % (dest, len(skipped)))
        else:
            shutil.copy2(src, dest)
        _fix_owner(dest)
        return True, dest
    except OSError as e:
        return False, str(e)


def extract(path):
    """Распаковка zip/tar.gz/tgz/tar рядом с архивом (с защитой от zip-slip)."""
    full = os.path.realpath(path)
    d = os.path.dirname(full)
    base = os.path.splitext(os.path.basename(full))[0]
    if base.endswith(".tar"):
        base = base[:-4]
    dest = os.path.join(d, base)
    n = 1
    while os.path.exists(dest):
        dest = os.path.join(d, "%s-%d" % (base, n))
        n += 1
    try:
        os.makedirs(dest)
        if zipfile.is_zipfile(full):
            with zipfile.ZipFile(full) as z:
                for member in z.infolist():
                    target = os.path.realpath(
                        os.path.join(dest, member.filename))
                    if not (target == dest or
                            target.startswith(dest + os.sep)):
                        raise ValueError("небезопасное имя в архиве: %s"
                                         % member.filename)
                    if statmod.S_ISLNK((member.external_attr >> 16)
                                       & 0o170000):
                        raise ValueError("симлинк в архиве: %s"
                                         % member.filename)
                z.extractall(dest)
        else:
            with tarfile.open(full, "r:*") as t:
                base_dest = os.path.realpath(dest)
                members = []
                for m in t.getmembers():
                    if not (m.isfile() or m.isdir()):
                        continue  # симлинки/устройства не распаковываем
                    if os.path.isabs(m.name) or ".." in m.name:
                        raise ValueError("небезопасное имя в архиве: %s"
                                         % m.name)
                    target = os.path.realpath(
                        os.path.join(dest, m.name))
                    if not (target == base_dest or
                            target.startswith(base_dest + os.sep)):
                        raise ValueError("небезопасное имя в архиве: %s"
                                         % m.name)
                    members.append(m)
                try:
                    # filter="data" режет симлинки/ devices/ absolute-пути
                    t.extractall(dest, members=members, filter="data")
                except TypeError:  # Python < 3.12 без параметра filter
                    t.extractall(dest, members=members)
        _fix_owner(dest)
        return True, dest
    except (OSError, ValueError, tarfile.TarError,
            zipfile.BadZipFile) as e:
        shutil.rmtree(dest, ignore_errors=True)
        return False, str(e)


def zip_paths(paths, dest):
    try:
        if dest.lower().endswith((".tar.gz", ".tgz", ".tar")):
            with tarfile.open(
                    dest, "w:gz" if not dest.endswith(".tar") else "w") as t:
                for p in paths:
                    t.add(p, arcname=os.path.basename(p))
        else:
            if not dest.lower().endswith(".zip"):
                dest += ".zip"
            with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as z:
                for p in paths:
                    if is_link(p):
                        continue  # не вытаскиваем содержимое ссылок наружу
                    if os.path.isdir(p):
                        for root, _dirs, files in os.walk(p):
                            for fn in files:
                                fp = os.path.join(root, fn)
                                if is_link(fp):
                                    continue
                                z.write(fp, os.path.relpath(
                                    fp, os.path.dirname(p)))
                    else:
                        z.write(p, os.path.basename(p))
        _fix_owner(dest)
        return True, dest
    except (OSError, tarfile.TarError, zipfile.BadZipFile) as e:
        return False, str(e)


def upload(dest_dir, filename, data):
    """Сохраняет загруженный файл. Имя очищается, путь проверяется."""
    fname = os.path.basename(filename.replace("\\", "/"))
    if not fname or fname in (".", ".."):
        return False, "некорректное имя файла"
    dest = (Path(dest_dir) / fname).resolve()
    if not fm_allowed(str(dest)):
        return False, "путь недоступен"
    try:
        dest.write_bytes(data)
        _fix_owner(str(dest))
        return True, fname
    except OSError as e:
        return False, str(e)
