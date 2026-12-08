"""Compact encodings for telemetry_v3.payload_blob (schema "4-packed").

The first byte of a blob names its format:

  0x01  packed   fixed binary layout for the fast I2C row (about 33 bytes)
  0x02  dict     JSON deflated with the preset dictionary ZDICT
  other legacy   plain zlib stream of JSON (schema "3-compact"; starts 0x78...)

A column-wise block of many I2C rows (schema "5-blocks", table i2c_blocks) starts
with 0x10; see encode_block.

Only the standard library is used, so a parser can copy this file as is.
ZDICT and the packed layout are frozen: rows already written depend on them.
Every packed row is decoded again before it is kept; a row that does not come
back identical (odd value, new field, out of range) is stored as `dict`.
"""
from __future__ import annotations

import json
import struct
import zlib
from datetime import datetime, timedelta, timezone

PACKED, DICT = 0x01, 0x02

ZDICT = (
    b'{"v":1,"source":"max17332_i2c","event":"error","state":"retrying","failures":1,'
    b'"error":"read register 0x000 failed: [Errno 121] Remote I/O error",'
    b'"control":"charge","allowed":true,"override_enabled":true,"charge_allowed":true,'
    b'"charge_fet_on":true,"prot_status":0,"block_charge":false,"charge_watchdog":false,'
    b'"prot_alrt":0,"status":2208,"parallel_enabled":true,"write_verified":true,'
    b'"fault_flags":2176,"soc_pct":5.58,"voltage_v":3.4929,"temperature_c":32.55,'
    b'"current_a":0.3975,"quality":["valid"],"alerts":["PA","Smx","Tmx","Vmx","CA","Smn",'
    b'"Tmn","Vmn","Imx","Imn"],"rsense_mohm":10.0,"avg_voltage_v":3.4909,'
    b'"avg_current_a":0.3989,"avg_temperature_c":32.44,"voltage_rep_v":3.4918,'
    b'"current_rep_a":0.3992,"rep_cap_mah":199.5,"full_cap_mah":3577.5,"tte_s":null,'
    b'"ttf_s":3695.6,"cycles_raw":2,"age_pct":61.72,"chg_stat":6146,"prot_status":0,'
    b'"prot_alrt":0,"fprot_stat":9488,"hprot_cfg2":56515,"comm_stat":505,"nprot_cfg":14368,'
    b'"nbatt_status":0,"charge_control":{"override_enabled":true,"charge_allowed":false,'
    b'"charge_fet_on":true,"prot_status":0,"block_charge":false,"charge_watchdog":false,'
    b'"prot_alrt":0,"status":2176},"device":"bat1","bus":1,"address":"0x36","seq":1,'
    b'"ts":"2026-10-28T10:24:19.474+04:00","repeat":1}'
)

# bit order is part of the format
ALERTS = ("PA", "Smx", "Tmx", "Vmx", "CA", "Smn", "Tmn", "Vmn", "Imx", "Imn")
QUALITY = ("valid", "por", "unexpected_device", "rsense_from_config")
_FIELDS = frozenset(("v", "source", "fault_flags", "soc_pct", "voltage_v", "temperature_c",
                     "current_a", "quality", "alerts", "device", "bus", "address", "seq",
                     "ts", "repeat"))
_SOURCE = "max17332_i2c"
_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
_MS = timedelta(milliseconds=1)

# fmt, flags, ts ms (6), tz offset in 15 min, fault_flags, soc x100, volt x1e4,
# temp x100, current x1e4, bus, address, quality mask
_HEAD = struct.Struct("<BB6sbHHHhiBBB")
_HAS_ALERTS, _HAS_REPEAT = 1, 2
_NULL_U16, _NULL_I16, _NULL_I32 = 0xFFFF, -0x8000, -0x80000000


def _varint(n: int) -> bytes:
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def _read_varint(b: bytes, i: int) -> tuple[int, int]:
    n = shift = 0
    while True:
        c = b[i]
        i += 1
        n |= (c & 0x7F) << shift
        if not c & 0x80:
            return n, i
        shift += 7


def _scale(v, k: int, null: int) -> int:
    return null if v is None else round(v * k)


def _unscale(n: int, k: int, null: int):
    return None if n == null else n / k


def _mask(names, table) -> int:
    m = 0
    for n in names:
        m |= 1 << table.index(n)
    return m


def _names(mask: int, table) -> list:
    return [n for i, n in enumerate(table) if mask >> i & 1]


def _pack(row: dict) -> bytes:
    if not _FIELDS.issuperset(row) or row["v"] != 1 or row["source"] != _SOURCE:
        raise ValueError("not a fast i2c row")
    dt = datetime.fromisoformat(row["ts"])
    tz_min = dt.utcoffset() // timedelta(minutes=1)
    if tz_min % 15:
        raise ValueError("odd UTC offset")
    ms = (dt - _EPOCH) // _MS
    alerts, repeat = row.get("alerts"), row.get("repeat")
    flags = (_HAS_ALERTS if alerts else 0) | (_HAS_REPEAT if repeat else 0)
    device = row["device"].encode("utf-8")
    b = _HEAD.pack(PACKED, flags, ms.to_bytes(6, "little"), tz_min // 15, row["fault_flags"],
                   _scale(row["soc_pct"], 100, _NULL_U16), _scale(row["voltage_v"], 10000, _NULL_U16),
                   _scale(row["temperature_c"], 100, _NULL_I16),
                   _scale(row["current_a"], 10000, _NULL_I32), row["bus"],
                   int(row["address"], 16), _mask(row["quality"], QUALITY))
    b += _varint(row["seq"]) + bytes((len(device),)) + device
    if alerts:
        b += struct.pack("<H", _mask(alerts, ALERTS))
    if repeat:
        b += _varint(repeat)
    return b


def _unpack(b: bytes) -> dict:
    (_, flags, ms, tz, fault, soc, volt, temp, cur, bus, addr, qual) = _HEAD.unpack_from(b)
    i = _HEAD.size
    seq, i = _read_varint(b, i)
    n = b[i]
    device = b[i + 1:i + 1 + n].decode("utf-8")
    i += 1 + n
    tzinfo = timezone(timedelta(minutes=15 * tz))
    ts = (_EPOCH + int.from_bytes(ms, "little") * _MS).astimezone(tzinfo)
    row = {"v": 1, "source": _SOURCE, "fault_flags": fault,
           "soc_pct": _unscale(soc, 100, _NULL_U16), "voltage_v": _unscale(volt, 10000, _NULL_U16),
           "temperature_c": _unscale(temp, 100, _NULL_I16),
           "current_a": _unscale(cur, 10000, _NULL_I32), "quality": _names(qual, QUALITY)}
    if flags & _HAS_ALERTS:
        row["alerts"] = _names(struct.unpack_from("<H", b, i)[0], ALERTS)
        i += 2
    row.update(device=device, bus=bus, address=f"0x{addr:02X}", seq=seq,
               ts=ts.isoformat(timespec="milliseconds"))
    if flags & _HAS_REPEAT:
        row["repeat"] = _read_varint(b, i)[0]
    return row


def _deflate(row: dict) -> bytes:
    raw = json.dumps(row, ensure_ascii=False, separators=(",", ":"), default=str).encode("utf-8")
    z = zlib.compressobj(9, zlib.DEFLATED, 15, 9, zlib.Z_DEFAULT_STRATEGY, ZDICT)
    return bytes((DICT,)) + z.compress(raw) + z.flush()


def encode(kind: str, row: dict) -> bytes:
    """Smallest lossless blob for a record; fast I2C rows are packed."""
    if kind == "i2c":
        try:
            b = _pack(row)
            if _unpack(b) == row:
                return b
        except (KeyError, TypeError, ValueError, OverflowError, AttributeError, struct.error):
            pass
    return _deflate(row)


def decode(blob) -> dict:
    """The record dict of any blob format. Raises ValueError when corrupt."""
    b = bytes(blob)
    try:
        tag = b[0] if b else 0
        if tag == PACKED:
            return _unpack(b)
        if tag == DICT:
            z = zlib.decompressobj(zdict=ZDICT)
            raw = z.decompress(b[1:]) + z.flush()
        else:
            raw = zlib.decompress(b)
        data = json.loads(raw.decode("utf-8"))
    except (struct.error, IndexError, OverflowError, zlib.error, UnicodeDecodeError) as exc:
        raise ValueError(f"corrupt payload: {exc}") from exc
    return data if isinstance(data, dict) else {}


# ---- column-wise blocks of I2C rows -------------------------------------------------
BLOCK = 0x10
_CH = frozenset(("v", "source", "fault_flags", "soc_pct", "voltage_v", "temperature_c",
                 "current_a", "quality", "alerts", "device", "bus", "address", "seq", "ts", "repeat"))
_VALUE_COLS = (("soc_pct", 100), ("voltage_v", 10000), ("temperature_c", 100), ("current_a", 10000))


def _zz(n: int) -> int:
    return n << 1 if n >= 0 else ((-n) << 1) - 1


def _unzz(n: int) -> int:
    return n >> 1 if not n & 1 else -((n + 1) >> 1)


def _scaled(v, k: int):
    if v is None:
        return None
    if type(v) is not float:
        raise ValueError("not a float")
    n = round(v * k)
    if n / k != v:
        raise ValueError("not exact")
    return n


def _strs(v) -> tuple:
    if type(v) is not list or not v or any(type(x) is not str for x in v):
        raise ValueError("bad list")
    return tuple(v)


def block_fields(row: dict):
    """The column values of a fast I2C row, or None when the row has to be kept
    whole. Unpacking the result gives back exactly `row` (the keys below plus
    the extras returned in the last item)."""
    try:
        if row["v"] != 1 or row["source"] != _SOURCE:
            return None
        ints = []
        for k in ("fault_flags", "bus", "seq"):
            if type(row[k]) is not int or row[k] < 0:
                return None
            ints.append(row[k])
        if type(row["device"]) is not str or type(row["address"]) is not str:
            return None
        dt = datetime.fromisoformat(row["ts"])
        tz = dt.utcoffset() // timedelta(minutes=1)
        ms = (dt - _EPOCH) // _MS
        stamp = (_EPOCH + ms * _MS).astimezone(timezone(timedelta(minutes=tz))).isoformat(timespec="milliseconds")
        if tz % 15 or stamp != row["ts"] or ms < 0:
            return None
        vals = tuple(_scaled(row[k], m) for k, m in _VALUE_COLS)
        quality = _strs(row["quality"])
        alerts = _strs(row["alerts"]) if "alerts" in row else None
        repeat = 0
        if "repeat" in row:
            repeat = row["repeat"]
            if type(repeat) is not int or repeat <= 0:
                return None
        extras = {k: v for k, v in row.items() if k not in _CH} or None
    except (KeyError, TypeError, ValueError, AttributeError, OverflowError):
        return None
    return ((row["device"], ints[1], row["address"]), ms, tz // 15, ints[2], ints[0], vals,
            quality, alerts, repeat, extras)


def _varints(out: bytearray, n: int) -> None:
    out += _varint(n)


def encode_block(entries) -> bytes:
    """Blob for a list of (row, block_fields(row)) in stored order. The columns
    are deltas against the previous row of the same device (time and seq: the
    previous row), so a steady gauge costs a few bytes a row."""
    devs, qv, av, extras = {}, {}, {}, []
    kinds = bytearray()
    cols = {k: bytearray() for k in ("dev", "ts", "tz", "seq", "fault", "soc", "volt", "temp", "cur",
                                     "q", "a", "rep")}
    nulls = [[], [], [], []]
    last = {}
    ts = tz = seq = 0
    for row, f in entries:
        if f is None:
            kinds.append(1)
            extras.append(row)
            continue
        key, ms, tz15, sq, fault, vals, quality, alerts, repeat, extra = f
        kinds.append(2 if extra else 0)
        if extra:
            extras.append(extra)
        d = devs.setdefault(key, len(devs))
        prev = last.setdefault(d, [0, 0, 0, 0, 0])
        cols["dev"].append(d)
        _varints(cols["ts"], _zz(ms - ts)); ts = ms
        _varints(cols["tz"], _zz(tz15 - tz)); tz = tz15
        _varints(cols["seq"], _zz(sq - seq)); seq = sq
        _varints(cols["fault"], _zz(fault - prev[0])); prev[0] = fault
        for i, (name, v) in enumerate(zip(("soc", "volt", "temp", "cur"), vals)):
            nulls[i].append(v is None)
            if v is not None:
                _varints(cols[name], _zz(v - prev[i + 1])); prev[i + 1] = v
        _varints(cols["q"], qv.setdefault(quality, len(qv)))
        _varints(cols["a"], 0 if alerts is None else av.setdefault(alerts, len(av)) + 1)
        _varints(cols["rep"], repeat)
    body = bytearray()
    _varints(body, len(kinds))
    body += kinds
    _varints(body, len(devs))
    head = json.dumps([[k[0], k[1], k[2]] for k in devs] + [[list(q) for q in qv], [list(a) for a in av]],
                      ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    extra_json = json.dumps(extras, ensure_ascii=False, separators=(",", ":"), default=str).encode("utf-8")
    _varints(body, len(head)); body += head
    _varints(body, len(extra_json)); body += extra_json
    flags = 0
    for i, col in enumerate(nulls):
        if any(col):
            flags |= 1 << i
    body.append(flags)
    for i, col in enumerate(nulls):
        if flags >> i & 1:
            bits = bytearray((len(col) + 7) // 8)
            for j, isnull in enumerate(col):
                if isnull:
                    bits[j >> 3] |= 1 << (j & 7)
            body += bits
    for name in ("dev", "ts", "tz", "seq", "fault", "soc", "volt", "temp", "cur", "q", "a", "rep"):
        body += cols[name]
    z = zlib.compressobj(9, zlib.DEFLATED, 15, 9, zlib.Z_DEFAULT_STRATEGY, ZDICT)
    return bytes((BLOCK,)) + z.compress(bytes(body)) + z.flush()


def decode_block(blob) -> list:
    """The rows of a block blob, in stored order. Raises ValueError when corrupt."""
    b = bytes(blob)
    try:
        if not b or b[0] != BLOCK:
            raise ValueError("not a block")
        z = zlib.decompressobj(zdict=ZDICT)
        body = z.decompress(b[1:]) + z.flush()
        i = 0
        n, i = _read_varint(body, i)
        kinds = body[i:i + n]; i += n
        ndev, i = _read_varint(body, i)
        hl, i = _read_varint(body, i)
        head = json.loads(body[i:i + hl].decode("utf-8")); i += hl
        devs, qv, av = head[:ndev], [tuple(q) for q in head[ndev]], [tuple(a) for a in head[ndev + 1]]
        el, i = _read_varint(body, i)
        extras = json.loads(body[i:i + el].decode("utf-8")); i += el
        flags = body[i]; i += 1
        nfast = sum(1 for k in kinds if k != 1)
        nullbits = []
        for c in range(4):
            if flags >> c & 1:
                nb = (nfast + 7) // 8
                nullbits.append(body[i:i + nb]); i += nb
            else:
                nullbits.append(None)
        dev = body[i:i + nfast]; i += nfast

        def column():
            nonlocal i
            out = []
            for _ in range(nfast):
                v, i = _read_varint(body, i)
                out.append(v)
            return out
        c_ts, c_tz, c_seq, c_fault = column(), column(), column(), column()
        counts = [nfast - sum(1 for j in range(nfast) if nb is not None and nb[j >> 3] >> (j & 7) & 1)
                  for nb in nullbits]
        vcols = []
        for c in range(4):
            out = []
            for _ in range(counts[c]):
                v, i = _read_varint(body, i)
                out.append(v)
            vcols.append(out)
        c_q, c_a, c_rep = column(), column(), column()
        rows, last = [], {}
        ts = tz = seq = 0
        vpos = [0, 0, 0, 0]
        xi = j = 0
        for kind in kinds:
            if kind == 1:
                rows.append(extras[xi]); xi += 1
                continue
            d = dev[j]
            prev = last.setdefault(d, [0, 0, 0, 0, 0])
            ts += _unzz(c_ts[j]); tz += _unzz(c_tz[j]); seq += _unzz(c_seq[j])
            prev[0] += _unzz(c_fault[j])
            row = {"v": 1, "source": _SOURCE, "fault_flags": prev[0]}
            for c, (name, mult) in enumerate(_VALUE_COLS):
                nb = nullbits[c]
                if nb is not None and nb[j >> 3] >> (j & 7) & 1:
                    row[name] = None
                else:
                    prev[c + 1] += _unzz(vcols[c][vpos[c]]); vpos[c] += 1
                    row[name] = prev[c + 1] / mult
            row["quality"] = list(qv[c_q[j]])
            if c_a[j]:
                row["alerts"] = list(av[c_a[j] - 1])
            name, bus, addr = devs[d]
            stamp = (_EPOCH + ts * _MS).astimezone(timezone(timedelta(minutes=15 * tz)))
            row.update(device=name, bus=bus, address=addr, seq=seq, ts=stamp.isoformat(timespec="milliseconds"))
            if c_rep[j]:
                row["repeat"] = c_rep[j]
            if kind == 2:
                row.update(extras[xi]); xi += 1
            rows.append(row)
            j += 1
    except (struct.error, IndexError, OverflowError, zlib.error, UnicodeDecodeError, KeyError,
            TypeError, ValueError) as exc:     # incl. a corrupt row rebuild below
        raise ValueError(f"corrupt block: {exc}") from exc
    return rows
