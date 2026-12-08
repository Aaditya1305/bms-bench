"""UART record parsing (v1 grammar) plus input validation.

Every record is `TOKEN,key=value,...` somewhere in a Zephyr log line, or a
free-text record (`MODULE_HEALTH ...`). Values become int (decimal or 0x hex),
float, or text. Malformed numerics become None plus an error message.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timezone

TOKENS = ("UART_PROTOCOL_V1", "UART_META_V1", "UART_BAT_V1", "UART_REG_V1",
          "MCU_HEALTH_V1", "MCU_FLOW_V1", "MCU_PREVIOUS_SNAPSHOT_V1",
          "MCU_CRASH_V1", "MCU_FLOW_PREV_V1", "MCU_SCHED_PREV_V1",
          "THREAD_HEALTH_V1", "MODULE_HEALTH", "RAM_HEALTH",
          "MODEM_LOCAL_STATUS")
TOKEN_RE = re.compile(r"\b(" + "|".join(TOKENS) + r")\b")
PREFIX_RE = re.compile(r"^\s*\[(\d+):(\d+):(\d+)\.(\d+),(\d+)\]")
HOST_PREFIX_RE = re.compile(r"^\s*\d{2}:\d{2}:\d{2}\.\d+\s*->\s*")
ANSI_RE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
INT_RE = re.compile(r"^[+-]?\d+$")
HEX_RE = re.compile(r"^[+-]?0[xX][0-9a-fA-F]+$")
FLOAT_RE = re.compile(r"^[+-]?\d+\.\d+$")
BOOT_ID_RE = re.compile(r"^[0-9A-Za-z_-]{1,32}$")
STRING_KEYS = {"boot_id"}

REQUIRED = {
    "UART_META_V1": ("boot_id", "seq", "utc_valid", "charger_present"),
    "UART_BAT_V1": ("seq", "id", "available", "valid"),
    "UART_REG_V1": ("seq", "id", "valid"),
    "MCU_HEALTH_V1": ("boot_id", "health_seq", "uptime_ms",
                      "main_progress_count", "main_age_ms", "sample_age_ms"),
    "MCU_FLOW_V1": ("boot_id", "seq", "event"),
}
# Required keys whose value is text, keys that may be text or int ("BAT1" or
# 1); every other required key must be an int.
REQUIRED_TEXT = {"boot_id", "event"}
REQUIRED_ANY = {"id"}

SLOTS = ("META", "BAT1", "REG1", "BAT2", "REG2")
REG_WORDS = ("status", "chgstat", "protstatus", "batt", "vcell", "pckp",
             "current", "avgcurrent", "temp", "repsoc", "cycles", "commstat",
             "packcfg")
BAT_NUM = ("sampled_at_ms", "vcell_mv", "current_ma", "avg_current_ma",
           "soc_x100", "temp_c_x100", "cycles_x100", "cycles", "pckp_mv")
BAT_STATE = ("charging", "error", "polls_ok", "polls_fail", "parallel",
             "heartbeat", "allow_charge", "block_charge",
             "cross_charge_fault", "charge_fet_forced_off")

FATAL_REASONS = {0: "CPU exception", 1: "spurious IRQ", 2: "stack check failure",
                 3: "kernel oops", 4: "kernel panic",
                 0x80000001: "application progress timeout",
                 0x80000002: "watchdog feed failure"}


@dataclass
class Rec:
    kind: str
    f: dict
    raw: str
    errors: list = field(default_factory=list)
    text: str = ""
    now: float = 0.0
    # Target Zephyr [HH:MM:SS.mmm,uuu] clock.  It is intentionally separate
    # from `now`, which is the PC's monotonic receive clock.
    mcu_log_time_s: float | None = None


def is_int(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def conv(v: str):
    """Return (value, error). Bad numerics become None plus an error."""
    if INT_RE.match(v):
        return int(v), None
    if HEX_RE.match(v):
        return int(v, 16), None
    if FLOAT_RE.match(v):
        return float(v), None
    if re.match(r"^[+-]?(0[xX]|\d)", v):
        return None, f"malformed numeric {v!r}"
    return v, None


def parse_line(line: str):
    """Find a record token anywhere in the line; ignore the Zephyr prefix."""
    # Zephyr colour escapes belong to presentation, not to field values. Keep
    # the original line in raw.log/by_type, but parse a clean copy.
    line = HOST_PREFIX_RE.sub("", ANSI_RE.sub("", line))
    pm = PREFIX_RE.match(line)
    mcu_log_time_s = None
    if pm:
        h, mi, s, ms, us = map(int, pm.groups())
        mcu_log_time_s = h * 3600 + mi * 60 + s + ms / 1e3 + us / 1e6
    m = TOKEN_RE.search(line)
    if not m:
        return None
    kind, rest = m.group(1), line[m.end():]
    f: dict = {}
    errors: list = []
    text = ""
    if rest.lstrip().startswith(","):
        for part in rest.lstrip()[1:].split(","):
            part = part.strip()
            if not part:
                continue
            if "=" not in part:
                errors.append(f"field without '=': {part!r}")
                continue
            k, v = (s.strip() for s in part.split("=", 1))
            if not k:
                errors.append(f"empty key: {part!r}")
            elif v == "":
                errors.append(f"empty value: {k}")
                f[k] = None
            elif k in STRING_KEYS:
                if BOOT_ID_RE.match(v):
                    f[k] = v
                else:
                    errors.append(f"{k}: invalid identifier {v[:40]!r}")
                    f[k] = None
            else:
                val, err = conv(v)
                if err:
                    errors.append(f"{k}: {err}")
                f[k] = val
    else:
        text = rest.strip()
        f = {k: v.rstrip(";") for k, v in re.findall(r"(\w+)=(\S+)", text)}
        sm = re.match(r"^([A-Za-z_]+):", text)
        if sm:
            f["_section"] = sm.group(1)
    return Rec(kind, f, line, errors, text, mcu_log_time_s=mcu_log_time_s)


def invalid_required(rec: Rec) -> list[str]:
    """Required keys that are missing or of the wrong type."""
    bad = []
    for k in REQUIRED.get(rec.kind, ()):
        v = rec.f.get(k)
        if v is None:
            bad.append(k)
        elif k in REQUIRED_ANY:
            if not (isinstance(v, str) or is_int(v)):
                bad.append(k)
        elif k in REQUIRED_TEXT:
            if not isinstance(v, str):
                bad.append(k)
        elif not is_int(v):
            bad.append(k)
    return bad


def replay_input(line: str, tz, previous_now: float):
    """Return (payload, clock_s, wall) from a raw.log line or plain Zephyr text.

    raw.log lines are `ISO-time<TAB>payload`: the clock is the wall time.
    Plain Zephyr text has no wall time (wall is None); the clock comes from the
    `[hh:mm:ss.mmm,uuu]` prefix, or stays at previous_now when absent.
    """
    line = HOST_PREFIX_RE.sub("", line)
    stamp, sep, payload = line.partition("\t")
    if sep:
        try:
            wall = datetime.fromisoformat(stamp)
            if wall.tzinfo is None:
                wall = wall.replace(tzinfo=tz)
            return payload, wall.timestamp(), wall.astimezone(tz)
        except ValueError:
            pass
    m = PREFIX_RE.match(line)
    if m:
        h, mi, s, ms, us = map(int, m.groups())
        previous_now = h * 3600 + mi * 60 + s + ms / 1e3 + us / 1e6
    return line, previous_now, None


def hexw(v):
    return f"0x{v:04x}" if is_int(v) else None


def iso_utc(ms):
    return datetime.fromtimestamp(ms / 1000.0, timezone.utc).isoformat(
        timespec="milliseconds")


def safe_name(text) -> str:
    """A file-name-safe rendering of an identifier (defence in depth)."""
    s = re.sub(r"[^0-9A-Za-z_-]", "_", str(text))[:32]
    return s or "unknown"


class LineSplitter:
    """Reassemble fragmented serial bytes into complete lines."""

    def __init__(self):
        self.buf = b""

    def feed(self, data: bytes):
        self.buf += data
        out = []
        while b"\n" in self.buf:
            line, self.buf = self.buf.split(b"\n", 1)
            out.append(line.rstrip(b"\r").decode("utf-8", "replace"))
        if len(self.buf) > 8192:      # runaway line without newline
            out.append(self.buf.decode("utf-8", "replace"))
            self.buf = b""
        return out
