# -*- coding: utf-8 -*-
"""Аутентификация: сессии, PBKDF2, TOTP (2FA), ограничение попыток входа.

Сессии хранятся в памяти и в <home>/sessions.json (0600), поэтому вход
переживает перезапуск и обновление панели. В файле — только SHA-256
токенов: украденный файл не даёт готовых cookie.
"""
import base64
import hashlib
import hmac
import json
import os
import secrets
import struct
import threading
import time

from ..config import (SESSION_TTL, SESSION_RENEW, SESSION_SAVE,
                      LOGIN_MAX_FAILS, LOGIN_FAIL_WINDOW)
from ..context import CTX

SESSIONS = {}
SESSIONS_LOCK = threading.RLock()
LOGIN_FAILS = {}
CLI_FAILS = {}
_loaded = False

# плоский журнал неудачных входов — источник для fail2ban (jail hostpanel)
AUTH_LOG = "/var/log/hostpanel/auth.log"


def _auth_log(text):
    if CTX.demo:
        return
    try:
        d = os.path.dirname(AUTH_LOG)
        if d:
            os.makedirs(d, exist_ok=True)
        with open(AUTH_LOG, "a", encoding="utf-8") as f:
            f.write("%s %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), text))
    except OSError:
        pass

TOTP_STEP = 30          # шаг TOTP, сек (стандарт RFC 6238)

# CLI-токен принимается только с локальной машины
CLI_LOOPBACK = ("127.0.0.1", "::1")


def _token_key(token):
    """Ключ хранения сессии — SHA-256 токена (сам токен на диск не пишем)."""
    return hashlib.sha256((token or "").encode("utf-8")).hexdigest()


def _sessions_path():
    """Путь sessions.json строго внутри домашней папки панели."""
    home = getattr(CTX, "home", "") or ""
    if not home:
        return ""
    root = os.path.realpath(home)
    path = os.path.realpath(os.path.join(root, "sessions.json"))
    if os.path.dirname(path) != root:
        return ""
    return path


def _persist_locked():
    """Атомарная запись sessions.json (вызывается под SESSIONS_LOCK)."""
    path = _sessions_path()
    if not path:
        return
    try:
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(SESSIONS, f, ensure_ascii=False)
            f.flush()
            try:
                os.fsync(f.fileno())
            except OSError:
                pass
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, path)
    except OSError:
        pass


def _ensure_loaded():
    """Один раз загружаем сессии с диска (в т.ч. после перезапуска панели)."""
    global _loaded
    if _loaded:
        return
    with SESSIONS_LOCK:
        if _loaded:
            return
        path = _sessions_path()
        if path and os.path.isfile(path):
            try:
                with open(path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                now = time.time()
                if isinstance(data, dict):
                    for key, val in data.items():
                        if not isinstance(val, dict):
                            continue
                        if now - float(val.get("ts") or 0) > SESSION_TTL:
                            continue
                        SESSIONS[key] = val
            except (OSError, ValueError, TypeError):
                # битый файл не должен мешать входу: начнём с пустых сессий
                SESSIONS.clear()
        _loaded = True


def new_session(user, ip="", ua=""):
    token = secrets.token_hex(24)
    now = time.time()
    with SESSIONS_LOCK:
        _ensure_loaded()
        SESSIONS[_token_key(token)] = {
            "user": user, "ts": now, "created": now, "cookie_ts": now,
            "saved": now, "ip": ip or "", "ua": (ua or "")[:200],
            "sid": secrets.token_hex(4)}
        # подчистка просроченных
        deadline = now - SESSION_TTL
        for t in list(SESSIONS):
            if SESSIONS[t].get("ts", 0) < deadline:
                del SESSIONS[t]
        _persist_locked()
    return token


def cookie_header(token, secure=False):
    """Cookie сессии: 30 дней, HttpOnly, SameSite=Strict.

    secure=True за TLS-фронтом (X-Forwarded-Proto: https). Для локального
    SSH-туннеля по http://127.0.0.1 Secure не ставим, иначе вход сломается.
    """
    return ("hp_token=%s; Path=/; HttpOnly; SameSite=Strict%s; Max-Age=%d"
            % (token, "; Secure" if secure else "", SESSION_TTL))


def list_sessions():
    """Активные сессии для показа администратору (без токенов)."""
    with SESSIONS_LOCK:
        _ensure_loaded()
        deadline = time.time() - SESSION_TTL
        return [{"sid": s["sid"], "user": s["user"], "ip": s["ip"],
                 "ua": s["ua"], "created": s.get("created", s["ts"]),
                 "seen": s["ts"]}
                for s in SESSIONS.values() if s.get("ts", 0) >= deadline]


def session_sid(token):
    with SESSIONS_LOCK:
        _ensure_loaded()
        s = SESSIONS.get(_token_key(token))
        return s["sid"] if s else ""


def drop_session(token):
    with SESSIONS_LOCK:
        _ensure_loaded()
        if SESSIONS.pop(_token_key(token), None) is not None:
            _persist_locked()


def drop_session_sid(sid):
    """Завершение чужой сессии по короткому идентификатору."""
    with SESSIONS_LOCK:
        _ensure_loaded()
        for t in list(SESSIONS):
            if SESSIONS[t]["sid"] == sid:
                del SESSIONS[t]
                _persist_locked()
                return True
    return False


def drop_other_sessions(keep_token=""):
    """Завершить все сессии, кроме текущей (смена пароля)."""
    with SESSIONS_LOCK:
        _ensure_loaded()
        keep = _token_key(keep_token) if keep_token else ""
        for t in list(SESSIONS):
            if not keep or t != keep:
                del SESSIONS[t]
        _persist_locked()


def drop_all_sessions():
    """Завершить все сессии (сброс пароля из консоли)."""
    with SESSIONS_LOCK:
        _ensure_loaded()
        SESSIONS.clear()
        _persist_locked()


def check_session(handler):
    """Токен из заголовка X-Panel-Token или cookie hp_token."""
    token = handler.headers.get("X-Panel-Token", "")
    if token and _valid(token, handler):
        return token
    cookie = handler.headers.get("Cookie", "")
    for part in cookie.split(";"):
        if part.strip().startswith("hp_token="):
            token = part.strip()[9:]
            if _valid(token, handler):
                return token
    return None


def _valid(token, handler=None):
    key = _token_key(token)
    with SESSIONS_LOCK:
        _ensure_loaded()
        s = SESSIONS.get(key)
        if s is None:
            return False
        # срок проверяем на каждом запросе: истёкшие сессии не должны
        # работать, даже если запросов давно не было
        now = time.time()
        if now - s.get("ts", 0) > SESSION_TTL:
            del SESSIONS[key]
            _persist_locked()
            return False
        s["ts"] = now   # скользящее продление: активность держит сессию
        if now - s.get("saved", 0) > SESSION_SAVE:
            s["saved"] = now
            _persist_locked()
        # cookie тоже продлеваем, иначе браузер удалит её по Max-Age,
        # хотя серверная сессия ещё активна
        if handler is not None and now - s.get("cookie_ts", 0) > SESSION_RENEW:
            s["cookie_ts"] = now
            setattr(handler, "_renew_cookie", token)
        return True


def login_allowed(ip):
    """Ограничение частоты попыток входа."""
    fails = LOGIN_FAILS.setdefault(ip, [])
    fails[:] = [t for t in fails if time.time() - t < LOGIN_FAIL_WINDOW]
    return len(fails) < LOGIN_MAX_FAILS


def login_failed(ip):
    LOGIN_FAILS.setdefault(ip, []).append(time.time())
    _auth_log("login-failed ip=%s" % ip)


def login_ok(ip):
    LOGIN_FAILS.pop(ip, None)


def verify(password, creds):
    from ..state import pbkdf2
    if not isinstance(password, str):
        return False  # JSON с числом/объектом не должен давать 500
    h = pbkdf2(password, creds["salt"])
    return hmac.compare_digest(h, creds["hash"])


# ---------------------------------------------------------------- TOTP ---
def totp_secret_new():
    """Новый секрет TOTP (base32, 20 байт = 160 бит)."""
    return base64.b32encode(secrets.token_bytes(20)).decode().rstrip("=")


def _totp_at(secret, counter):
    key = base64.b32decode(
        secret + "=" * ((8 - len(secret) % 8) % 8), casefold=True)
    mac = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    offset = mac[-1] & 0x0F
    code = (struct.unpack(">I", mac[offset:offset + 4])[0]
            & 0x7FFFFFFF) % 1_000_000
    return "%06d" % code


def totp_valid(secret, code):
    """Код верен, если совпадает с текущим/соседним окном (±30 сек)."""
    code = (code or "").strip()
    if not secret or not code.isdigit() or len(code) != 6:
        return False
    now = int(time.time() // TOTP_STEP)
    try:
        return any(hmac.compare_digest(_totp_at(secret, now + d), code)
                  for d in (-1, 0, 1))
    except Exception:  # noqa: BLE001 — битый секрет приравниваем к неверному
        return False


def totp_uri(secret, login="admin"):
    """otpauth://-ссылка для добавления в приложение-аутентификатор."""
    return ("otpauth://totp/HostPanel:%s?secret=%s&issuer=HostPanel"
            "&algorithm=SHA1&digits=6&period=30" % (login, secret))


# ------------------------------------------------------------- CLI -------
def cli_issue(creds):
    """Выдать CLI-токен: в панели остаётся только SHA-256, само значение
    возвращается один раз и хранится в /opt/hostpanel/cli-token (0600)."""
    token = secrets.token_hex(32)
    creds["cli_token"] = hashlib.sha256(token.encode()).hexdigest()
    creds["cli_created"] = int(time.time())
    return token


def cli_revoke(creds):
    creds.pop("cli_token", None)
    creds.pop("cli_created", None)


def cli_request_local(handler):
    """Запрос действительно пришёл с самого сервера, а не через nginx.

    Панель слушает 8080, а снаружи доступна через nginx TLS-прокси,
    который подключается к 127.0.0.1. Поэтому одного client_address
    недостаточно: у проксированного запроса есть X-Real-IP с реальным
    внешним адресом — такой запрос локальным не считаем.
    """
    try:
        ip = handler.client_address[0]
    except (AttributeError, IndexError, TypeError):
        return False
    if ip not in CLI_LOOPBACK:
        return False
    fwd = (handler.headers.get("X-Real-IP") or "").strip()
    if fwd:
        cand = fwd.split(",")[0].strip()
        return cand in CLI_LOOPBACK
    return True


def cli_valid(token, handler, creds):
    """Токен действителен только с 127.0.0.1 — даже украденный токен
    бесполезен из интернета (панель проверяет адрес подключения)."""
    if not cli_request_local(handler):
        return False
    stored = creds.get("cli_token") or ""
    if not stored or not token:
        return False
    got = hashlib.sha256(token.encode()).hexdigest()
    return hmac.compare_digest(got, stored)


def cli_login_allowed(ip):
    """Ограничение попыток hcp-login — отдельный счётчик, чтобы блокировка
    консольного входа не запирала вход в веб-интерфейс."""
    fails = CLI_FAILS.setdefault("cli:" + ip, [])
    fails[:] = [t for t in fails if time.time() - t < LOGIN_FAIL_WINDOW]
    return len(fails) < LOGIN_MAX_FAILS


def cli_login_failed(ip):
    CLI_FAILS.setdefault("cli:" + ip, []).append(time.time())
    _auth_log("cli-login-failed ip=%s" % ip)


def cli_login_ok(ip):
    CLI_FAILS.pop("cli:" + ip, None)
