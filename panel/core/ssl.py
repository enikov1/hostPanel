# -*- coding: utf-8 -*-
"""SSL-сертификаты: Let's Encrypt (certbot) и самоподписанные."""
import datetime as dt
import email.utils as _eu
import os
import re

from ..context import CTX, run, have
from .. import utils


def paths(domain):
    if not utils.valid_domain(domain or ""):
        raise ValueError("некорректный домен сертификата")
    root = os.path.realpath(os.path.join(CTX.home, "certs"))
    d = os.path.realpath(os.path.join(root, domain))
    if d != root and not d.startswith(root + os.sep):
        raise ValueError("путь сертификата вне папки панели")
    os.makedirs(d, exist_ok=True)
    return {"cert": os.path.join(d, domain + ".crt"),
            "key": os.path.join(d, domain + ".key"),
            "dir": d}


def _copy_live_cert(domain):
    """Копирует актуальный серт certbot из /etc/letsencrypt/live в панель.

    Конфиги nginx/apache ссылаются на копию в <home>/certs, поэтому
    автопродление без этого шага оставляло сайт со старым сертификатом
    (и через 90 дней HTTPS переставал работать). Возвращает (ok, err).
    """
    import shutil
    live = "/etc/letsencrypt/live/" + domain
    full = os.path.join(live, "fullchain.pem")
    key = os.path.join(live, "privkey.pem")
    if not (os.path.exists(full) and os.path.exists(key)):
        return False, "файлы %s не найдены" % live
    p = paths(domain)
    try:
        os.makedirs(os.path.dirname(p["cert"]), exist_ok=True)
        shutil.copy(full, p["cert"])
        shutil.copy(key, p["key"])
        os.chmod(p["key"], 0o600)
        return True, ""
    except OSError as e:
        return False, str(e)


def issue(site, kind, email=""):
    """Выпускает сертификат: letsencrypt (certbot) или selfsigned."""
    domain = site["domain"]
    if kind == "selfsigned" or CTX.demo:
        p = paths(domain)
        code, out, err = run(
            ["openssl", "req", "-x509", "-nodes", "-newkey", "rsa:2048",
             "-keyout", p["key"], "-out", p["cert"], "-days", "3650",
             "-subj", "/CN=%s" % domain], timeout=60)
        ok = CTX.demo or code == 0
        if ok:
            site["ssl"] = {"kind": "selfsigned", "domains": [domain],
                           "expires": (dt.date.today() +
                                       dt.timedelta(days=3650)).isoformat()}
            CTX.store.notify("Выпущен самоподписанный сертификат для %s"
                             % domain)
        return ok, ("" if ok else (err or out or "openssl недоступен"))
    if not have("certbot"):
        return False, ("certbot не установлен — установите его в разделе "
                       "«Установка ПО» панели (элемент «Certbot»)")
    # публичный порт 80/443 обслуживает nginx для ВСЕХ типов сайтов
    # (apache-режимы — через proxy_pass), поэтому и certbot должен
    # проверять домен через nginx; --apache ушёл бы на 8081
    plugin = "--nginx" if have("nginx") else "--apache"
    args = ["certbot", plugin, "-d", domain]
    # www добавляется в SAN только когда сайт действительно обслуживает
    # www (флаг www у сайта); поддомены никогда не имеют www-имени
    if site.get("www") and not site.get("parent"):
        args += ["-d", "www." + domain]
    # --expand: certbot обязан молча расширить существующий сертификат
    # (без него -non-interactive падает с вопросом «expand and replace?»)
    args += ["--expand", "--non-interactive", "--agree-tos",
             "--keep-until-expiring"]
    if email:
        args += ["-m", email]
    else:
        args += ["--register-unsafely-without-email"]
    code, out, err = run(args, timeout=180, as_root=True)
    ok = code == 0
    if ok:
        # certbot кладёт серт в /etc/letsencrypt/live — копируем в панельную
        # папку, на которую ссылается конфиг сайта
        copied, copy_err = _copy_live_cert(domain)
        if not copied:
            return False, "сертификат выпущен, но не скопирован: %s" % copy_err
        domains = [domain] + (["www." + domain]
                              if site.get("www") and not site.get("parent")
                              else [])
        site["ssl"] = {"kind": "letsencrypt", "domains": domains,
                       "expires": (dt.date.today() +
                                   dt.timedelta(days=90)).isoformat()}
        CTX.store.notify("Сертификат Let's Encrypt выпущен для %s" % domain)
    return ok, (err or out if not ok else "")


def delete(site):
    site["ssl"] = {"kind": "none", "domains": [], "expires": ""}
    if not CTX.demo and have("certbot"):
        run(["certbot", "delete", "--cert-name", site["domain"], "-n"],
            timeout=60, as_root=True)
    CTX.store.notify("Сертификат удалён: %s" % site["domain"])
    return True, ""


def _pem_ok(text, marker):
    return bool(text) and ("BEGIN " + marker) in text and \
        ("END " + marker) in text


def _openssl_stdin(args, pem):
    """openssl, читающий PEM из stdin (без временных файлов)."""
    return run(list(args) + ["-in", "/dev/stdin"], input_text=pem,
               timeout=20)


def issue_custom(site, cert_pem, key_pem, chain_pem=""):
    """Загружает готовый сертификат (в т.ч. wildcard) и проверяет пару.

    Ничего не пишем в конфиг, пока openssl не подтвердит, что сертификат
    и ключ читаются и подходят друг другу.
    """
    domain = site["domain"]
    cert_pem = str(cert_pem or "").strip()
    key_pem = str(key_pem or "").strip()
    chain_pem = str(chain_pem or "").strip()
    if not _pem_ok(cert_pem, "CERTIFICATE"):
        return False, "сертификат должен быть в PEM-формате (BEGIN CERTIFICATE)"
    if not _pem_ok(key_pem, "PRIVATE KEY"):
        return False, ("приватный ключ должен быть в PEM-формате "
                       "(BEGIN PRIVATE KEY)")
    if chain_pem and not _pem_ok(chain_pem, "CERTIFICATE"):
        return False, "цепочка должна быть в PEM-формате (BEGIN CERTIFICATE)"
    if len(cert_pem) + len(key_pem) + len(chain_pem) > 1_000_000:
        return False, "файлы слишком большие (максимум 1 МБ суммарно)"
    if CTX.demo:
        site["ssl"] = {"kind": "custom", "domains": [domain],
                       "expires": (dt.date.today() +
                                   dt.timedelta(days=365)).isoformat()}
        return True, ""
    code, out, err = _openssl_stdin(["openssl", "x509", "-noout"],
                                    cert_pem)
    if code != 0:
        return False, ("сертификат не читается: %s"
                       % ((err or out or "ошибка openssl")[:200]))
    code, out, err = _openssl_stdin(["openssl", "pkey", "-noout"], key_pem)
    if code != 0:
        return False, ("ключ не читается: %s"
                       % ((err or out or "ошибка openssl")[:200]))
    # для RSA-сертификата ключ обязан совпадать с сертификатом
    code1, out1, _ = _openssl_stdin(
        ["openssl", "x509", "-noout", "-modulus"], cert_pem)
    code2, out2, _ = _openssl_stdin(
        ["openssl", "rsa", "-noout", "-modulus"], key_pem)
    if code1 == 0 and code2 == 0 and out1.strip() != out2.strip():
        return False, "приватный ключ не соответствует сертификату"
    code, san, _ = _openssl_stdin(
        ["openssl", "x509", "-noout", "-ext", "subjectAltName"], cert_pem)
    domains = re.findall(r"DNS:([^,\s]+)", san or "")
    if not domains:
        code, subj, _ = _openssl_stdin(
            ["openssl", "x509", "-noout", "-subject"], cert_pem)
        m = re.search(r"CN\s*=\s*([^,/\s]+)", subj or "")
        if m:
            domains = [m.group(1)]
    if not domains:
        return False, "в сертификате не найден домен (CN/SAN)"
    domains = [d.lower() for d in domains if utils.valid_domain(d)]
    if not domains:
        return False, "в сертификате нет корректных доменных имён"
    if domain not in domains and not any(
            d.startswith("*.") and domain.endswith(d[1:])
            for d in domains):
        return False, ("сертификат выдан для %s, а не для %s"
                       % (", ".join(domains[:5]), domain))
    code, end, _ = _openssl_stdin(
        ["openssl", "x509", "-noout", "-enddate"], cert_pem)
    expires = ""
    m = re.search(r"notAfter=(.+)", end or "")
    if m:
        try:
            expires = _eu.parsedate_to_datetime(
                m.group(1).strip()).date().isoformat()
        except (TypeError, ValueError):
            expires = ""
    code, issuer, _ = _openssl_stdin(
        ["openssl", "x509", "-noout", "-issuer"], cert_pem)
    code, subject, _ = _openssl_stdin(
        ["openssl", "x509", "-noout", "-subject"], cert_pem)
    p = paths(domain)
    full = cert_pem + ("\n" + chain_pem if chain_pem else "") + "\n"
    try:
        with open(p["cert"], "w", encoding="utf-8") as f:
            f.write(full)
        with open(p["key"], "w", encoding="utf-8") as f:
            f.write(key_pem + "\n")
        os.chmod(p["key"], 0o600)
    except OSError as e:
        return False, "не удалось сохранить сертификат: %s" % e
    site["ssl"] = {
        "kind": "custom",
        "domains": domains,
        "expires": expires,
        "subject": re.sub(r"^subject=\s*", "", (subject or "").strip()),
        "issuer": re.sub(r"^issuer=\s*", "", (issuer or "").strip()),
    }
    CTX.store.notify("Загружен свой SSL-сертификат для %s" % domain)
    return True, ""


# --------------------------------------------------- автопродление --------
def cert_enddate(cert_path):
    """Дата окончания сертификата (YYYY-MM-DD) или '' — через openssl."""
    if not os.path.exists(cert_path):
        return ""
    code, out, _ = run(["openssl", "x509", "-enddate", "-noout",
                        "-in", cert_path], timeout=15)
    m = re.search(r"notAfter=(.+)", out or "")
    if code != 0 or not m:
        return ""
    try:
        parsed = _eu.parsedate_to_datetime(m.group(1).strip())
        return parsed.date().isoformat()
    except (TypeError, ValueError):
        return ""


def renew_all():
    """Продление Let's Encrypt и контроль сроков всех сертификатов.

    Вызывается из cron: `python3 -m panel --ssl-renew`. certbot renew
    продлевает только то, что истекает меньше чем через 30 дней; панель
    дополнительно сверяет фактические сроки с state.json и предупреждает,
    если какой-то сертификат истекает раньше чем через 14 дней."""
    store = CTX.store
    # IP-сертификат панели продлевается отдельным certbot (5.4+) и не
    # зависит от системного certbot/LE-сертификатов сайтов.
    try:
        from . import panelcert
        panelcert.renew()
    except Exception as e:  # noqa: BLE001 — продление панели не должно
        store.notify("Продление сертификата панели: %s" % str(e)[:200],
                     "warn")
    if CTX.demo or not have("certbot"):
        return
    le_sites = [s for s in store.data.get("sites", [])
                if (s.get("ssl") or {}).get("kind") == "letsencrypt"]
    if le_sites:
        code, out, err = run(["certbot", "renew", "--quiet"],
                             timeout=1800, as_root=True)
        if code != 0:
            store.notify("Автопродление SSL: ошибка certbot: %s"
                         % ((err or out or "неизвестная ошибка")[:200]),
                         "warn")
        # даже при частичной ошибке certbot мог продлить часть сертов —
        # переносим всё, что лежит в live/ (свежее или старое, неважно)
        for site in le_sites:
            okc, e = _copy_live_cert(site["domain"])
            if not okc:
                store.notify("Автопродление SSL: %s — %s"
                             % (site["domain"], e), "warn")
        from . import templates
        templates.webserver_reload()
    # фактические сроки сверяем для всех сертификатов (LE и самоподписанных)
    soon = []
    for site in store.data.get("sites", []):
        ssl = site.get("ssl") or {}
        if ssl.get("kind") in ("", "none"):
            continue
        exp = cert_enddate(paths(site["domain"])["cert"])
        if not exp:
            continue
        if exp != ssl.get("expires"):
            ssl["expires"] = exp
        try:
            days = (dt.date.fromisoformat(exp) - dt.date.today()).days
        except ValueError:
            continue
        if days <= 14:
            soon.append("%s (%s дн.)" % (site["domain"], max(days, 0)))
    store.save()
    if soon:
        store.notify("Сертификаты истекают менее чем через 14 дней: %s — "
                     "перевыпустите их в настройках сайта"
                     % ", ".join(soon), "warn")
