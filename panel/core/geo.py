# -*- coding: utf-8 -*-
"""Страна IP по локальной базе GeoLite2-Country (MMDB, без внешних API).

База уже ставится панелью для nginx geoip2:
    /usr/share/GeoIP/GeoLite2-Country.mmdb

Читаем её чистым Python (stdlib): бинарное дерево + data section MMDB.
Если базы нет или файл повреждён — lookup возвращает пустую страну,
интерфейс просто не показывает флаг.
"""
import ipaddress
import os
import struct
import threading

from .. import config
from .. import utils
from . import cdn

DB_PATH = (os.environ.get("HOSTPANEL_GEO_DB")
           or "/usr/share/GeoIP/GeoLite2-Country.mmdb")
MARKER = b"\xab\xcd\xefMaxMind.com"
_POINTER_OFFSETS = (0, 0, 2048, 526336)
_CACHE = {}
_CACHE_MAX = 8192
_LOCK = threading.RLock()
_READER = None
_READER_MTIME = 0.0
_LOAD_FAILED = False


class _Reader:
    """Минимальный читатель GeoLite2-Country MMDB."""

    def __init__(self, path):
        with open(path, "rb") as f:
            self.buf = f.read()
        pos = self.buf.rfind(MARKER, max(0, len(self.buf) - 128 * 1024))
        if pos < 0:
            raise ValueError("MMDB metadata not found")
        self.data_end = pos
        meta, _ = self._decode(pos + len(MARKER), 0)
        if not isinstance(meta, dict):
            raise ValueError("MMDB metadata is not a map")
        self.node_count = int(meta["node_count"])
        self.record_size = int(meta["record_size"])
        self.ip_version = int(meta.get("ip_version", 6))
        self.node_bytes = self.record_size // 4
        self.tree_size = self.node_count * self.node_bytes
        self.tree_base = self.tree_size - self.node_count
        self.data_start = self.tree_size + 16
        self.ipv4_start = 0
        if self.ip_version == 6:
            node = 0
            for _ in range(96):
                if node >= self.node_count:
                    break
                node = self._node(node, 0)
            self.ipv4_start = node

    def _decode(self, off, pbase, depth=0):
        if depth > 32:
            raise ValueError("MMDB nesting too deep")
        buf = self.buf
        ctrl = buf[off]
        off += 1
        typ = ctrl >> 5
        size = ctrl & 0x1F
        if typ == 0:
            typ = buf[off] + 7
            off += 1
        if typ == 1:  # pointer
            psize = (size >> 3) + 1
            raw = buf[off:off + psize]
            off += psize
            ptr = int.from_bytes(raw, "big")
            if psize < 4:
                ptr |= (size & 0x7) << (psize * 8)
                ptr += _POINTER_OFFSETS[psize]
            return self._decode(ptr + pbase, pbase, depth + 1)[0], off
        if size >= 29:
            if size == 29:
                size = 29 + buf[off]
                off += 1
            elif size == 30:
                size = 285 + int.from_bytes(buf[off:off + 2], "big")
                off += 2
            else:
                size = 65821 + int.from_bytes(buf[off:off + 3], "big")
                off += 3
        if typ == 2:  # UTF-8 string
            return buf[off:off + size].decode("utf-8", "replace"), off + size
        if typ == 3:  # double
            return struct.unpack(">d", buf[off:off + 8])[0], off + 8
        if typ == 4:  # bytes
            return buf[off:off + size], off + size
        if typ in (5, 6, 9, 10):  # uint16/32/64/128
            return int.from_bytes(buf[off:off + size], "big"), off + size
        if typ == 8:  # int32
            return int.from_bytes(buf[off:off + size], "big",
                                  signed=True), off + size
        if typ == 7:  # map
            out = {}
            for _ in range(size):
                key, off = self._decode(off, pbase, depth + 1)
                val, off = self._decode(off, pbase, depth + 1)
                out[key] = val
            return out, off
        if typ == 11:  # array
            arr = []
            for _ in range(size):
                val, off = self._decode(off, pbase, depth + 1)
                arr.append(val)
            return arr, off
        if typ == 13:  # end marker
            return None, off
        if typ == 14:  # boolean
            return bool(size), off
        if typ == 15:  # float
            return struct.unpack(">f", buf[off:off + 4])[0], off + 4
        raise ValueError("MMDB type %s" % typ)

    def _node(self, number, index):
        rs = self.record_size
        if rs == 24:
            off = number * 6 + index * 3
            return int.from_bytes(self.buf[off:off + 3], "big")
        if rs == 28:
            base = number * 7
            if index:
                return int.from_bytes(
                    self.buf[base + 3:base + 7], "big") & 0x0FFFFFFF
            rec = int.from_bytes(self.buf[base:base + 4], "big")
            return (rec >> 8) | ((rec & 0xF0) << 20)
        if rs == 32:
            off = number * 8 + index * 4
            return int.from_bytes(self.buf[off:off + 4], "big")
        raise ValueError("MMDB record size %s" % rs)

    def country_code(self, ip):
        try:
            packed = ipaddress.ip_address(ip).packed
        except ValueError:
            return ""
        bits = len(packed) * 8
        node = (self.ipv4_start
                if len(packed) == 4 and self.ip_version == 6 else 0)
        for i in range(bits):
            bit = (packed[i >> 3] >> (7 - (i & 7))) & 1
            node = self._node(node, bit)
            if node >= self.node_count:
                break
        if node <= self.node_count:
            return ""
        data = self._decode(node + self.tree_base, self.data_start)[0]
        if not isinstance(data, dict):
            return ""
        country = data.get("country") or {}
        code = (country.get("iso_code") if isinstance(country, dict) else "")
        if not code:
            reg = data.get("registered_country") or {}
            code = (reg.get("iso_code") if isinstance(reg, dict) else "")
        return str(code or "").upper()


def _reader():
    global _READER, _READER_MTIME, _LOAD_FAILED
    with _LOCK:
        try:
            mtime = os.path.getmtime(DB_PATH)
        except OSError:
            return None
        if _READER is not None and mtime == _READER_MTIME:
            return _READER
        if mtime != _READER_MTIME:
            _CACHE.clear()  # база обновилась — старые страны больше не верны
        try:
            _READER = _Reader(DB_PATH)
            _READER_MTIME = mtime
            _LOAD_FAILED = False
        except Exception as e:  # noqa: BLE001 — база может обновиться/побиться
            _READER = None
            _READER_MTIME = 0.0
            if not _LOAD_FAILED:
                _LOAD_FAILED = True
                utils.log("geo: не удалось прочитать %s: %s" % (DB_PATH, e))
        return _READER


def available():
    return os.path.exists(DB_PATH)


def country_code(ip):
    """ISO-код страны ('' если неизвестно/локальный адрес)."""
    try:
        addr = ipaddress.ip_address(str(ip).strip())
    except ValueError:
        return ""
    if not addr.is_global:
        return ""
    key = str(addr)
    with _LOCK:
        if key in _CACHE:
            return _CACHE[key]
    reader = _reader()
    if reader is None:
        return ""  # базы нет — не кешируем пустоту, чтобы заработало после установки
    code = reader.country_code(key)
    with _LOCK:
        if len(_CACHE) >= _CACHE_MAX:
            _CACHE.clear()
        _CACHE[key] = code
    return code


def decorate(ip):
    """Данные для UI: страна и признак Cloudflare."""
    text = str(ip or "").strip()
    try:
        addr = ipaddress.ip_address(text)
    except ValueError:
        return {}
    if not addr.is_global:
        return {"country_code": "", "country_name": "",
                "cloudflare": False, "private": True}
    if cdn.is_cloudflare_ip(text):
        return {"country_code": "", "country_name": "Cloudflare",
                "cloudflare": True, "private": False}
    code = country_code(text)
    name = config.COUNTRIES.get(code, code) if code else ""
    return {"country_code": code, "country_name": name,
            "cloudflare": False, "private": False}
