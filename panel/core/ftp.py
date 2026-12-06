# -*- coding: utf-8 -*-
"""FTP-аккаунты: виртуальные пользователи Pure-FTPd.

Аккаунты хранятся в state.json, применяются в
/etc/pure-ftpd/pureftpd.passwd + pureftpd.pdb. Пользователь получает
chroot в папку сайта (родитель public_html) и права www-data, поэтому
загруженные файлы сразу доступны PHP/nginx.

Пароли пишутся только в виде SHA-512 crypt (openssl passwd -6).
Удаление аккаунта не трогает файлы сайта.
"""
import os
import re
import secrets
import socket

from .. import utils
from ..context import CTX, run, have

FTP_PASSWD = "/etc/pure-ftpd/pureftpd.passwd"
FTP_PDB = "/etc/pure-ftpd/pureftpd.pdb"
FTP_CONF = "/etc/pure-ftpd/conf"
FTP_SERVICE = "pure-ftpd"
FTP_TLS_PEM = "/etc/ssl/private/pure-ftpd.pem"
PASSIVE_PORTS = "30000 30009"
PORT_LIST = ["21", "30000:30009"]

_LOGIN_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{2,31}$")


def _conf_path(key):
    """Путь к файлу настройки Pure-FTPd строго внутри FTP_CONF."""
    if not re.match(r"^[A-Za-z0-9]+$", key or ""):
        raise ValueError("некорректный параметр конфигурации")
    root = os.path.realpath(FTP_CONF)
    path = os.path.realpath(os.path.join(root, key))
    if os.path.dirname(path) != root:
        raise ValueError("путь вне конфигурации Pure-FTPd")
    return path


def _state():
    data = CTX.store.data.setdefault("ftp", {"accounts": []})
    if not isinstance(data, dict):
        data = {"accounts": []}
        CTX.store.data["ftp"] = data
    data.setdefault("accounts", [])
    return data


def _accounts():
    return _state()["accounts"]


def _find(acc_id):
    for a in _accounts():
        if a.get("id") == acc_id:
            return a
    return None


def _find_login(login):
    login = (login or "").strip().lower()
    for a in _accounts():
        if a.get("login") == login:
            return a
    return None


def _unit_active(unit):
    code, out, _ = run(["systemctl", "is-active", unit], timeout=8)
    return code == 0 and (out or "").strip() == "active"


def status():
    if CTX.demo:
        return {"installed": True, "active": True, "demo": True,
                "passive_ports": PASSIVE_PORTS, "accounts": len(_accounts()),
                "tls": True}
    installed = have("pure-ftpd") or os.path.exists("/usr/sbin/pure-ftpd")
    tls = False
    try:
        with open(_conf_path("TLS"), "r", encoding="utf-8") as f:
            tls = (f.read() or "").strip() not in ("", "0")
    except (OSError, ValueError):
        pass
    return {"installed": installed, "active": _unit_active(FTP_SERVICE),
            "demo": False, "passive_ports": PASSIVE_PORTS,
            "accounts": len(_accounts()), "tls": tls}


def _site_home(site):
    """Chroot-папка аккаунта: родитель public_html внутри /var/www."""
    docroot = site["docroot"]
    if not os.path.isabs(docroot):
        docroot = os.path.join(CTX.home, docroot)
    real = os.path.realpath(docroot)
    base = os.path.realpath(CTX.home if CTX.demo else CTX.www_root)
    if real != base and not real.startswith(base + os.sep):
        return ""
    parent = os.path.dirname(real.rstrip("/"))
    home = parent if os.path.basename(real) == "public_html" else real
    if home == base or not home.startswith(base + os.sep):
        return ""
    return home


def _uid_gid():
    code, out, _ = run(["id", "-u", "www-data"], timeout=8)
    uid = (out or "").strip() if code == 0 else "33"
    code, out, _ = run(["id", "-g", "www-data"], timeout=8)
    gid = (out or "").strip() if code == 0 else "33"
    return uid, gid


def _hash_password(password):
    """SHA-512 crypt через openssl (без интерактивного pure-pw)."""
    if CTX.demo:
        return "$6$demo$" + secrets.token_hex(16)
    salt = secrets.token_hex(8)
    # пароль через stdin, а не argv: иначе виден в ps/proc соседям
    code, out, err = run(["openssl", "passwd", "-6", "-salt", salt,
                          "-stdin"], input_text=password + "\n", timeout=15)
    if code == 0 and (out or "").startswith("$6$"):
        return out.strip()
    return ""


def _write_passwd():
    """Пересобирает текстовый файл паролей из state. (ok, error)."""
    if CTX.demo:
        return True, ""
    uid, gid = _uid_gid()
    lines = []
    for a in _accounts():
        login = a.get("login") or ""
        home = a.get("path") or ""
        pwhash = a.get("password_hash") or ""
        if not _LOGIN_RE.match(login) or not pwhash or not home:
            continue
        lines.append("%s:%s:%s:%s::%s:/bin/false"
                     % (login, pwhash, uid, gid, home))
    try:
        os.makedirs(os.path.dirname(FTP_PASSWD), exist_ok=True)
        tmp = FTP_PASSWD + ".hp-tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + ("\n" if lines else ""))
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, FTP_PASSWD)
    except OSError as e:
        return False, str(e)
    if not have("pure-pw"):
        return False, "pure-pw не найден — установите Pure-FTPd"
    code, out, err = run(["pure-pw", "mkdb", FTP_PDB, "-f", FTP_PASSWD],
                         as_root=True, timeout=60)
    if code != 0:
        return False, (err or out or "pure-pw mkdb: ошибка")[:300]
    # квоты (МБ) хранятся в puredb, не в текстовом passwd: обновляем
    # через usermod (пароль при этом не запрашивается)
    for a in _accounts():
        quota = int(a.get("quota_mb") or 0)
        if quota <= 0:
            continue
        code, out, err = run(
            ["pure-pw", "usermod", a["login"], "-f", FTP_PASSWD,
             "-N", str(quota), "-m"], as_root=True, timeout=30)
        if code != 0:
            return False, ("квота %s: %s"
                           % (a.get("login"),
                              (err or out or "ошибка")[:200]))
    return True, ""


def _write_conf(tls=False):
    """Конфигурация Pure-FTPd: только virtual users, chroot, порты."""
    if CTX.demo:
        return True, ""
    opts = {
        "PureDB": FTP_PDB,
        "PAMAuthentication": "no",
        "UnixAuthentication": "no",
        "ChrootEveryone": "yes",
        "NoAnonymous": "yes",
        "MaxClientsNumber": "30",
        "PassivePortRange": PASSIVE_PORTS,
    }
    if tls:
        opts["TLS"] = "1"
        opts["CertFile"] = FTP_TLS_PEM
    try:
        os.makedirs(FTP_CONF, exist_ok=True)
        for key, val in opts.items():
            with open(_conf_path(key), "w", encoding="utf-8") as f:
                f.write(val + "\n")
        if not tls:
            # выключаем ранее включённый FTPS, если сертификат не создался
            for key in ("TLS", "CertFile"):
                try:
                    os.remove(_conf_path(key))
                except OSError:
                    pass
        return True, ""
    except (OSError, ValueError) as e:
        return False, str(e)


def _ensure_tls():
    """Самоподписанный сертификат для FTPS (TLS на порту 21)."""
    if CTX.demo:
        return True, ""
    if os.path.exists(FTP_TLS_PEM):
        return True, ""
    if not have("openssl"):
        return False, "openssl не найден"
    host = socket.gethostname() or "localhost"
    code, out, _ = run(["hostname", "-f"], timeout=8)
    if code == 0 and (out or "").strip():
        host = (out or "").strip()
    key = "/etc/ssl/private/pure-ftpd.key"
    crt = "/etc/ssl/private/pure-ftpd.crt"
    code, out, err = run(
        ["openssl", "req", "-x509", "-nodes", "-newkey", "rsa:2048",
         "-keyout", key, "-out", crt, "-days", "3650",
         "-subj", "/CN=%s" % host], timeout=60, as_root=True)
    if code != 0:
        return False, (err or out or "не удалось создать сертификат")[:200]
    try:
        os.makedirs(os.path.dirname(FTP_TLS_PEM), exist_ok=True)
        with open(FTP_TLS_PEM, "wb") as dst:
            for p in (key, crt):
                with open(p, "rb") as src:
                    dst.write(src.read())
        os.chmod(FTP_TLS_PEM, 0o600)
        return True, ""
    except OSError as e:
        return False, str(e)


def _restart():
    if CTX.demo:
        return True, ""
    code, out, err = run(["systemctl", "restart", FTP_SERVICE],
                         as_root=True, timeout=60)
    if code != 0:
        return False, (err or out or "не удалось перезапустить pure-ftpd")[:300]
    return True, ""


def _apply():
    tls, tls_err = _ensure_tls()
    okc, err = _write_conf(tls)
    if not okc:
        return False, err
    okc, err = _write_passwd()
    if not okc:
        return False, err
    okc, err = _restart()
    if okc:
        if not tls and tls_err:
            return True, ("FTPS недоступен (%s); FTP работает без TLS"
                          % tls_err)
        return True, ""
    # FTPS мог не подняться из-за сертификата/опции: безопасно
    # возвращаемся к обычному FTP, чтобы не оставить службу лежать.
    # Это предупреждение, а не отказ: аккаунт должен создаться.
    if tls:
        _write_conf(False)
        okc2, err2 = _restart()
        if okc2:
            return True, ("FTPS не включился (%s); FTP работает без TLS"
                          % tls_err if tls_err else
                          "FTPS не включился; FTP работает без TLS")
        return False, err2
    return False, err


def list_all():
    """Аккаунты + сайты для выбора."""
    sites = []
    for s in CTX.store.data.get("sites", []):
        home = _site_home(s)
        if not home:
            continue
        sites.append({"id": s["id"], "domain": s["domain"],
                      "home": home})
    rows = []
    for a in _accounts():
        sites_used = [x for x in sites if x["id"] == a.get("site_id")]
        row = {k: v for k, v in a.items() if k != "password_hash"}
        row.update({"site_domain": (sites_used[0]["domain"]
                                    if sites_used else ""),
                    "home_exists": bool(a.get("path") and
                                       os.path.isdir(a["path"]))})
        rows.append(row)
    return {"accounts": rows, "sites": sites, "status": status(),
            "ports": PORT_LIST}


def save_account(body):
    """Создать/изменить аккаунт. (ok, message)."""
    acc_id = str(body.get("id") or "").strip()
    login = str(body.get("login") or "").strip().lower()
    if not _LOGIN_RE.match(login):
        return False, ("логин: 3–32 символа, латиница/цифры, начинается "
                       "с буквы или цифры, допустимы . _ -")
    try:
        site_id = int(body.get("site_id") or 0)
    except (TypeError, ValueError):
        return False, "выберите сайт"
    site = CTX.store.find_site(site_id)
    if not site:
        return False, "сайт не найден"
    home = _site_home(site)
    if not home:
        return False, ("папка сайта вне %s — FTP-доступ для этого сайта "
                       "недоступен" % CTX.www_root)
    try:
        quota = int(body.get("quota_mb") or 0)
    except (TypeError, ValueError):
        return False, "некорректный размер квоты"
    if not (0 <= quota <= 102400):
        return False, "квота: 0 (без ограничения) — 102400 МБ"
    password = str(body.get("password") or "")
    before = [dict(a) for a in _accounts()]
    if acc_id:
        acc = _find(acc_id)
        if not acc:
            return False, "аккаунт не найден"
        other = _find_login(login)
        if other and other is not acc:
            return False, "такой логин уже существует"
        if password:
            if len(password) < 8:
                return False, "пароль слишком короткий — минимум 8 символов"
            h = _hash_password(password)
            if not h:
                return False, "не удалось захешировать пароль"
            acc["password_hash"] = h
        acc.update({"login": login, "site_id": site_id,
                    "domain": site["domain"], "path": home,
                    "quota_mb": quota})
    else:
        if _find_login(login):
            return False, "такой логин уже существует"
        if len(password) < 8:
            return False, "пароль слишком короткий — минимум 8 символов"
        h = _hash_password(password)
        if not h:
            return False, "не удалось захешировать пароль"
        _accounts().append({
            "id": secrets.token_hex(6), "login": login,
            "site_id": site_id, "domain": site["domain"], "path": home,
            "quota_mb": quota, "password_hash": h,
            "created": utils.now_str(),
        })
    okc, err = _apply()
    if not okc:
        _state()["accounts"][:] = before
        try:
            _apply()  # вернуть файлы Pure-FTPd к прежнему списку
        except Exception:  # noqa: BLE001
            pass
        return False, "не применено: %s" % err
    msg = "аккаунт %s сохранён" % login
    if err:
        msg += "; " + err
    return True, msg


def delete_account(acc_id):
    acc = _find(acc_id)
    if not acc:
        return False, "аккаунт не найден"
    before = [dict(a) for a in _accounts()]
    _accounts().remove(acc)
    okc, err = _apply()
    if not okc:
        _state()["accounts"][:] = before
        try:
            _apply()
        except Exception:  # noqa: BLE001
            pass
        return False, "не применено: %s" % err
    msg = "аккаунт %s удалён" % acc.get("login")
    if err:
        msg += "; " + err
    return True, msg


def open_ports():
    """Открывает 21/tcp и пассивный диапазон в ufw (по кнопке)."""
    from . import services
    errors = []
    for port in PORT_LIST:
        okc, err = services.firewall_add(port, "allow", "tcp",
                                         "HostPanel FTP")
        if not okc:
            errors.append("%s: %s" % (port, err))
    if errors:
        return False, "; ".join(errors)
    return True, "порты FTP открыты (21/tcp, %s/tcp)" % PASSIVE_PORTS


def accounts_for_site(site_id):
    return [a for a in _accounts() if a.get("site_id") == site_id]
