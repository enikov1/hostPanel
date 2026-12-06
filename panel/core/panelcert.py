# -*- coding: utf-8 -*-
"""HTTPS панели: Let's Encrypt-сертификат прямо на публичный IP.

Системный certbot (2.9 в Ubuntu 24.04) не умеет IP-сертификаты, поэтому
для панели используется отдельный certbot 5.4+ в venv и отдельный
ACME-каталог. Сертификаты сайтов и /etc/letsencrypt не затрагиваются.

Сертификат Let's Encrypt для IP живёт около 6 дней, поэтому продление
запускается каждые 6 часов и контролируется отдельно от сайтов.
"""
import datetime as dt
import ipaddress
import os
import re
import shutil
import stat
import threading
import time

from .. import config, utils
from ..context import CTX, STATE_LOCK, run
from . import templates

CERTBOT_MIN = (5, 4)
CERTBOT_SPEC = "certbot>=5.4,<6"
RENEW_WINDOW = "2 days"
TASK = {"running": False, "kind": "", "log": [], "started": "",
        "error": "", "done": False}
LOCK = threading.RLock()


# ------------------------------------------------------------------ пути --
def home():
    return CTX.home or config.DEFAULT_HOME


def cert_paths():
    d = os.path.join(home(), "certs", "panel")
    return {
        "dir": d,
        "cert": os.path.join(d, "panel.crt"),
        "key": os.path.join(d, "panel.key"),
        "bak_cert": os.path.join(d, "panel.crt.selfsigned.bak"),
        "bak_key": os.path.join(d, "panel.key.selfsigned.bak"),
    }


def certbot_paths():
    d = os.path.join(home(), "tools", "certbot")
    return {"dir": d, "bin": os.path.join(d, "bin", "certbot"),
            "pip": os.path.join(d, "bin", "pip")}


def acme_paths():
    root = os.path.join(cert_paths()["dir"], "acme")
    return {
        "root": root,
        "config": os.path.join(root, "config"),
        "work": os.path.join(root, "work"),
        "logs": os.path.join(root, "logs"),
        "lineage": os.path.join(root, "config", "live", "hostpanel-ip"),
        "renewal": os.path.join(root, "config", "renewal",
                                "hostpanel-ip.conf"),
        "hook_dir": os.path.join(root, "config", "renewal-hooks",
                                 "deploy"),
        "hook": os.path.join(root, "config", "renewal-hooks", "deploy",
                             "hostpanel-panel-cert.sh"),
    }


def webroot():
    return "/var/www/hostpanel-acme"


def vhost_path():
    return "/etc/nginx/conf.d/hostpanel-acme.conf"


def panel_tls_port():
    """Внешний HTTPS-порт панели: env, затем listen из admin-конфига."""
    env = os.environ.get("PANEL_TLS_PORT", "").strip()
    if env.isdigit():
        return int(env)
    try:
        text = utils.read_text_file(
            "/etc/nginx/sites-available/hostpanel-admin.conf") or ""
    except OSError:
        return 7222
    for m in re.finditer(
            r"(?m)^\s*listen\s+(?:\[[^\]]+\]:)?(\d+)\s+ssl", text):
        port = int(m.group(1))
        if port != 443:
            return port
    return 7222


def name():
    return "hostpanel-ip"


# --------------------------------------------------------------- журнал --
def _log(line):
    ts = time.strftime("%H:%M:%S")
    with LOCK:
        TASK["log"].append("[%s] %s" % (ts, line))
        del TASK["log"][:-400]


def task_status():
    with LOCK:
        out = dict(TASK)
        out["log"] = list(TASK["log"])
        return out


def _start(kind, fn):
    with LOCK:
        if TASK["running"]:
            return False, "операция с сертификатом панели уже выполняется"
        TASK.update(running=True, kind=kind, log=[], started=utils.now_str(),
                    error="", done=False)
    if CTX.demo:
        # демо: выполняем сразу, чтобы smoke-тест не ловил «уже идёт»
        try:
            fn()
        except Exception as e:  # noqa: BLE001
            with LOCK:
                TASK["error"] = str(e)[:300]
            _log("ошибка: %s" % str(e)[:300])
        finally:
            with LOCK:
                TASK["running"] = False
                TASK["done"] = True
        return True, ""
    def worker():
        try:
            fn()
        except Exception as e:  # noqa: BLE001 — задача не должна падать
            with LOCK:
                TASK["error"] = str(e)[:300]
            _log("ошибка: %s" % str(e)[:300])
            _notify("Ошибка HTTPS панели", str(e)[:500], "warn")
        finally:
            with LOCK:
                TASK["running"] = False
                TASK["done"] = True
            try:
                CTX.store.save()
            except Exception:  # noqa: BLE001
                pass
    threading.Thread(target=worker, daemon=True).start()
    return True, ""


# --------------------------------------------------------------- публичный IP --
def public_ip():
    """Первый публичный IPv4 сервера (тот же, что показывает установщик)."""
    try:
        from .health import _server_public_ip
        ip = _server_public_ip()
        if ip:
            return ip
    except Exception:  # noqa: BLE001
        pass
    try:
        code, out, _ = run(["hostname", "-I"], timeout=10)
        for part in (out or "").split():
            if ":" in part:
                continue
            try:
                addr = ipaddress.ip_address(part)
            except ValueError:
                continue
            if addr.version == 4 and addr.is_global:
                return str(addr)
    except Exception:  # noqa: BLE001
        pass
    return ""


# --------------------------------------------------------------- certbot --
def _parse_version(text):
    m = re.search(r"(\d+)\.(\d+)", text or "")
    if not m:
        return ()
    return (int(m.group(1)), int(m.group(2)))


def _certbot_error(out, err):
    """Короткая суть ошибки certbot без deprecation-шума."""
    text = (out or "") + "\n" + (err or "")
    clean = []
    for line in text.splitlines():
        s = line.strip()
        if not s:
            continue
        low = s.lower()
        if ("cryptographydeprecationwarning" in low
                or s.startswith("from cryptography")
                or s.startswith("from acme")
                or "saving debug log" in low
                or "deprecated" in low):
            continue
        clean.append(s)
    for s in clean:
        low = s.lower()
        if (low.startswith(("detail:", "type:", "identifier:"))
                or "invalid response" in low
                or "some challenges have failed" in low
                or "too many" in low):
            return s[:400]
    return " ".join(clean[-6:])[:400] or "неизвестная ошибка certbot"


def certbot_version():
    """(кортеж, строка) для панельного certbot; пусто — не установлен."""
    p = certbot_paths()
    if os.path.exists(p["bin"]):
        code, out, err = run([p["bin"], "--version"], timeout=30)
        if code == 0:
            text = (out or err or "").strip().splitlines()
            raw = text[0] if text else ""
            m = re.search(r"(\d+\.\d+(?:\.\d+)?)", raw)
            clean = m.group(1) if m else raw
            return _parse_version(raw), clean
    return (), ""


def system_certbot_version():
    code, out, err = run(["certbot", "--version"], timeout=30)
    if code != 0:
        return ""
    lines = (out or err or "").strip().splitlines()
    return lines[0] if lines else ""


def _apt_try(pkg, log):
    """apt-get install с повтором после apt-get update. True при успехе."""
    for attempt in (0, 1):
        log("устанавливаю пакет %s…" % pkg)
        code, out, err = run(
            ["apt-get", "install", "-y", pkg], timeout=900, as_root=True,
            env={"DEBIAN_FRONTEND": "noninteractive"})
        if code == 0:
            log("пакет %s установлен" % pkg)
            return True
        if attempt == 0:
            log("не удалось: %s; обновляю индексы apt…"
                % (err or out or "")[-160:])
            run(["apt-get", "update", "-qq"], timeout=600, as_root=True,
                env={"DEBIAN_FRONTEND": "noninteractive"})
    log("не удалось установить %s: %s" % (pkg, (err or out or "")[-200:]))
    return False


def _python_xy():
    code, out, _ = run(
        ["python3", "-c",
         "import sys; print('%d.%d' % sys.version_info[:2])"], timeout=20)
    return out.strip() if code == 0 else ""


def _install_venv_support(log):
    """python3-venv и python3.X-venv (иначе создание venv падает)."""
    ver = _python_xy()
    pkgs = []
    if ver:
        pkgs.append("python3.%s-venv" % ver)
    pkgs.append("python3-venv")
    for pkg in pkgs:
        if _apt_try(pkg, log):
            return True
    return False


def _create_venv(tools, log):
    """Создаёт venv; при ошибке доставляет python3.X-venv и повторяет."""
    # недоделанный venv от прошлой попытки мешает повтору
    shutil.rmtree(tools["dir"], ignore_errors=True)
    log("создаю отдельный venv для certbot…")
    code, out, err = run(["python3", "-m", "venv", tools["dir"]],
                         timeout=180, as_root=True)
    if code != 0:
        log("venv не создался: %s" % (err or out or "")[-300:])
        if not _install_venv_support(log):
            raise RuntimeError(
                "не удалось установить python3-venv — проверьте apt и "
                "повторите: %s" % (err or out or "")[-250:])
        shutil.rmtree(tools["dir"], ignore_errors=True)
        log("повторяю создание venv…")
        code, out, err = run(["python3", "-m", "venv", tools["dir"]],
                             timeout=180, as_root=True)
        if code != 0:
            raise RuntimeError("не удалось создать venv: %s"
                               % (err or out or "")[-300:])
    pip = tools["pip"]
    if not os.path.exists(pip):
        py = os.path.join(tools["dir"], "bin", "python3")
        log("pip в venv отсутствует — запускаю ensurepip…")
        code, out, err = run([py, "-m", "ensurepip", "--upgrade"],
                             timeout=300, as_root=True)
        if code != 0:
            raise RuntimeError("не удалось установить pip в venv: %s"
                               % (err or out or "")[-300:])


def ensure_certbot(log=_log):
    """Гарантирует certbot >= 5.4 в отдельном venv. Возвращает версию."""
    ver, text = certbot_version()
    if ver and ver >= CERTBOT_MIN:
        log("certbot %s уже установлен" % text)
        return text
    if CTX.demo:
        log("демо: certbot не устанавливается")
        return "5.4.0 (демо)"
    tools = certbot_paths()
    os.makedirs(tools["dir"], exist_ok=True)
    if not os.path.exists(tools["bin"]):
        _create_venv(tools, log)
    log("устанавливаю certbot %s (pip)…" % CERTBOT_SPEC)
    run([tools["pip"], "install", "--no-cache-dir", "--upgrade", "pip"],
        timeout=600, as_root=True)
    code, out, err = run([tools["pip"], "install", "--no-cache-dir",
                          CERTBOT_SPEC], timeout=1200, as_root=True)
    if code != 0:
        raise RuntimeError("pip не установил certbot: %s"
                           % (err or out or "")[-400:])
    ver, text = certbot_version()
    if not ver or ver < CERTBOT_MIN:
        raise RuntimeError("установлен certbot %s, нужен >= %s"
                           % (text or "?", ".".join(map(str, CERTBOT_MIN))))
    log("certbot %s установлен" % text)
    return text


# ----------------------------------------------------------------- nginx --
def _acme_vhost(ip):
    # Важно: listen именно <IP>:80, а не 80. Сайт часто слушает
    # <IP>:80 со своим server_name и редиректом на HTTPS; wildcard-
    # vhost в этот listen-сокет не попадает, и LE получает 404.
    listen = ("[%s]:80" % ip) if ":" in ip else ("%s:80" % ip)
    return """# HostPanel: ACME HTTP-01 для IP-сертификата панели.
# Файл управляется панелью (Настройки → Безопасность → HTTPS панели).
server {
    listen %s;
    server_name %s;
    location ^~ /.well-known/acme-challenge/ {
        root %s;
        default_type text/plain;
    }
    location / { return 404; }
}
""" % (listen, ip, webroot())


def ensure_acme_vhost(ip, log=_log):
    """Пишет vhost для HTTP-01 и проверяет nginx. Возвращает True."""
    if CTX.demo:
        log("демо: ACME-vhost не создаётся")
        return True
    try:
        os.makedirs(os.path.join(webroot(), ".well-known", "acme-challenge"),
                    exist_ok=True)
        os.chmod(webroot(), 0o755)
    except OSError as e:
        raise RuntimeError("не удалось создать webroot: %s" % e)
    path = vhost_path()
    old = templates.read_conf(path)
    text = _acme_vhost(ip)
    try:
        templates.write_text_atomic(path, text)
        okc, err = templates.nginx_test()
        if okc:
            code, out, e = run(["systemctl", "reload", "nginx"],
                               timeout=30, as_root=True)
            if code != 0:
                raise RuntimeError("nginx не перезагрузился: %s"
                                   % (e or out or "")[:300])
            log("ACME-vhost для %s готов" % ip)
            return True
    except Exception:
        if old is None:
            try:
                os.remove(path)
            except OSError:
                pass
        else:
            templates.write_text_atomic(path, old)
        raise
    # сюда не доходим: nginx_test вернул ошибку
    if old is None:
        try:
            os.remove(path)
        except OSError:
            pass
    else:
        templates.write_text_atomic(path, old)
    raise RuntimeError("nginx не принял ACME-vhost: %s" % (err or "?"))


def _write_deploy_hook():
    p = acme_paths()
    os.makedirs(p["hook_dir"], exist_ok=True)
    cp = cert_paths()
    text = """#!/bin/sh
# HostPanel: после продления IP-сертификата панели.
set -eu
lineage="${RENEWED_LINEAGE:-}"
[ "$lineage" = "%s" ] || exit 0
install -m 644 "$lineage/fullchain.pem" "%s"
install -m 600 "$lineage/privkey.pem" "%s"
nginx -t
systemctl reload nginx
""" % (p["lineage"], cp["cert"], cp["key"])
    templates.write_text_atomic(p["hook"], text)
    os.chmod(p["hook"], stat.S_IRWXU | stat.S_IRGRP | stat.S_IXGRP |
             stat.S_IROTH | stat.S_IXOTH)


def _set_renew_window():
    """Для 6-дневного сертификата стандартные 30 дней недопустимы."""
    p = acme_paths()
    if not os.path.exists(p["renewal"]):
        return
    with open(p["renewal"], "r", encoding="utf-8") as f:
        text = f.read()
    if re.search(r"(?m)^\s*renew_before_expiry\s*=", text):
        text = re.sub(r"(?m)^\s*renew_before_expiry\s*=.*$",
                      "renew_before_expiry = " + RENEW_WINDOW, text)
    elif "[renewalparams]" in text:
        text = text.replace("[renewalparams]",
                            "[renewalparams]\nrenew_before_expiry = "
                            + RENEW_WINDOW, 1)
    else:
        text += "\n[renewalparams]\nrenew_before_expiry = %s\n" % RENEW_WINDOW
    templates.write_text_atomic(p["renewal"], text)


# --------------------------------------------------------------- сертификат --
def _cert_info():
    cp = cert_paths()
    info = {"exists": False, "kind": "missing", "subject": "",
            "issuer": "", "expires": "", "days_left": None, "san": ""}
    if not os.path.exists(cp["cert"]):
        return info
    info["exists"] = True
    code, out, err = run(["openssl", "x509", "-noout", "-subject",
                          "-issuer", "-enddate", "-ext", "subjectAltName",
                          "-in", cp["cert"]], timeout=20)
    text = out or err or ""
    for line in text.splitlines():
        low = line.lower()
        if low.startswith("subject="):
            info["subject"] = line.split("=", 1)[1].strip()
        elif low.startswith("issuer="):
            info["issuer"] = line.split("=", 1)[1].strip()
        elif low.startswith("notafter="):
            try:
                import email.utils as eu
                d = eu.parsedate_to_datetime(
                    line.split("=", 1)[1].strip()).date()
                info["expires"] = d.isoformat()
                info["days_left"] = (d - dt.date.today()).days
            except (TypeError, ValueError):
                pass
        elif "ip address:" in low:
            info["san"] = line.split(":", 1)[1].strip()
    if "let's encrypt" in info["issuer"].lower():
        info["kind"] = "letsencrypt-ip"
    else:
        info["kind"] = "selfsigned"
    return info


def _state():
    with STATE_LOCK:
        return CTX.store.data.setdefault("settings", {}).setdefault(
            "panel_ssl", {})


def _save_state(**kw):
    with STATE_LOCK:
        st = CTX.store.data.setdefault("settings", {}).setdefault(
            "panel_ssl", {})
        st.update(kw)
        CTX.store.save()


def _notify(subject, text, level="info"):
    try:
        CTX.store.notify(text, level)
    except Exception:  # noqa: BLE001
        pass
    try:
        from . import notify
        notify.send_event("cert", subject, text)
    except Exception:  # noqa: BLE001
        pass


def _deploy(lineage, log=_log):
    """Копирует fullchain/privkey в пути панели с откатом при ошибке nginx."""
    cp = cert_paths()
    full = os.path.join(lineage, "fullchain.pem")
    key = os.path.join(lineage, "privkey.pem")
    if not (os.path.exists(full) and os.path.exists(key)):
        raise RuntimeError("certbot не создал %s" % lineage)
    os.makedirs(cp["dir"], exist_ok=True)
    if not os.path.exists(cp["bak_cert"]) and os.path.exists(cp["cert"]):
        shutil.copy2(cp["cert"], cp["bak_cert"])
        if os.path.exists(cp["key"]):
            shutil.copy2(cp["key"], cp["bak_key"])
        os.chmod(cp["bak_key"], 0o600)
    old_cert = None
    old_key = None
    try:
        if os.path.exists(cp["cert"]):
            with open(cp["cert"], "rb") as f:
                old_cert = f.read()
        if os.path.exists(cp["key"]):
            with open(cp["key"], "rb") as f:
                old_key = f.read()
        shutil.copyfile(full, cp["cert"])
        shutil.copyfile(key, cp["key"])
        os.chmod(cp["cert"], 0o644)
        os.chmod(cp["key"], 0o600)
        okc, err = templates.nginx_test()
        if not okc:
            raise RuntimeError("nginx -t: %s" % (err or "?"))
        code, out, e = run(["systemctl", "reload", "nginx"], timeout=30,
                           as_root=True)
        if code != 0:
            raise RuntimeError("nginx reload: %s" % (e or out or "?")[:300])
    except Exception:
        if old_cert is not None:
            with open(cp["cert"], "wb") as f:
                f.write(old_cert)
        if old_key is not None:
            with open(cp["key"], "wb") as f:
                f.write(old_key)
        raise
    log("сертификат установлен в %s" % cp["cert"])


def _certbot_cmd(extra):
    p = certbot_paths()
    a = acme_paths()
    return [p["bin"], "--config-dir", a["config"], "--work-dir", a["work"],
            "--logs-dir", a["logs"]] + list(extra)


def issue_ip(log=_log, dry_run=False, force=False):
    if CTX.demo:
        log("демо: сертификат для IP не выпускается")
        return
    ip = public_ip()
    if not ip:
        raise RuntimeError("не удалось определить публичный IPv4 панели")
    try:
        if not ipaddress.ip_address(ip).is_global:
            raise RuntimeError("IP %s не публичный" % ip)
    except ValueError:
        raise RuntimeError("некорректный IP панели: %s" % ip)
    ensure_certbot(log)
    ensure_acme_vhost(ip, log)
    os.makedirs(acme_paths()["config"], exist_ok=True)
    _write_deploy_hook()
    args = ["certonly", "--webroot", "-w", webroot(),
            "--ip-address", ip, "--preferred-profile", "shortlived",
            "--cert-name", name(), "--non-interactive", "--agree-tos",
            "--register-unsafely-without-email"]
    if force:
        args.append("--force-renewal")
    if dry_run:
        args.append("--dry-run")
    log("запускаю certbot для IP %s%s…" %
        (ip, " (проверка, без выпуска)" if dry_run else ""))
    code, out, err = run(_certbot_cmd(args), timeout=900, as_root=True)
    text = (out or "") + ("\n" + err if err else "")
    for line in text.splitlines()[-20:]:
        s = line.strip()
        if not s or "CryptographyDeprecationWarning" in s or \
                s.startswith("from cryptography") or \
                "Saving debug log" in s:
            continue
        log(s)
    if code != 0:
        raise RuntimeError("certbot: %s" % _certbot_error(out, err))
    if dry_run:
        log("проверка certbot пройдена")
        return
    _set_renew_window()
    _deploy(acme_paths()["lineage"], log)
    info = _cert_info()
    _save_state(kind=info["kind"], ip=ip, expires=info["expires"],
                issued=utils.now_str(), last_renew=utils.now_str(),
                last_error="")
    _rewrite_cron()
    _notify("HTTPS панели включён",
            "Сертификат Let's Encrypt для %s выпущен, действует до %s."
            % (ip, info["expires"] or "?"), "ok")
    log("готово: сертификат для %s действует до %s"
        % (ip, info["expires"] or "?"))


def renew(log=_log, force=False):
    if CTX.demo:
        log("демо: продление не требуется")
        return False
    if not is_configured():
        log("сертификат панели не настроен")
        return False
    ensure_certbot(log)
    args = ["renew", "--cert-name", name(), "--quiet", "--no-random-sleep-on-renew"]
    if force:
        args.append("--force-renewal")
    log("проверяю продление сертификата панели…")
    code, out, err = run(_certbot_cmd(args), timeout=1800, as_root=True)
    if code != 0:
        msg = _certbot_error(out, err)
        _save_state(last_error=msg)
        _notify("Не удалось продлить сертификат панели", msg, "warn")
        raise RuntimeError("certbot renew: %s" % msg)
    # deploy-hook обычно уже скопировал файлы; повторяем идемпотентно
    lineage = acme_paths()["lineage"]
    if os.path.isdir(lineage):
        _deploy(lineage, log)
    info = _cert_info()
    _save_state(kind=info["kind"], expires=info["expires"],
                last_renew=utils.now_str(), last_error="")
    log("проверка завершена, сертификат до %s" % (info["expires"] or "?"))
    return True


def ensure_fresh_async():
    """Старт панели/ночной cron: продлить, если осталось <= 2 дней."""
    if CTX.demo or not is_configured():
        return
    info = _cert_info()
    days = info.get("days_left")
    if days is None or days > 2:
        return
    def job():
        try:
            renew()
        except Exception as e:  # noqa: BLE001
            utils.log("panelcert: %s" % e)
    threading.Thread(target=job, daemon=True).start()


def start_enable(dry_run=False, force=False):
    return _start("issue", lambda: issue_ip(dry_run=dry_run, force=force))


def start_renew(force=False):
    return _start("renew", lambda: renew(force=force))


def start_reset():
    return _start("reset", reset_selfsigned)


def _remove_lineage():
    """Убирает настройки LE-сертификата панели (аккаунт не трогаем)."""
    a = acme_paths()
    try:
        if os.path.exists(a["renewal"]):
            os.remove(a["renewal"])
    except OSError:
        pass
    for sub in ("live", "archive"):
        d = os.path.join(a["config"], sub, name())
        try:
            if os.path.isdir(d):
                shutil.rmtree(d, ignore_errors=True)
            elif os.path.exists(d):
                os.remove(d)
        except OSError:
            pass


def reset_selfsigned(log=_log):
    cp = cert_paths()
    if CTX.demo:
        log("демо: self-signed не перегенерируется")
        return
    if os.path.exists(cp["bak_cert"]) and os.path.exists(cp["bak_key"]):
        log("возвращаю сохранённый самоподписанный сертификат…")
        shutil.copyfile(cp["bak_cert"], cp["cert"])
        shutil.copyfile(cp["bak_key"], cp["key"])
        os.chmod(cp["cert"], 0o644)
        os.chmod(cp["key"], 0o600)
    else:
        ip = public_ip() or "hostpanel"
        log("выпускаю новый самоподписанный сертификат для %s…" % ip)
        os.makedirs(cp["dir"], exist_ok=True)
        code, out, err = run(
            ["openssl", "req", "-x509", "-nodes", "-newkey", "rsa:2048",
             "-days", "3650", "-keyout", cp["key"], "-out", cp["cert"],
             "-subj", "/CN=%s" % ip,
             "-addext", "subjectAltName=IP:%s" % ip],
            timeout=120, as_root=True)
        if code != 0:
            raise RuntimeError("openssl: %s" % (err or out or "?"))
        os.chmod(cp["key"], 0o600)
    okc, err = templates.nginx_test()
    if not okc:
        raise RuntimeError("nginx -t: %s" % (err or "?"))
    run(["systemctl", "reload", "nginx"], timeout=30, as_root=True)
    _remove_lineage()
    _save_state(kind="selfsigned", expires=_cert_info()["expires"],
                last_error="")
    _rewrite_cron()
    _notify("HTTPS панели", "Возвращён самоподписанный сертификат", "info")
    log("готово: используется самоподписанный сертификат")


def is_configured():
    """Настроен ли LE-сертификат панели (для cron/статуса)."""
    p = acme_paths()
    return os.path.exists(p["renewal"]) and os.path.exists(
        certbot_paths()["bin"])


def _rewrite_cron():
    if CTX.demo:
        return
    try:
        from . import services
        services.cron_write_system(
            services._cron_system_jobs(CTX.store.data))
    except Exception as e:  # noqa: BLE001
        utils.log("panelcert cron: %s" % e)


def status():
    cp = cert_paths()
    if CTX.demo:
        info = {
            "exists": True, "kind": "selfsigned", "subject": "CN=demo",
            "issuer": "HostPanel demo", "san": "IP:203.0.113.10",
            "expires": (dt.date.today() +
                        dt.timedelta(days=3650)).isoformat(),
            "days_left": 3650,
        }
        ip = "203.0.113.10"
    else:
        info = _cert_info()
        ip = ""
    ver, ver_text = certbot_version()
    sys_ver = system_certbot_version()
    p = acme_paths()
    with STATE_LOCK:
        st = dict(CTX.store.data.get("settings", {}).get("panel_ssl") or {})
    ip = ip or st.get("ip") or public_ip()
    # У LE-сертификата для IP нет CN: Subject пустой, имя только в SAN.
    # Показываем в карточке понятное «IP 1.2.3.4», а не прочерк.
    if info.get("exists") and not info.get("subject"):
        san = (info.get("san") or "").strip()
        info["subject"] = ("IP " + san) if san else (
            ("IP " + ip) if ip else "Let's Encrypt")
    return {
        "ok": True,
        "ip": ip,
        "tls_port": panel_tls_port(),
        "cert": info,
        "cert_path": cp["cert"],
        "backup": os.path.exists(cp["bak_cert"]),
        "certbot": {
            "installed": bool(ver),
            "version": ver_text,
            "ok": bool(ver) and ver >= CERTBOT_MIN,
            "path": certbot_paths()["bin"],
            "system_version": sys_ver,
        },
        "acme": {
            "configured": is_configured(),
            "vhost": os.path.exists(vhost_path()),
            "webroot": os.path.exists(webroot()),
            "renewal": p["renewal"],
        },
        "renew_enabled": is_configured(),
        "last_error": st.get("last_error", ""),
        "renew_window": RENEW_WINDOW,
        "task": task_status(),
    }
