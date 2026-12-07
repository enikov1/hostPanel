# -*- coding: utf-8 -*-
"""Почта: виртуальные домены и ящики (Postfix + Dovecot + Mailutils).

Схема (как в небольших VPS-панелях):
  * Postfix — приём/отправка SMTP (25, 587 submission), виртуальные
    домены (/etc/postfix/vmailbox_domains) и ящики-Maildir
    (/etc/postfix/vmailbox → /var/vmail/домен/ящик/);
  * Dovecot — IMAP/POP3 и SMTP-авторизация (SASL-сокет private/auth),
    пароли (SHA512-CRYPT) в /etc/dovecot/users;
  * Mailutils — команда mail для отправки и теста доставки.

Все операции идемпотентны и выполняются от root (рабочий режим панели).
"""
import copy
import os
import re
import shutil
import time
from pathlib import Path

from ..context import CTX, run, have
from .. import utils

VMAIL_USER = "vmail"
VMAIL_HOME = "/var/vmail"
DOVECOT_USERS = "/etc/dovecot/users"
POSTFIX_DOMAINS = "/etc/postfix/vmailbox_domains"
POSTFIX_VMAILBOX = "/etc/postfix/vmailbox"
DOVECOT_CONF = "/etc/dovecot/conf.d/99-hostpanel.conf"
DOVECOT_QUOTA_CONF = "/etc/dovecot/conf.d/99-hostpanel-quota.conf"
DOVECOT_LMTP_CONF = "/etc/dovecot/conf.d/99-hostpanel-lmtp.conf"
POSTFIX_ALIASES = "/etc/postfix/vmail_aliases"

_DOMAIN_RE = (r"^[a-z0-9]([a-z0-9\-]{0,61}[a-z0-9])?"
              r"(\.[a-z0-9]([a-z0-9\-]{0,61}[a-z0-9])?)+$")
_EMAIL_RE = r"^[a-z0-9_\-.]{1,64}@[a-z0-9.\-]{3,255}$"


def _email_safe(email):
    """Полная проверка адреса ящика. Локальная часть строит путь
    Maildir (/var/vmail/<домен>/<локал>) — '.' и '..' должны быть
    исключены, иначе '.'/'..' проходят символьный класс и удаление
    «ящика» способно стереть /var/vmail целиком (path traversal)."""
    if not re.match(_EMAIL_RE, email or ""):
        return False
    local = email.partition("@")[0]
    if local in ("", ".", "..") or ".." in local or \
            local.startswith(".") or local.endswith("."):
        return False
    return True


# ------------------------------------------------------------- состояние ---
def _state():
    data = CTX.store.data.setdefault(
        "mail", {"domains": [], "mailboxes": []})
    data.setdefault("domains", [])
    data.setdefault("mailboxes", [])
    data.setdefault("aliases", [])
    return data


def _unit_active(unit):
    code, out, _ = run(["systemctl", "is-active", unit], timeout=10)
    return code == 0 and out.strip() == "active"


def status():
    """Состояние почтового стека для страницы «Почта»."""
    data = _state()
    if CTX.demo:
        return {"installed": False, "postfix_installed": False,
                "dovecot_installed": False, "mailutils_installed": False,
                "postfix_active": False, "dovecot_active": False,
                "domains": 0, "mailboxes": 0, "server_ips": []}
    ips = []
    code, out, _ = run(["hostname", "-I"], timeout=10)
    if code == 0:
        ips = (out or "").split()
    return {"installed": have("postconf") and have("dovecot"),
            "postfix_installed": have("postconf"),
            "dovecot_installed": have("dovecot"),
            "mailutils_installed": have("mail"),
            "postfix_active": _unit_active("postfix"),
            "dovecot_active": _unit_active("dovecot"),
            "domains": len(data["domains"]),
            "mailboxes": len(data["mailboxes"]),
            "server_ips": ips}


def list_all():
    data = _state()
    for m in data["mailboxes"]:
        m.setdefault("quota_mb", 0)
    return {"domains": data["domains"], "mailboxes": data["mailboxes"],
            "aliases": data.get("aliases", [])}


def _quota_block():
    """Конфиг Dovecot для квот (2.3). Для 2.4 синтаксис другой — не
    включаем, чтобы не сломать существующую почту."""
    return """# HostPanel: квоты почтовых ящиков
mail_plugins = $mail_plugins quota

protocol imap {
  mail_plugins = $mail_plugins imap_quota
}

plugin {
  quota = maildir:User quota
}
"""


def _quota_conf_write(enabled):
    try:
        if enabled:
            _write(DOVECOT_QUOTA_CONF, _quota_block(), mode=0o644)
        else:
            try:
                os.remove(DOVECOT_QUOTA_CONF)
            except OSError:
                pass
        return True, ""
    except OSError as e:
        return False, str(e)


def _quota_conf_ok():
    if not have("doveconf"):
        return True, ""
    code, out, err = run(["doveconf", "-n"], timeout=30)
    if code == 0:
        return True, ""
    return False, (err or out or "doveconf: ошибка конфигурации")[:300]


def _quota_line_email(line):
    return line.split(":", 1)[0]


def _line_with_quota(line, quota_mb):
    """Добавляет/заменяет userdb_quota_rule в строке passwd-file."""
    parts = line.split(":", 7)
    base = ":".join(parts[:7])
    if quota_mb and quota_mb > 0:
        return base + ":userdb_quota_rule=*:storage=%dM" % quota_mb
    return base + ":"


# ------------------------------------------------------------ инфраструктура
def _write_domains_map(domains):
    """Карта виртуальных доменов: postmap требует «ключ значение»,
    поэтому каждому домену присваиваем произвольное значение."""
    _write(POSTFIX_DOMAINS,
           "".join("%s ok\n" % d for d in domains))


def _read(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return f.read()
    except OSError:
        return ""


def _write(path, text, mode=0o644):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    try:
        os.chmod(path, mode)
    except OSError:
        pass


def _vmail_uid():
    code, out, _ = run(["id", "-u", VMAIL_USER], timeout=10)
    return (out or "").strip() or "5000"


def _master_cf_submission():
    """Включает службу submission (SMTP 587 c авторизацией) в master.cf."""
    path = "/etc/postfix/master.cf"
    text = _read(path)
    if not text:
        return
    if "hostpanel-submission" in text or \
            re.search(r"^submission\s+inet", text, re.M):
        return
    block = ("# hostpanel-submission: SMTP 587 с авторизацией (добавлено "
             "панелью)\n"
             "submission inet n       -       y       -       -       smtpd\n"
             "  -o syslog_name=postfix/submission\n"
             "  -o smtpd_sasl_auth_enable=yes\n"
             "  -o smtpd_client_restrictions=permit_sasl_authenticated,"
             "reject\n"
             "  -o smtpd_relay_restrictions=permit_sasl_authenticated,"
             "reject\n"
             "  -o smtpd_recipient_restrictions=permit_sasl_authenticated,"
             "reject\n")
    with open(path, "a", encoding="utf-8") as f:
        f.write("\n" + block)


def _dovecot_version():
    """(major, minor) Dovecot или (2, 3) если версию узнать не удалось."""
    code, out, _ = run(["dovecot", "--version"], timeout=15)
    m = re.search(r"(\d+)\.(\d+)", out or "")
    if code != 0 or not m:
        return (2, 3)
    return (int(m.group(1)), int(m.group(2)))


def _dovecot_conf():
    ver = _dovecot_version()
    common = """
service auth {
  unix_listener /var/spool/postfix/private/auth {
    mode = 0660
    user = postfix
    group = postfix
  }
}
""" % {}
    if ver >= (2, 4):
        # Синтаксис Dovecot 2.4: имя секции = драйвер, параметры —
        # именованные настройки. mail_path = %{home} — из /etc/dovecot/users.
        return """# HostPanel: виртуальные почтовые ящики в /var/vmail
# (перечитывается последним, переопределяет значения из 10-*.conf;
# в Dovecot 2.4 INBOX по умолчанию ищется в /var/mail (mbox) —
# без переопределения mail_inbox_path SELECT INBOX падает с EACCES)
mail_driver = maildir
mail_path = %%{home}
mail_inbox_path = %%{home}
mail_privileged_group = %(vmail)s
first_valid_uid = %(uid)s

passdb passwd-file {
  default_password_scheme = SHA512-CRYPT
  auth_username_format = %%{user}
  passwd_file_path = /etc/dovecot/users
}
userdb passwd-file {
  auth_username_format = %%{user}
  passwd_file_path = /etc/dovecot/users
}
""" % {"vmail": VMAIL_USER, "uid": _vmail_uid()} + common
    # Dovecot 2.3 (Debian 12, Ubuntu 22.04/24.04): старый синтаксис,
    # новые ключи 2.4 (mail_driver/mail_path/passwd_file_path) там
    # неизвестны и роняют запуск службы
    return """# HostPanel: виртуальные почтовые ящики в /var/vmail (Dovecot 2.3)
mail_location = maildir:%%h
mail_privileged_group = %(vmail)s
first_valid_uid = %(uid)s

passdb {
  driver = passwd-file
  args = scheme=SHA512-CRYPT username_format=%%u /etc/dovecot/users
}
userdb {
  driver = passwd-file
  args = username_format=%%u /etc/dovecot/users
}
""" % {"vmail": VMAIL_USER, "uid": _vmail_uid()} + common


def _ensure_infra():
    """vmail-пользователь, настройки postfix/dovecot (идемпотентно)."""
    code, _, _ = run(["id", VMAIL_USER], timeout=10)
    if code != 0:
        run(["useradd", "-r", "-M", "-d", VMAIL_HOME,
             "-s", "/usr/sbin/nologin", VMAIL_USER],
            as_root=True, timeout=30)
    os.makedirs(VMAIL_HOME, exist_ok=True)
    run(["chown", "-R", "%s:%s" % (VMAIL_USER, VMAIL_USER), VMAIL_HOME],
        as_root=True, timeout=60)

    if have("postconf"):
        uid = _vmail_uid()
        # сохраняем существующие карты алиасов администратора и добавляем
        # свою (повторный вызов не дублирует путь)
        alias_map = "hash:%s" % POSTFIX_ALIASES
        _c, _cur, _e = run(["postconf", "-h", "virtual_alias_maps"],
                           timeout=10)
        cur_alias = (_cur or "").strip()
        if alias_map not in cur_alias:
            cur_alias = (cur_alias + " " + alias_map).strip() \
                if cur_alias else alias_map
        run(["postconf", "-e",
             "virtual_mailbox_domains = hash:%s" % POSTFIX_DOMAINS,
             "virtual_mailbox_base = %s" % VMAIL_HOME,
             "virtual_mailbox_maps = hash:%s" % POSTFIX_VMAILBOX,
             "virtual_uid_maps = static:%s" % uid,
             "virtual_gid_maps = static:%s" % uid,
             "virtual_minimum_uid = 100",
             "mydestination = localhost",
             "smtpd_sasl_type = dovecot",
             "smtpd_sasl_path = private/auth",
             "smtpd_sasl_auth_enable = yes",
             "smtpd_tls_auth_only = no",
             "smtpd_recipient_restrictions = permit_sasl_authenticated, "
             "permit_mynetworks, reject_unauth_destination",
             "virtual_alias_maps = %s" % cur_alias],
            as_root=True, timeout=60)
        for path in (POSTFIX_DOMAINS, POSTFIX_VMAILBOX, POSTFIX_ALIASES):
            if not os.path.exists(path):
                _write(path, "")
        _master_cf_submission()
        run(["postmap", POSTFIX_DOMAINS], as_root=True, timeout=60)
        run(["postmap", POSTFIX_VMAILBOX], as_root=True, timeout=60)
        run(["postmap", POSTFIX_ALIASES], as_root=True, timeout=60)
        _write_aliases()
        run(["systemctl", "enable", "--now", "postfix"],
            as_root=True, timeout=60)

    if have("dovecot"):
        _write(DOVECOT_CONF, _dovecot_conf())
        _write(DOVECOT_USERS, _read(DOVECOT_USERS) or "", mode=0o640)
        run(["systemctl", "enable", "--now", "dovecot"],
            as_root=True, timeout=60)


def _reload_services(restart_dovecot=False):
    """Перечитывает службы; возвращает (ok, error) — ошибки не глотаем."""
    errs = []
    if have("dovecot"):
        action = "restart" if restart_dovecot else "reload"
        code, _o, err = run(["systemctl", action, "dovecot"],
                            as_root=True, timeout=60)
        if code != 0:
            errs.append("dovecot %s: %s" % (action, (err or "")[:150]))
        else:
            code, out, _e = run(["systemctl", "is-active", "dovecot"],
                                timeout=15)
            if out.strip() != "active":
                errs.append("dovecot не запущен после %s" % action)
    if have("postconf"):
        code, _o, err = run(["postfix", "reload"], as_root=True, timeout=60)
        if code != 0:
            errs.append("postfix reload: %s" % (err or "")[:150])
    return (not errs, "; ".join(errs))


# --------------------------------------------------- автоконфиг клиентов --
def _autoconfig_xml(domain):
    """Thunderbird/Outlook-совместимый autoconfig для домена."""
    return """<?xml version="1.0" encoding="UTF-8"?>
<clientConfig version="1.1">
  <emailProvider id="%(d)s">
    <domain>%(d)s</domain>
    <displayName>%(d)s</displayName>
    <displayShortName>%(d)s</displayShortName>
    <incomingServer type="imap">
      <hostname>%(d)s</hostname>
      <port>993</port>
      <socketType>SSL</socketType>
      <authentication>password-cleartext</authentication>
      <username>%%EMAILADDRESS%%</username>
    </incomingServer>
    <incomingServer type="pop3">
      <hostname>%(d)s</hostname>
      <port>995</port>
      <socketType>SSL</socketType>
      <authentication>password-cleartext</authentication>
      <username>%%EMAILADDRESS%%</username>
    </incomingServer>
    <outgoingServer type="smtp">
      <hostname>%(d)s</hostname>
      <port>587</port>
      <socketType>STARTTLS</socketType>
      <authentication>password-cleartext</authentication>
      <username>%%EMAILADDRESS%%</username>
    </outgoingServer>
    <documentation url="https://%(d)s/">
      <descr lang="ru">Настройки почты %(d)s</descr>
    </documentation>
  </emailProvider>
</clientConfig>
""" % {"d": domain}


def _site_for_domain(domain):
    return next((s for s in CTX.store.data.get("sites", [])
                 if s.get("domain") == domain), None)


def _docroot_for_site(site):
    raw = str(site.get("docroot") or "")
    base = raw if os.path.isabs(raw) else os.path.join(CTX.www_root, raw)
    if site.get("engine_cld") or os.path.isfile(
            os.path.join(base, "public", "index.php")):
        base = os.path.join(base, "public")
    real = os.path.realpath(base)
    root = os.path.realpath(CTX.www_root)
    if real == root or not real.startswith(root + os.sep):
        return ""
    return real


def sync_autoconfig(domain):
    """Кладёт XML в .well-known сайта этого домена (если сайт есть)."""
    if CTX.demo or not utils.valid_domain(domain or ""):
        return
    site = _site_for_domain(domain)
    if not site:
        return
    doc = _docroot_for_site(site)
    if not doc:
        return
    base = Path(doc).resolve()
    parent = (base / ".well-known" / "autoconfig" / "mail").resolve()
    target = parent / "config-v1.1.xml"
    # .well-known может оказаться симлинком: пишем только внутри сайта
    if not parent.is_relative_to(base) or not target.is_relative_to(base):
        utils.log("autoconfig %s: путь вне сайта" % domain)
        return
    try:
        parent.mkdir(parents=True, exist_ok=True)
        with open(target, "w", encoding="utf-8") as f:
            f.write(_autoconfig_xml(domain))
        os.chmod(target, 0o644)
        if not CTX.demo:
            run(["chown", "-R", "www-data:www-data", str(parent)],
                as_root=True, timeout=30)
    except OSError as e:
        utils.log("autoconfig %s: %s" % (domain, e))


def remove_autoconfig(domain):
    site = _site_for_domain(domain)
    if not site:
        return
    doc = _docroot_for_site(site)
    if not doc:
        return
    base = Path(doc).resolve()
    target = (base / ".well-known" / "autoconfig" / "mail" /
              "config-v1.1.xml").resolve()
    if not target.is_relative_to(base):
        return
    try:
        target.unlink()
    except OSError:
        pass


def sync_autoconfig_all():
    for d in _state().get("domains", []):
        sync_autoconfig(d.get("domain") or "")


# ------------------------------------------------------------------ домены --
def add_domain(domain):
    domain = (domain or "").strip().lower()
    if not re.match(_DOMAIN_RE, domain):
        return False, "некорректное имя домена (например, example.ru)"
    if CTX.demo:
        return False, "в демо-режиме недоступно"
    if not have("postconf"):
        return False, "сначала установите Postfix (Система → Установка ПО)"
    data = _state()
    if any(d["domain"] == domain for d in data["domains"]):
        return False, "домен %s уже добавлен" % domain
    _ensure_infra()
    domains = [d["domain"] for d in data["domains"]] + [domain]
    _write_domains_map(domains)
    run(["postmap", POSTFIX_DOMAINS], as_root=True, timeout=60)
    _reload_services()
    data["domains"].append({"domain": domain, "created": utils.now_str()})
    CTX.store.save()
    sync_autoconfig(domain)
    CTX.store.log_action("Добавлен почтовый домен %s" % domain)
    return True, "домен %s добавлен — не забудьте MX-запись у регистратора" \
                 % domain


def remove_domain(domain):
    domain = (domain or "").strip().lower()
    if CTX.demo:
        return False, "в демо-режиме недоступно"
    data = _state()
    if not any(d["domain"] == domain for d in data["domains"]):
        return False, "домен не найден"
    boxes = [m for m in data["mailboxes"] if m["domain"] == domain]
    if boxes:
        return False, ("сначала удалите ящики домена: %s"
                       % ", ".join(m["email"] for m in boxes[:10]))
    _write_domains_map([d["domain"] for d in data["domains"]
                        if d["domain"] != domain])
    if have("postconf"):
        run(["postmap", POSTFIX_DOMAINS], as_root=True, timeout=60)
        _reload_services()
    data["domains"] = [d for d in data["domains"] if d["domain"] != domain]
    CTX.store.save()
    remove_autoconfig(domain)
    CTX.store.log_action("Удалён почтовый домен %s" % domain)
    return True, "домен %s удалён" % domain


# ------------------------------------------------------------------ ящики --
def _maildir(email):
    local, _, domain = email.partition("@")
    return os.path.join(VMAIL_HOME, domain, local)


def _hash_password(password):
    code, out, _ = run(["openssl", "passwd", "-6", "-stdin"],
                       input_text=password, timeout=15)
    if code == 0 and (out or "").strip().startswith("$6$"):
        return out.strip()
    code, out, _ = run(["doveadm", "pw", "-s", "SHA512-CRYPT",
                        "-p", password], timeout=15)
    if code == 0 and (out or "").strip():
        # doveadm возвращает {SHA512-CRYPT}$6$...
        return (out or "").strip().split("}", 1)[-1]
    raise RuntimeError("не удалось создать хэш пароля "
                       "(нет openssl/doveadm)")


def _users_lines():
    if not os.path.exists(DOVECOT_USERS):
        return []
    with open(DOVECOT_USERS, "r", encoding="utf-8") as f:
        return [l.rstrip("\n") for l in f if l.strip()]


def _user_line(email, pwhash, quota_mb=0):
    """Строка passwd-формата: user:hash:uid:gid::home::[quota]."""
    local, _, domain = email.partition("@")
    uid, gid = _vmail_uid(), _vmail_gid()
    home = os.path.join(VMAIL_HOME, domain, local)
    line = "%s:%s:%s:%s::%s::" % (email, pwhash, uid, gid, home)
    return _line_with_quota(line, int(quota_mb or 0))


def _line_email(line):
    return line.split(":", 1)[0]


def _vmail_gid():
    code, out, _ = run(["id", "-g", VMAIL_USER], timeout=10)
    return (out or "").strip() or _vmail_uid()


def _save_users(lines):
    # 0640 root:dovecot — файл с хэшами паролей читает процесс dovecot,
    # но не остальные пользователи системы
    _write(DOVECOT_USERS,
           "\n".join(lines) + ("\n" if lines else ""), mode=0o640)
    try:
        import grp
        gid = grp.getgrnam("dovecot").gr_gid
        os.chown(DOVECOT_USERS, 0, gid)
    except (KeyError, OSError):
        pass


def _save_vmailbox(pairs):
    """pairs: [(email, 'домен/ящик/')] → /etc/postfix/vmailbox + postmap."""
    lines = ["%s %s/" % (email, path.rstrip("/")) for email, path in pairs]
    _write(POSTFIX_VMAILBOX, "\n".join(lines) + ("\n" if lines else ""))
    if have("postconf"):
        run(["postmap", POSTFIX_VMAILBOX], as_root=True, timeout=60)


def add_mailbox(email, password):
    """Создаёт ящик. Возвращает (ok, err, пароль)."""
    email = (email or "").strip().lower()
    if not _email_safe(email):
        return False, "некорректный адрес ящика", ""
    if len(password or "") < 6:
        return False, "пароль короче 6 символов", ""
    if CTX.demo:
        return False, "в демо-режиме недоступно", ""
    if not have("dovecot"):
        return False, "сначала установите Dovecot (Система → Установка ПО)", ""
    local, _, domain = email.partition("@")
    data = _state()
    if not any(d["domain"] == domain for d in data["domains"]):
        return False, ("сначала добавьте домен %s на странице «Почта»"
                       % domain), ""
    if any(m["email"] == email for m in data["mailboxes"]):
        return False, "ящик уже существует", ""
    _ensure_infra()
    try:
        pwhash = _hash_password(password)
    except RuntimeError as e:
        return False, str(e), ""
    # пользователи dovecot (passwd-формат): заменяем строку этого ящика,
    # остальные не трогаем
    users = [l for l in _users_lines() if _line_email(l) != email]
    users.append(_user_line(email, pwhash))
    _save_users(users)
    # Maildir
    mdir = _maildir(email)
    for sub in ("", "cur", "new", "tmp"):
        os.makedirs(os.path.join(mdir, sub), exist_ok=True)
    run(["chown", "-R", "%s:%s" % (VMAIL_USER, VMAIL_USER),
         os.path.join(VMAIL_HOME, domain)], as_root=True, timeout=60)
    # карта postfix
    vlines = [l.split(None, 1) for l in
              _read(POSTFIX_VMAILBOX).splitlines() if l.strip()]
    pairs = [(e, p.strip()) for e, p in vlines if e != email]
    pairs.append((email, "%s/%s" % (domain, local)))
    _save_vmailbox(pairs)
    _reload_services(restart_dovecot=True)
    data["mailboxes"].append({"email": email, "domain": domain,
                              "created": utils.now_str()})
    CTX.store.save()
    CTX.store.log_action("Создан почтовый ящик %s" % email)
    return True, "ящик %s создан" % email, password


def set_password(email, password):
    email = (email or "").strip().lower()
    if not _email_safe(email):
        return False, "некорректный адрес ящика"
    if len(password or "") < 6:
        return False, "пароль короче 6 символов"
    if CTX.demo:
        return False, "в демо-режиме недоступно"
    data = _state()
    box = next((m for m in data["mailboxes"] if m["email"] == email), None)
    if not box:
        return False, "ящик не найден"
    try:
        pwhash = _hash_password(password)
    except RuntimeError as e:
        return False, str(e)
    users = [_user_line(email, pwhash, int(box.get("quota_mb") or 0))
             if _line_email(l) == email else l for l in _users_lines()]
    if not any(_line_email(l) == email for l in users):
        return False, "ящик не найден в /etc/dovecot/users"
    _save_users(users)
    _reload_services(restart_dovecot=True)
    CTX.store.log_action("Изменён пароль ящика %s" % email)
    return True, "пароль ящика %s изменён" % email


def quota_usage(email):
    """Занято в Maildir и текущая квота ящика (МБ)."""
    email = (email or "").strip().lower()
    if not _email_safe(email):
        return None, "некорректный адрес ящика"
    data = _state()
    box = next((m for m in data["mailboxes"] if m["email"] == email), None)
    if not box:
        return None, "ящик не найден"
    used = utils.dir_size(_maildir(email))
    return {"email": email, "used_bytes": used,
            "quota_mb": int(box.get("quota_mb") or 0)}, ""


def set_quota(email, quota_mb):
    """Квота ящика через Dovecot quota (Dovecot 2.3).

    Конфиг квот включается только при первой квоте и проверяется
    doveconf -n; при ошибке файлы и состояние откатываются.
    """
    email = (email or "").strip().lower()
    if not _email_safe(email):
        return False, "некорректный адрес ящика"
    try:
        quota_mb = int(quota_mb or 0)
    except (TypeError, ValueError):
        return False, "некорректный размер квоты"
    if not (0 <= quota_mb <= 102400):
        return False, "квота: 0 (без ограничения) — 102400 МБ"
    if CTX.demo:
        return True, "демо: квота изменена"
    data = _state()
    box = next((m for m in data["mailboxes"] if m["email"] == email), None)
    if not box:
        return False, "ящик не найден"
    if _dovecot_version() >= (2, 4):
        return False, ("квоты ящиков поддерживаются для Dovecot 2.3; "
                       "на 2.4 конфигурация квот отличается и пока не "
                       "включается автоматически")
    users = _users_lines()
    if not any(_line_email(l) == email for l in users):
        return False, "ящик не найден в /etc/dovecot/users"
    old_users = "\n".join(users) + ("\n" if users else "")
    try:
        old_quota_conf = _read(DOVECOT_QUOTA_CONF)
    except OSError:
        old_quota_conf = ""
    new_users = [_line_with_quota(l, quota_mb)
                 if _line_email(l) == email else l for l in users]
    any_quota = any(int(m.get("quota_mb") or 0) > 0
                    for m in data["mailboxes"] if m["email"] != email)
    any_quota = any_quota or quota_mb > 0
    try:
        _save_users(new_users)
        okc, err = _quota_conf_write(any_quota)
        if not okc:
            raise RuntimeError(err)
        okc, err = _quota_conf_ok()
        if not okc:
            raise RuntimeError(err)
        okc, err = _reload_services(restart_dovecot=True)
        if not okc:
            raise RuntimeError(err)
    except Exception as e:  # noqa: BLE001
        # откат: прежние строки и прежний конфиг квот
        try:
            _save_users([l for l in old_users.splitlines() if l.strip()])
            if old_quota_conf:
                _write(DOVECOT_QUOTA_CONF, old_quota_conf)
            else:
                try:
                    os.remove(DOVECOT_QUOTA_CONF)
                except OSError:
                    pass
            _reload_services(restart_dovecot=True)
        except Exception:  # noqa: BLE001
            pass
        return False, "квота не применена: %s" % str(e)[:200]
    box["quota_mb"] = quota_mb
    CTX.store.save()
    CTX.store.log_action("Почта: квота %s = %d МБ" % (email, quota_mb))
    return True, ("квота ящика %s: %d МБ" % (email, quota_mb)
                  if quota_mb else "квота ящика %s снята" % email)


def remove_mailbox(email):
    email = (email or "").strip().lower()
    if not _email_safe(email):
        return False, "некорректный адрес ящика"
    if CTX.demo:
        return False, "в демо-режиме недоступно"
    data = _state()
    if not any(m["email"] == email for m in data["mailboxes"]):
        return False, "ящик не найден"
    _save_users([l for l in _users_lines()
                 if _line_email(l) != email])
    vlines = [l.split(None, 1) for l in
              _read(POSTFIX_VMAILBOX).splitlines() if l.strip()]
    _save_vmailbox([(e, p.strip()) for e, p in vlines if e != email])
    shutil.rmtree(_maildir(email), ignore_errors=True)
    _reload_services(restart_dovecot=True)
    data["mailboxes"] = [m for m in data["mailboxes"]
                         if m["email"] != email]
    CTX.store.save()
    CTX.store.log_action("Удалён почтовый ящик %s" % email)
    return True, "ящик %s и его письма удалены" % email


# ------------------------------------------------------------------ алиасы --
def _write_aliases():
    data = _state()
    lines = []
    for a in data.get("aliases", []):
        alias = a.get("alias") or ""
        targets = [t for t in (a.get("targets") or []) if t]
        if not alias or not targets:
            continue
        lines.append("%s %s" % (alias, ", ".join(targets)))
    _write(POSTFIX_ALIASES, "\n".join(lines) + ("\n" if lines else ""))
    if have("postconf"):
        run(["postmap", POSTFIX_ALIASES], as_root=True, timeout=60)


def _apply_aliases():
    if not have("postconf"):
        return False, "Postfix не установлен"
    _ensure_infra()
    _write_aliases()
    okc, err = _reload_services()
    if not okc:
        return False, err
    return True, ""


def _valid_alias(alias, domains):
    alias = (alias or "").strip().lower()
    if alias.startswith("@"):
        domain = alias[1:]
        return alias if domain in domains else ""
    if not _email_safe(alias):
        return ""
    return alias if alias.partition("@")[2] in domains else ""


def save_alias(alias, targets, alias_id=""):
    """Создаёт/изменяет алиас или catch-all. (ok, message)."""
    data = _state()
    domains = {d["domain"] for d in data["domains"]}
    alias = _valid_alias(alias, domains)
    if not alias:
        return False, ("адрес алиаса должен быть вида info@домен или "
                       "@домен (catch-all); домен должен быть добавлен "
                       "в «Почте»")
    if isinstance(targets, str):
        targets = re.split(r"[,;\s]+", targets)
    if not isinstance(targets, list):
        return False, "некорректный список получателей"
    clean = []
    for t in targets[:10]:
        t = str(t or "").strip().lower()
        if not t:
            continue
        if not _email_safe(t):
            return False, "некорректный адрес получателя: %s" % t[:80]
        if t not in clean:
            clean.append(t)
    if not clean:
        return False, "укажите хотя бы одного получателя"
    if CTX.demo:
        return True, "демо: алиас сохранён"
    row = None
    if alias_id:
        row = next((a for a in data["aliases"]
                    if a.get("id") == alias_id), None)
    if row is None:
        row = next((a for a in data["aliases"]
                    if a.get("alias") == alias), None)
    if row is None:
        row = {"id": utils.now_str().replace(" ", "").replace(":", "")[-12:],
               "alias": alias, "created": utils.now_str()}
        data["aliases"].append(row)
        added = True
        old_row = None
    else:
        added = False
        old_row = copy.deepcopy(row)
    row["targets"] = clean
    row["alias"] = alias
    okc, err = _apply_aliases()
    if not okc:
        # откат: иначе отклонённый алиас сохранится следующим save()
        if added:
            try:
                data["aliases"].remove(row)
            except ValueError:
                pass
        elif old_row is not None:
            row.clear()
            row.update(old_row)
        return False, "не применено: %s" % err
    CTX.store.save()
    CTX.store.log_action("Почта: сохранён алиас %s" % alias)
    return True, "алиас %s сохранён" % alias


def delete_alias(alias_id):
    data = _state()
    row = next((a for a in data["aliases"] if a.get("id") == alias_id),
               None)
    if not row:
        return False, "алиас не найден"
    data["aliases"].remove(row)
    if CTX.demo:
        return True, "демо: алиас удалён"
    okc, err = _apply_aliases()
    if not okc:
        data["aliases"].append(row)
        return False, "не применено: %s" % err
    CTX.store.save()
    CTX.store.log_action("Почта: удалён алиас %s" % row.get("alias"))
    return True, "алиас %s удалён" % row.get("alias")


# ------------------------------------------------------------- очередь ---
def queue_list():
    """Очередь Postfix: письма, которые ещё не доставлены."""
    if CTX.demo:
        return {"available": False, "raw": "", "entries": [],
                "demo": True}
    if not have("postqueue"):
        return {"available": False,
                "raw": "postqueue не найден — установите Postfix",
                "entries": []}
    code, out, err = run(["postqueue", "-p"], timeout=30)
    if code != 0:
        return {"available": False, "raw": (err or out or "")[:2000],
                "entries": []}
    entries = []
    lines = (out or "").splitlines()
    i = 0
    while i < len(lines):
        line = lines[i]
        if line.startswith("-Queue ID-"):
            i += 1
            continue
        parts = line.split()
        # строка письма: id размер дата отправитель
        if len(parts) >= 4 and re.match(r"^[A-Fa-f0-9]{5,20}$", parts[0]):
            qid = parts[0]
            size = parts[1]
            sender = parts[-1]
            recipients, reason = [], ""
            j = i + 1
            while j < len(lines) and lines[j].startswith(" "):
                rline = lines[j].strip()
                if rline.startswith("("):
                    reason = rline.strip("()")
                elif rline and not rline.startswith("("):
                    recipients.append(rline)
                j += 1
            entries.append({"id": qid, "size": size, "sender": sender,
                            "recipients": recipients, "reason": reason})
            i = j
            continue
        i += 1
    return {"available": True, "raw": (out or "")[:200_000],
            "entries": entries[:500]}


def queue_delete(ids):
    """Удалить письма из очереди по id или всю очередь ('all')."""
    if CTX.demo:
        return True, "демо: очередь очищена"
    if not have("postsuper"):
        return False, "postsuper не найден"
    if ids == "all":
        code, out, err = run(["postsuper", "-d", "ALL"], as_root=True,
                             timeout=120)
        if code != 0:
            return False, (err or out or "postsuper: ошибка")[:300]
        return True, "очередь очищена"
    if not isinstance(ids, list) or not ids:
        return False, "не указаны письма"
    removed = 0
    for qid in ids[:500]:
        qid = str(qid or "")
        if not re.match(r"^[A-Fa-f0-9]{5,20}$", qid):
            continue
        code, _out, _err = run(["postsuper", "-d", qid], as_root=True,
                               timeout=30)
        if code == 0:
            removed += 1
    return True, "удалено писем: %d" % removed


# ---------------------------------------------------------- автоответчик ---
def _sieve_escape(text):
    return str(text or "").replace("\\", "\\\\").replace('"', '\\"') \
        .replace("\r", " ").replace("\n", " ")


def _sieve_path(email):
    local, _, domain = email.partition("@")
    return os.path.join(VMAIL_HOME, domain, local, ".dovecot.sieve")


def _lmtp_conf_text():
    return """# HostPanel: LMTP + Sieve для автоответчиков
service lmtp {
  unix_listener /var/spool/postfix/private/dovecot-lmtp {
    mode = 0600
    user = postfix
    group = postfix
  }
}
protocol lmtp {
  mail_plugins = $mail_plugins sieve
}
plugin {
  sieve = ~/.dovecot.sieve
  sieve_dir = ~/sieve
}
"""


def _postconf_get(key):
    if not have("postconf"):
        return ""
    code, out, _ = run(["postconf", "-h", key], timeout=10)
    return (out or "").strip() if code == 0 else ""


def _lmtp_on():
    """Включает LMTP и проверяет конфиги. (ok, error)."""
    if not have("sievec"):
        return False, ("Sieve не установлен — установите «Dovecot Sieve» "
                       "в разделе «Установка ПО»")
    if _dovecot_version() >= (2, 4):
        return False, ("автоответчики поддерживаются для Dovecot 2.3; "
                       "на 2.4 конфигурация Sieve отличается")
    if not have("postconf"):
        return False, "Postfix не установлен"
    mail = _state()
    old = mail.get("lmtp_old_transport")
    if old is None:
        old = _postconf_get("virtual_transport") or "virtual"
        mail["lmtp_old_transport"] = old
    _write(DOVECOT_LMTP_CONF, _lmtp_conf_text())
    run(["postconf", "-e",
         "virtual_transport = lmtp:unix:private/dovecot-lmtp"],
        as_root=True, timeout=30)
    okc, err = _quota_conf_ok()  # doveconf -n
    if not okc:
        run(["postconf", "-e", "virtual_transport = %s" % old],
            as_root=True, timeout=30)
        try:
            os.remove(DOVECOT_LMTP_CONF)
        except OSError:
            pass
        return False, err
    if have("postfix"):
        code, out, errs = run(["postfix", "check"], as_root=True,
                              timeout=30)
        if code != 0:
            run(["postconf", "-e", "virtual_transport = %s" % old],
                as_root=True, timeout=30)
            return False, (errs or out or "postfix check: ошибка")[:250]
    okc, err = _reload_services(restart_dovecot=True)
    if not okc:
        run(["postconf", "-e", "virtual_transport = %s" % old],
            as_root=True, timeout=30)
        return False, err
    return True, ""


def _lmtp_off(force=False):
    """Возвращает штатную доставку Postfix и убирает LMTP-конфиг."""
    mail = _state()
    if not force and any((m.get("autoresponder") or {}).get("enabled")
                         for m in mail["mailboxes"]):
        return True, ""
    old = mail.get("lmtp_old_transport") or "virtual"
    if have("postconf"):
        run(["postconf", "-e", "virtual_transport = %s" % old],
            as_root=True, timeout=30)
        run(["postfix", "reload"], as_root=True, timeout=60)
    try:
        os.remove(DOVECOT_LMTP_CONF)
    except OSError:
        pass
    mail.pop("lmtp_old_transport", None)
    return True, ""


def set_autoresponder(email, enabled, subject="", text=""):
    """Включает/выключает автоответчик ящика (Dovecot Sieve)."""
    email = (email or "").strip().lower()
    if not _email_safe(email):
        return False, "некорректный адрес ящика"
    data = _state()
    box = next((m for m in data["mailboxes"] if m["email"] == email), None)
    if not box:
        return False, "ящик не найден"
    subject = str(subject or "")[:200]
    text = str(text or "")[:2000]
    if enabled and not text.strip():
        return False, "укажите текст автоответа"
    if CTX.demo:
        box["autoresponder"] = {"enabled": bool(enabled),
                                "subject": subject, "text": text}
        return True, "демо: автоответчик изменён"
    path = _sieve_path(email)
    old_sieve = _read(path)
    try:
        if enabled:
            if not os.path.isdir(os.path.dirname(path)):
                return False, "папка ящика не найдена"
            script = ('require ["vacation"];\n'
                      'vacation :days 3 :subject "%s" "%s";\n'
                      % (_sieve_escape(subject),
                         _sieve_escape(text)))
            _write(path, script, mode=0o600)
            okc, err = _lmtp_on()
            if not okc:
                raise RuntimeError(err)
        else:
            try:
                os.remove(path)
            except OSError:
                pass
            others = any(
                (m.get("autoresponder") or {}).get("enabled")
                for m in data["mailboxes"] if m is not box)
            okc, err = _lmtp_off(force=not others)
            if not okc:
                raise RuntimeError(err)
    except Exception as e:  # noqa: BLE001
        # откат файла и режима доставки
        try:
            if old_sieve:
                _write(path, old_sieve, mode=0o600)
            else:
                try:
                    os.remove(path)
                except OSError:
                    pass
            _lmtp_off(force=True) if not any(
                (m.get("autoresponder") or {}).get("enabled")
                for m in data["mailboxes"]) else None
        except Exception:  # noqa: BLE001
            pass
        return False, "автоответчик не применён: %s" % str(e)[:200]
    if not CTX.demo:
        run(["chown", "%s:%s" % (VMAIL_USER, VMAIL_USER), path],
            as_root=True, timeout=15)
    box["autoresponder"] = {"enabled": bool(enabled),
                            "subject": subject, "text": text}
    CTX.store.save()
    CTX.store.log_action("Почта: автоответчик %s %s"
                         % (email, "включён" if enabled else "выключен"))
    return True, ("автоответчик %s включён" % email if enabled
                  else "автоответчик %s выключен" % email)


# ------------------------------------------------------------- тест доставки
def test_delivery(email):
    """Отправляет тестовое письмо командой mail и ищет его в Maildir."""
    email = (email or "").strip().lower()
    if not _email_safe(email):
        return False, "некорректный адрес ящика"
    if CTX.demo:
        return False, "в демо-режиме недоступно"
    data = _state()
    if not any(m["email"] == email for m in data["mailboxes"]):
        return False, "ящик не найден"
    if not have("mail"):
        return False, "установите Mailutils (Система → Установка ПО)"
    if have("postconf"):
        _ensure_infra()
    subject = "HostPanel: тест доставки %s" % utils.now_str()[11:19]
    code, out, err = run(["mail", "-s", subject, "--", email],
                         input_text="Тестовое письмо из панели HostPanel.",
                         timeout=60)
    if code != 0:
        return False, "команда mail завершилась с ошибкой: %s" % \
            ((err or out)[:200])
    time.sleep(3)
    new_dir = os.path.join(_maildir(email), "new")
    try:
        found = [n for n in os.listdir(new_dir) if not n.startswith(".")]
    except OSError:
        found = []
    if found:
        CTX.store.log_action("Тест доставки в %s пройден" % email)
        return True, ("тестовое письмо доставлено (в ящике писем: %d)"
                      % len(found))
    return False, ("письмо не появилось в ящике за 3 сек — проверьте "
                   "журнал: journalctl -u postfix -n 20")
