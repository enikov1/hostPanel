# -*- coding: utf-8 -*-
"""Антивирус файлов сайта: ClamAV, фоновая проверка docroot.

Только чтение: панель ничего не удаляет и не карантинит автоматически,
а показывает найденные файлы и сигнатуру. Последний результат и краткая
история сохраняются в состоянии сайта, поэтому вкладка «Антивирус»
восстанавливает их после перехода на другие страницы и перезапуска панели.
"""
import os
import threading
import time

from .. import utils
from ..context import CTX, STATE_LOCK, run, have, site_docroot_abs

# Одна проверка на панель: ClamAV тяжёлый, параллельные запуски не нужны.
TASK = {
    "running": False, "done": False, "site_id": 0, "domain": "",
    "phase": "", "progress": 0, "log": [], "started": "",
    "started_ts": 0.0, "finished": "", "finished_ts": 0.0,
    "error": "", "result": None,
}
TASK_LOCK = threading.RLock()
MAX_HISTORY = 10
MAX_INFECTED = 500


def task_status():
    with TASK_LOCK:
        out = dict(TASK)
        out["log"] = list(TASK.get("log") or [])
        res = TASK.get("result")
        if isinstance(res, dict):
            res = dict(res)
            if isinstance(res.get("infected"), list):
                res["infected"] = [dict(x) for x in res["infected"]]
            out["result"] = res
        return out


def _task_log(line):
    with TASK_LOCK:
        TASK["log"].append("[%s] %s"
                           % (time.strftime("%H:%M:%S"), line))
        del TASK["log"][:-100]


def _task_progress(phase, pct, line=None):
    with TASK_LOCK:
        TASK["phase"] = phase
        TASK["progress"] = max(0, min(100, int(pct)))
    if line:
        _task_log(line)


def _clam_status():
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
            age = int((time.time() - newest) // 86400)
    except OSError:
        pass
    return {"installed": installed, "version": version,
            "db_age_days": age, "demo": False}


def status(site=None):
    data = _clam_status()
    data["task"] = task_status()
    if site is not None:
        av = site.get("av") or {}
        data["last"] = av.get("last")
        data["history"] = av.get("history") or []
    return data


def _count_files(root):
    count = 0
    try:
        for _base, _dirs, files in os.walk(root):
            count += len(files)
            if count >= 1_000_000:
                break
    except OSError:
        pass
    return count


def _scan(root, report):
    files = _count_files(root)
    report("scan", 15, "файлов: %d; ClamAV проверяет…" % files)
    t0 = time.time()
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
    report("scan", 95, "проверено файлов: %d" % files)
    return {"clean": not infected, "infected": infected,
            "files": files, "duration": max(1, int(time.time() - t0))}


def _make_last(result, started_ts, error=""):
    cs = _clam_status()
    infected = list(result.get("infected") or [])[:MAX_INFECTED]
    return {
        "created": utils.now_str(),
        "finished": utils.now_str(),
        "clean": bool(result.get("clean")) and not error,
        "infected": infected,
        "infected_count": len(result.get("infected") or []),
        "files": int(result.get("files") or 0),
        "duration": int(result.get("duration") or
                        max(1, time.time() - started_ts)),
        "error": str(error or "")[:400],
        "version": cs.get("version") or "",
        "db_age_days": cs.get("db_age_days"),
    }


def _persist(site, last):
    summary = {k: last.get(k) for k in (
        "created", "finished", "clean", "infected_count", "files",
        "duration", "error", "version", "db_age_days")}
    with STATE_LOCK:
        av = site.setdefault("av", {})
        av["last"] = last
        hist = av.setdefault("history", [])
        if not isinstance(hist, list):
            hist = av["history"] = []
        hist.insert(0, summary)
        del hist[MAX_HISTORY:]
        CTX.store.save()
    return last


def _notify_result(site, last):
    domain = site.get("domain") or ""
    err = last.get("error") or ""
    count = int(last.get("infected_count") or 0)
    if err:
        title = "Антивирус: %s — проверка не удалась" % domain
        level = "error"
        text = "Сайт: %s\nОшибка: %s" % (domain, err)
    elif count:
        title = "Антивирус: %s — найдено файлов: %d" % (domain, count)
        level = "error"
        lines = ["Сайт: %s" % domain,
                 "Найдено: %d" % count,
                 "Проверено файлов: %d" % int(last.get("files") or 0)]
        for x in (last.get("infected") or [])[:20]:
            lines.append("%s — %s" % (x.get("path"), x.get("signature")))
        text = "\n".join(lines)
    else:
        title = "Антивирус: %s — угроз не найдено" % domain
        level = "ok"
        text = ("Сайт: %s\nПроверено файлов: %d\nВремя: %s сек."
                % (domain, int(last.get("files") or 0),
                   int(last.get("duration") or 0)))
    try:
        CTX.store.notify(title, level)
        CTX.store.save()
    except Exception as e:  # noqa: BLE001
        utils.log("av notify: %s" % e)
    try:
        from . import notify
        notify.send_event("av", title, text)
    except Exception as e:  # noqa: BLE001
        utils.log("av external notify: %s" % e)


def start_scan(site):
    """Запускает проверку в фоне. (ok, message)."""
    if not CTX.demo and not have("clamscan"):
        return False, "ClamAV не установлен — установите в «Установке ПО»"
    try:
        root = site_docroot_abs(site)
    except Exception as e:  # noqa: BLE001
        return False, "не удалось определить папку сайта: %s" % str(e)[:200]
    with TASK_LOCK:
        if TASK["running"]:
            suffix = (" (%s)" % TASK["domain"]) if TASK.get("domain") else ""
            return False, "проверка уже выполняется" + suffix
        TASK.update(running=True, done=False, site_id=site.get("id") or 0,
                    domain=site.get("domain") or "", phase="подготовка",
                    progress=2, log=[], started=utils.now_str(),
                    started_ts=time.time(), finished="", finished_ts=0.0,
                    error="", result=None)
    _task_log("старт: %s" % (site.get("domain") or ""))

    def worker():
        started_ts = TASK.get("started_ts") or time.time()
        try:
            if CTX.demo:
                _task_progress("scan", 35, "ClamAV проверяет файлы…")
                time.sleep(1.2)
                files = _count_files(root)
                result = {"clean": True, "infected": [], "files": files,
                          "duration": 1, "raw": "демо: угроз нет"}
            else:
                result = _scan(root, _task_progress)
            last = _make_last(result, started_ts)
            _persist(site, last)
            with TASK_LOCK:
                TASK.update(result=last, progress=100, phase="готово",
                            running=False, done=True, finished=utils.now_str(),
                            finished_ts=time.time())
            _task_log("готово: %s" % (
                "угроз нет" if last["clean"] else
                "найдено %d" % last["infected_count"]))
            _notify_result(site, last)
        except Exception as e:  # noqa: BLE001 — ошибка должна дойти до UI
            err = str(e) or "неизвестная ошибка"
            last = _make_last({"files": 0, "infected": []}, started_ts, err)
            try:
                _persist(site, last)
            except Exception as pe:  # noqa: BLE001
                utils.log("av persist: %s" % pe)
            with TASK_LOCK:
                TASK.update(error=err[:400], result=last, progress=100,
                            phase="ошибка", running=False, done=True,
                            finished=utils.now_str(),
                            finished_ts=time.time())
            _task_log("ошибка: %s" % err[:400])
            _notify_result(site, last)

    threading.Thread(target=worker, daemon=True, name="av-scan").start()
    return True, "проверка запущена"
