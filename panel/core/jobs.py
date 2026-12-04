# -*- coding: utf-8 -*-
"""Короткоживущие фоновые операции с прогрессом для интерфейса.

Зачем: часть операций (создание сайта, выпуск SSL, создание базы)
занимает секунды и десятки секунд. Раньше запрос «висел» до конца, а
панель на это время блокировала остальные API глобальным STATE_LOCK —
пользователь видел «ничего не происходит». Теперь такие операции можно
запускать в фоне и опрашивать прогресс: какие шаги уже сделаны, какой
идёт сейчас.

Реестр живёт в памяти процесса: после перезапуска панели задачи
теряются (их результат уже применён к состоянию/файлам).
"""
import secrets
import threading
import time

from .. import utils

# сколько завершённых задач храним и сколько минут
MAX_JOBS = 40
KEEP_SECONDS = 30 * 60

JOBS = {}
_LOCK = threading.Lock()


def _gc_locked():
    """Под _LOCK: удаляем старые завершённые задачи."""
    now = time.time()
    finished = [(j.get("finished_ts") or 0, jid) for jid, j in JOBS.items()
                if not j.get("running")]
    for ts, jid in sorted(finished):
        if now - ts > KEEP_SECONDS:
            JOBS.pop(jid, None)
    while len(JOBS) > MAX_JOBS:
        finished.sort()
        if not finished:
            break
        _ts, jid = finished.pop(0)
        JOBS.pop(jid, None)


def start(kind, steps, fn):
    """Запускает fn(report) в отдельном потоке.

    steps — список пар (ключ, заголовок). fn сообщает о переходе к шагу
    вызовом report("ключ", "необязательный текст"). Возвращает int-id
    задачи для опроса.
    """
    jid = secrets.randbits(48)
    now = utils.now_str()
    titles = [{"key": k, "title": t, "state": "pending"} for k, t in steps]
    index = {k: i for i, (k, _t) in enumerate(steps)}
    with _LOCK:
        _gc_locked()
        JOBS[jid] = {
            "id": jid, "kind": kind, "running": True, "ok": None,
            "step": 0 if steps else -1, "steps": titles,
            "message": steps[0][1] if steps else "Выполняется…",
            "error": "", "result": None,
            "started": now, "finished": "", "finished_ts": 0,
            "started_ts": time.time(),
        }

    def report(key, message=""):
        with _LOCK:
            j = JOBS.get(jid)
            if not j:
                return
            i = index.get(key)
            if i is None:
                if message:
                    j["message"] = message
                return
            j["step"] = i
            for n, st in enumerate(j["steps"]):
                st["state"] = "done" if n < i else ("current" if n == i
                                                    else "pending")
            j["message"] = message or j["steps"][i]["title"]

    def runner():
        try:
            result = fn(report)
        except Exception as e:  # noqa: BLE001 — ошибка должна дойти до UI
            with _LOCK:
                j = JOBS.get(jid)
                if j:
                    j["running"] = False
                    j["ok"] = False
                    j["error"] = str(e) or "неизвестная ошибка"
                    j["message"] = "Ошибка"
                    j["finished"] = utils.now_str()
                    j["finished_ts"] = time.time()
                    if 0 <= j["step"] < len(j["steps"]):
                        j["steps"][j["step"]]["state"] = "error"
        else:
            with _LOCK:
                j = JOBS.get(jid)
                if j:
                    j["running"] = False
                    j["ok"] = True
                    j["result"] = result
                    j["message"] = "Готово"
                    j["finished"] = utils.now_str()
                    j["finished_ts"] = time.time()
                    for st in j["steps"]:
                        st["state"] = "done"

    threading.Thread(target=runner, name="job-%s" % kind,
                     daemon=True).start()
    return jid


def has_running(kind):
    """Есть ли незавершённая задача этого типа (защита от параллельной
    записи nginx-конфигов двумя созданиями сайтов)."""
    with _LOCK:
        return any(j.get("running") and j.get("kind") == kind
                   for j in JOBS.values())


def get(jid):
    """Копия состояния задачи (без ссылок на внутренние объекты)."""
    with _LOCK:
        j = JOBS.get(jid)
        if not j:
            return None
        d = dict(j)
        d["steps"] = [dict(s) for s in j["steps"]]
        d["elapsed"] = int((j.get("finished_ts") or time.time()) -
                           (j.get("started_ts") or time.time()))
        return d
