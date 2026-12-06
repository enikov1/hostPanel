# -*- coding: utf-8 -*-
"""SFTP-аккаунты: системные пользователи с chroot в папку сайта.

Пользователи входят в группу hostpanel-sftp; для неё в sshd_config
добавляется только Match-блок (chroot + internal-sftp). Обычный SSH
(root и другие пользователи) не затрагивается. Перед reload выполняется
sshd -t; при ошибке конфиг откатывается.
"""
import os
import re
import secrets
import stat

from .. import utils
from ..context import CTX, run, have
from . import ftp

SSHD_CONF = "/etc/ssh/sshd_config"
GROUP = "hostpanel-sftp"
MARK_B = "# HostPanel SFTP begin"
MARK_E = "# HostPanel SFTP end"
LOGIN_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{2,28}$")


def _state():
    data = CTX.store.data.setdefault("sftp", {"accounts": []})
    if not isinstance(data, dict):
        data = {"accounts": []}
        CTX.store.data["sftp"] = data
    data.setdefault("accounts", [])
    return data


def _accounts():
    return _state()["accounts"]


def accounts_for_site(site_id):
    return [a for a in _accounts() if a.get("site_id") == site_id]


def _snapshot_tree(root):
    """Владелец/права всех элементов дерева — для отката при ошибке."""
    snap = []
    if not os.path.isdir(root):
        return snap
    for cur, dirs, files in os.walk(root):
        for path in [cur] + [os.path.join(cur, x) for x in dirs + files]:
            if os.path.islink(path):
                continue
            try:
                st = os.stat(path)
            except OSError:
                continue
            snap.append((path, st.st_uid, st.st_gid,
                         stat.S_IMODE(st.st_mode)))
    return snap


def _restore_tree(snap):
    if not hasattr(os, "chown"):
        return
    for path, uid, gid, mode in snap:
        try:
            os.chown(path, uid, gid)
            os.chmod(path, mode)
        except OSError:
            pass


def _find(acc_id):
    return next((a for a in _accounts() if a.get("id") == acc_id), None)


def _system_login(login):
    return "hp_" + login


def _unit_active(unit):
    code, out, _ = run(["systemctl", "is-active", unit], timeout=8)
    return code == 0 and (out or "").strip() == "active"


def status():
    if CTX.demo:
        return {"installed": True, "active": True, "demo": True,
                "accounts": len(_accounts())}
    installed = have("sshd") or have("ssh")
    return {"installed": installed, "active": _unit_active("ssh") or
            _unit_active("sshd"), "demo": False,
            "accounts": len(_accounts())}


def _home(site):
    home = ftp._site_home(site)
    if not home:
        return ""
    # chroot в родителя public_html; если public_html нет — не даём доступ
    if os.path.basename(home.rstrip("/")) == "public_html":
        return ""
    if not os.path.isdir(os.path.join(home, "public_html")):
        return ""
    return home


def _ensure_group():
    code, _, _ = run(["getent", "group", GROUP], timeout=8)
    if code != 0:
        run(["groupadd", GROUP], as_root=True, timeout=20)


def _ensure_sshd():
    """Добавляет Match-блок один раз и проверяет sshd -t."""
    try:
        with open(SSHD_CONF, "r", encoding="utf-8") as f:
            text = f.read()
    except OSError as e:
        return False, str(e)
    if MARK_B in text and MARK_E in text:
        return True, ""
    block = (MARK_B + "\n"
             "Match Group %s\n"
             "    ChrootDirectory %%h\n"
             "    ForceCommand internal-sftp\n"
             "    AllowTcpForwarding no\n"
             "    X11Forwarding no\n"
             "    PermitTunnel no\n"
             "    PasswordAuthentication yes\n"
             % GROUP + MARK_E + "\n")
    backup = SSHD_CONF + ".hp-bak"
    try:
        import shutil
        shutil.copy(SSHD_CONF, backup)
        with open(SSHD_CONF, "a", encoding="utf-8") as f:
            f.write("\n" + block)
    except OSError as e:
        return False, str(e)
    code, out, err = run(["sshd", "-t"], as_root=True, timeout=30)
    if code != 0:
        try:
            import shutil
            shutil.copy(backup, SSHD_CONF)
        except OSError:
            pass
        return False, (err or out or "sshd -t: ошибка")[:300]
    for unit in ("ssh", "sshd"):
        if run(["systemctl", "reload", unit], as_root=True,
               timeout=30)[0] == 0:
            break
    return True, ""


def list_all():
    sites = []
    for s in CTX.store.data.get("sites", []):
        h = _home(s)
        if h:
            sites.append({"id": s["id"], "domain": s["domain"], "home": h})
    rows = []
    for a in _accounts():
        rows.append({k: v for k, v in a.items() if k != "password"})
    return {"accounts": rows, "sites": sites, "status": status()}


def save_account(body):
    acc_id = str(body.get("id") or "")
    login = str(body.get("login") or "").strip().lower()
    if not LOGIN_RE.match(login):
        return False, ("логин: 3–28 символов, латиница/цифры, начинается "
                       "с буквы или цифры, допустимы . _ -")
    try:
        site_id = int(body.get("site_id") or 0)
    except (TypeError, ValueError):
        return False, "выберите сайт"
    site = CTX.store.find_site(site_id)
    if not site:
        return False, "сайт не найден"
    home = _home(site)
    if not home:
        return False, "у сайта нет папки public_html — SFTP недоступен"
    password = str(body.get("password") or "")
    if len(password) < 8:
        return False, "пароль короче 8 символов"
    if any(c in password for c in ":\r\n:\x00"):
        return False, "пароль содержит недопустимые символы"
    if CTX.demo:
        return True, "демо: SFTP-аккаунт сохранён"
    sys_login = _system_login(login)
    code, _, _ = run(["id", sys_login], timeout=8)
    if acc_id:
        acc = _find(acc_id)
        if not acc:
            return False, "аккаунт не найден"
        if acc.get("login") != login:
            return False, "логин нельзя менять — создайте новый аккаунт"
        code, _, err = run(["chpasswd"], as_root=True, timeout=30,
                           input_text="%s:%s\n" % (sys_login, password))
        if code != 0:
            return False, (err or "chpasswd: ошибка")[:300]
        return True, "пароль SFTP %s изменён" % sys_login
    if code == 0:
        return False, "пользователь %s уже существует" % sys_login
    _ensure_group()
    snap = _snapshot_tree(home)
    try:
        os.makedirs(home, exist_ok=True)
        run(["chown", "root:root", home], as_root=True, timeout=15)
        run(["chmod", "755", home], as_root=True, timeout=15)
        pub = os.path.join(home, "public_html")
        run(["chmod", "-R", "g+rwX", pub], as_root=True, timeout=120)
      # setgid на каталоги, чтобы новые файлы наследовали группу
        for root, dirs, _files in os.walk(pub):
            for d in dirs:
                run(["chmod", "g+s", os.path.join(root, d)], as_root=True,
                    timeout=10)
    except OSError as e:
        _restore_tree(snap)
        return False, str(e)
    code, out, err = run(
        ["useradd", "-M", "-d", home, "-g", "www-data", "-G", GROUP,
         "-s", "/usr/sbin/nologin", sys_login],
        as_root=True, timeout=30)
    if code != 0:
        _restore_tree(snap)
        return False, (err or out or "useradd: ошибка")[:300]
    code, _, err = run(["chpasswd"], as_root=True, timeout=30,
                       input_text="%s:%s\n" % (sys_login, password))
    if code != 0:
        run(["userdel", sys_login], as_root=True, timeout=30)
        _restore_tree(snap)
        return False, (err or "chpasswd: ошибка")[:300]
    okc, errm = _ensure_sshd()
    if not okc:
        run(["userdel", sys_login], as_root=True, timeout=30)
        _restore_tree(snap)
        return False, "sshd не изменён: %s" % errm
    _accounts().append({
        "id": secrets.token_hex(6), "login": login,
        "system_login": sys_login, "site_id": site_id,
        "domain": site["domain"], "path": home,
        "created": utils.now_str(),
    })
    CTX.store.save()
    CTX.store.log_action("SFTP: создан %s (%s)" % (sys_login, site["domain"]))
    return True, "SFTP-аккаунт %s создан" % sys_login


def delete_account(acc_id):
    acc = _find(acc_id)
    if not acc:
        return False, "аккаунт не найден"
    if CTX.demo:
        _accounts().remove(acc)
        CTX.store.save()
        return True, "демо: аккаунт удалён"
    sys_login = acc.get("system_login") or ""
    code, _out, err = run(["userdel", sys_login], as_root=True,
                          timeout=30)
    if code != 0:
        low = (err or "").lower()
        # пользователя уже нет — запись в state всё равно убираем
        if "does not exist" not in low and "не существует" not in low:
            return False, ("не удалось удалить системного пользователя "
                           "%s: %s" % (sys_login, (err or "")[:200]))
    _accounts().remove(acc)
    CTX.store.save()
    CTX.store.log_action("SFTP: удалён %s" % sys_login)
    return True, "SFTP-аккаунт %s удалён" % sys_login
