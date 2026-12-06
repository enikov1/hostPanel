# -*- coding: utf-8 -*-
"""Детальная информация о системе для главного экрана панели.

Данные читаются из /proc и statvfs — без сторонних библиотек.
В демо-режиме возвращаются правдоподобные фиксированные значения,
чтобы карточки и модальное окно «Подробнее» были наполнены.
"""
import os
import platform
import socket
import time

from .. import utils
from ..context import CTX, run, have

# псевдо-файловые системы, которые не являются дисками
_SKIP_FS = {
    "proc", "sysfs", "devtmpfs", "devpts", "tmpfs", "ramfs", "overlay",
    "cgroup", "cgroup2", "pstore", "securityfs", "debugfs", "tracefs",
    "configfs", "fusectl", "hugetlbfs", "mqueue", "bpf", "autofs",
    "binfmt_misc", "efivarfs", "rpc_pipefs", "nsfs", "squashfs",
}
_SKIP_MOUNT_PREFIX = ("/proc", "/sys", "/dev", "/run", "/snap", "/boot/efi")


def _read(path):
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            return f.read()
    except OSError:
        return ""


def _cpuinfo():
    model, mhz, physical = "", [], 0
    for line in _read("/proc/cpuinfo").splitlines():
        if ":" not in line:
            continue
        key, val = line.split(":", 1)
        key, val = key.strip(), val.strip()
        if key == "model name" and not model:
            model = val
        elif key == "cpu MHz":
            try:
                mhz.append(float(val))
            except ValueError:
                pass
        elif key == "cpu cores":
            try:
                physical = max(physical, int(val))
            except ValueError:
                pass
    return model, mhz, physical


def cpu_info():
    """Модель, текущая частота и число ядер процессора."""
    if CTX.demo:
        return {"model": "Intel Xeon Processor (Icelake)", "mhz": 1999.999,
                "cores": 4, "threads": 4, "physical": 4,
                "mhz_all": [1999.999] * 4}
    model, mhz, physical = _cpuinfo()
    cores = os.cpu_count() or 1
    threads = len(mhz) or cores
    return {
        "model": model or platform.processor() or "Неизвестный процессор",
        "mhz": round(sum(mhz) / len(mhz), 1) if mhz else 0.0,
        "cores": cores,
        "threads": threads,
        "physical": physical or cores,
        "mhz_all": [round(x, 1) for x in mhz[:64]],
    }


def _meminfo():
    info = {}
    for line in _read("/proc/meminfo").splitlines():
        if ":" not in line:
            continue
        key, val = line.split(":", 1)
        try:
            info[key] = int(val.strip().split()[0]) * 1024
        except (ValueError, IndexError):
            pass
    return info


def memory_info():
    """Оперативная память: всего/занято/свободно + кеш и буферы."""
    if CTX.demo:
        total, used = 16_000_000_000, 6_100_000_000
        return {"total": total, "used": used, "free": total - used,
                "available": total - used, "cached": 2_400_000_000,
                "buffers": 180_000_000,
                "percent": round(used * 100.0 / total, 1)}
    info = _meminfo()
    total = info.get("MemTotal", 0)
    free = info.get("MemFree", 0)
    available = info.get("MemAvailable", free)
    cached = info.get("Cached", 0) + info.get("SReclaimable", 0)
    buffers = info.get("Buffers", 0)
    used = max(0, total - available)
    return {"total": total, "used": used, "free": free,
            "available": available, "cached": cached, "buffers": buffers,
            "percent": round(used * 100.0 / total, 1) if total else 0}


def swap_info():
    """Файл подкачки: размер, занято, свободно."""
    if CTX.demo:
        total = 0
        used = 0
        return {"total": total, "used": used, "free": total,
                "percent": 0}
    info = _meminfo()
    total = info.get("SwapTotal", 0)
    free = info.get("SwapFree", 0)
    used = max(0, total - free)
    return {"total": total, "used": used, "free": free,
            "percent": round(used * 100.0 / total, 1) if total else 0}


def _mount_list():
    """Реальные файловые системы из /proc/mounts (без псевдо)."""
    mounts, seen = [], set()
    for line in _read("/proc/mounts").splitlines():
        parts = line.split()
        if len(parts) < 3:
            continue
        dev, mnt, fs = parts[0], parts[1].replace("\\040", " "), parts[2]
        if fs in _SKIP_FS and mnt != "/":
            continue
        if dev in seen:
            continue
        if any(mnt == p or mnt.startswith(p + "/") for p in
               _SKIP_MOUNT_PREFIX):
            continue
        # корень может быть overlay (контейнер/VPS) — его показываем всегда
        if not dev.startswith("/") and mnt != "/":
            continue
        seen.add(dev)
        mounts.append((dev, mnt, fs))
    # корень всегда первым
    mounts.sort(key=lambda x: (x[1] != "/", x[1]))
    return mounts


def disks_info():
    """Занятое место по реальным точкам монтирования."""
    if CTX.demo:
        total = int(18.72 * 1024 ** 3)
        used = int(12.4 * 1024 ** 3)
        return [{"mount": "/", "device": "/dev/vda1", "fs": "ext4",
                 "total": total, "used": used, "free": total - used,
                 "percent": round(used * 100.0 / total, 1)}]
    out = []
    for dev, mnt, fs in _mount_list()[:12]:
        try:
            st = os.statvfs(mnt)
        except OSError:
            continue
        total = st.f_blocks * st.f_frsize
        free = st.f_bfree * st.f_frsize
        if total <= 0:
            continue
        used = total - free
        out.append({"mount": mnt, "device": dev, "fs": fs,
                    "total": total, "used": used, "free": free,
                    "percent": round(used * 100.0 / total, 1)})
    return out[:12]


def load_avg():
    if CTX.demo:
        return [0.04, 0.02, 0.0]
    try:
        return [float(x) for x in _read("/proc/loadavg").split()[:3]]
    except ValueError:
        return [0.0, 0.0, 0.0]


def uptime_sec():
    if CTX.demo:
        return 975000.0   # 11 дней 6 часов 50 минут
    try:
        return float(_read("/proc/uptime").split()[0])
    except (ValueError, IndexError):
        return 0.0


def process_count():
    """Число процессов — количество числовых каталогов в /proc."""
    if CTX.demo:
        return 153
    try:
        return len([n for n in os.listdir("/proc") if n.isdigit()])
    except OSError:
        return 0


def os_info(detect_virt=True):
    """ОС, ядро, архитектура, виртуализация."""
    if CTX.demo:
        return {"name": "Debian GNU/Linux 12 (bookworm)",
                "kernel": "6.1.0-30-amd64", "arch": "x86_64",
                "hostname": "vps-demo", "virt": "kvm" if detect_virt else "",
                "timezone": "Europe/Moscow"}
    name = ""
    for line in _read("/etc/os-release").splitlines():
        if line.startswith("PRETTY_NAME="):
            name = line.split("=", 1)[1].strip().strip('"')
            break
    virt = ""
    if detect_virt and have("systemd-detect-virt"):
        code, out, _ = run(["systemd-detect-virt"], timeout=5)
        if code == 0:
            virt = (out or "").strip()
            if virt == "none":
                virt = ""
    tz = _read("/etc/timezone").strip()
    return {"name": name or platform.platform(),
            "kernel": platform.release(), "arch": platform.machine(),
            "hostname": socket.gethostname(), "virt": virt,
            "timezone": tz}


def top_processes(limit=10):
    """Самые нагруженные процессы: CPU, память и командная строка.

    limit=0 — вернуть все процессы (для окна «Информация о системе»,
    где счётчик и таблица должны совпадать).
    """
    if CTX.demo:
        rows = [
            {"pid": 1421, "name": "php-fpm8.2", "cpu": 12.4, "mem": 3.1,
             "rss": 512 * 1024 ** 2, "args": "php-fpm: pool example.ru"},
            {"pid": 855, "name": "mariadbd", "cpu": 6.8, "mem": 11.2,
             "rss": 1_800_000_000, "args": "/usr/sbin/mariadbd"},
            {"pid": 2140, "name": "node", "cpu": 4.2, "mem": 5.4,
             "rss": 880_000_000, "args": "node /var/www/api.example.ru/server.js"},
            {"pid": 731, "name": "nginx", "cpu": 3.1, "mem": 0.4,
             "rss": 64 * 1024 ** 2, "args": "nginx: worker process"},
            {"pid": 1902, "name": "postfix", "cpu": 1.2, "mem": 0.2,
             "rss": 32 * 1024 ** 2, "args": "/usr/lib/postfix/sbin/master"},
        ]
    else:
        code, out, _ = run(
            ["ps", "-eo", "pid,comm,pcpu,pmem,rss,args",
             "--sort=-pcpu", "--no-headers"], timeout=10)
        rows = []
        if code == 0:
            for line in (out or "").splitlines():
                parts = line.split(None, 5)
                if len(parts) < 5:
                    continue
                try:
                    rows.append({
                        "pid": int(parts[0]), "name": parts[1],
                        "cpu": float(parts[2]), "mem": float(parts[3]),
                        "rss": int(parts[4]) * 1024,
                        "args": (parts[5] if len(parts) > 5
                                 else parts[1])[:160],
                    })
                except ValueError:
                    continue
    if not limit or limit <= 0:
        return rows
    return rows[:limit]


def interfaces():
    """Сетевые интерфейсы с IPv4-адресами (без loopback)."""
    from . import ips
    return ips.local_addresses()


def summary():
    """Лёгкий срез для главного экрана (без ps/виртуализации)."""
    cpu = cpu_info()
    swap = swap_info()
    ram = memory_info()
    disks = disks_info()
    root = next((x for x in disks if x["mount"] == "/"),
                disks[0] if disks else {})
    osi = os_info(detect_virt=False)
    return {
        "cpu_model": cpu["model"], "cpu_mhz": cpu["mhz"],
        "cores": cpu["cores"], "threads": cpu["threads"],
        "swap": swap, "ram": ram, "processes": process_count(),
        "os": {"name": osi["name"], "kernel": osi["kernel"],
               "arch": osi["arch"], "hostname": osi["hostname"]},
        "disks": disks,
        "disk_total": root.get("total", 0),
        "disk_used": root.get("used", 0),
        "disk_percent": root.get("percent", 0),
    }


def details():
    """Полная информация для модального окна «Информация о системе»."""
    disk = disks_info()
    total = sum(x["total"] for x in disk) or 0
    used = sum(x["used"] for x in disk) or 0
    procs = top_processes(0)
    return {
        "os": os_info(),
        "cpu": cpu_info(),
        "ram": memory_info(),
        "swap": swap_info(),
        "disks": disk,
        "disk_total": total,
        "disk_used": used,
        "disk_percent": round(used * 100.0 / total, 1) if total else 0,
        "load": load_avg(),
        "uptime_sec": int(uptime_sec()),
        # счётчик и таблица — один и тот же снимок ps, чтобы числа
        # «всего процессов» и строк в таблице не расходились
        "processes": len(procs) if procs else process_count(),
        "top": procs,
        "interfaces": interfaces(),
        "server_time": utils.now_str(),
        "ts": time.time(),
    }
