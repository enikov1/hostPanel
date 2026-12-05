# -*- coding: utf-8 -*-
"""Антивирус файлов сайта: ClamAV, фоновая проверка docroot.

Только чтение: панель ничего не удаляет и не карантинит автоматически,
а показывает найденные файлы и сигнатуру.
"""
import os

from .. import utils
from ..context import CTX, run, have, site_docroot_abs
from . import jobs


def status():
    if CTX.demo:
        return {"installed": True, "version": "ClamAV 1.0 (демо)",
                "db_age_days": 1, "demo": True}
    installed = have("clamscan")
    version, age = "", None
    if installed:
        code, out, _ = run(["clamscan", "--version"], timeout=20)
        if code == 0:
            version = (out or "").strip()[:200]
    d = "/var/lib/clamav"
    try:
        newest = max((os.path.getmtime(os.path.join(d, f))
                      for f in os.listdir(d)
                      if f.endswith((".cvd", ".cld"))), default=0)
        if newest:
            age = int((os_time() - newest) // 86400)
    except OSError:
        pass
    return {"installed": installed, "version": version,
            "db_age_days": age, "demo": False}


def os_time():
    import time
    return time.time()


def _scan(root):
    code, out, err = run(
        ["clamscan", "-r", "--infected", "--no-summary", root],
        timeout=3600, as_root=True)
    # clamscan: 0 — чисто, 1 — найдены угрозы, 2 — ошибка
    if code not in (0, 1):
        raise RuntimeError((err or out or "clamscan: ошибка")[:300])
    infected = []
    for line in (out or "").splitlines():
        if line.rstrip().endswith("FOUND") and ":" in line:
            path, _, sig = line.rpartition(":")
            infected.append({"path": path.strip(),
                             "signature": sig.replace("FOUND", "").strip()})
    return {"clean": not infected, "infected": infected,
            "raw": (out or "")[:100_000]}


def start_scan(site):
    if jobs.has_running("av-scan"):
        return None, "проверка уже выполняется"
    if not have("clamscan") and not CTX.demo:
        return None, "ClamAV не установлен — установите в «Установке ПО»"
    root = site_docroot_abs(site)

    def job(report):
        report("scan", "ClamAV проверяет файлы…")
        if CTX.demo:
            return {"clean": True, "infected": [], "raw": "демо: угроз нет"}
        return _scan(root)

    jid = jobs.start("av-scan",
                     [("scan", "Проверка файлов сайта")], job)
    return jid, ""
