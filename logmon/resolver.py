"""Optional addr2line symbol resolution. Never guesses: failures say UNRESOLVED."""
from __future__ import annotations

import hashlib
import shutil
import subprocess
from pathlib import Path

from .parsing import is_int


class Resolver:
    def __init__(self, elf: str, tool: str = ""):
        self.elf = Path(elf) if elf else None
        self.tool = tool or shutil.which("arm-zephyr-eabi-addr2line") or ""
        self.sha = ""
        self._cache: dict[int, str] = {}
        if self.elf and self.elf.is_file():
            h = hashlib.sha256()
            with open(self.elf, "rb") as fh:
                for chunk in iter(lambda: fh.read(1 << 20), b""):
                    h.update(chunk)
            self.sha = h.hexdigest()

    def resolve(self, addr) -> str:
        if not is_int(addr):
            return "UNRESOLVED (no address)"
        if addr == 0:
            return "n/a (zero: no CPU exception frame)"
        if not (self.sha and self.tool):
            return "UNRESOLVED (no ELF or addr2line tool)"
        if addr in self._cache:
            return self._cache[addr]
        try:
            out = subprocess.run(
                [self.tool, "-e", str(self.elf), "-f", "-C", "-p", hex(addr & ~1)],
                capture_output=True, text=True, timeout=15).stdout.strip()
        except Exception as exc:
            return f"UNRESOLVED ({exc})"            # not cached: may be transient
        res = "UNRESOLVED (??)" if (not out or "??" in out) else out
        self._cache[addr] = res
        return res
