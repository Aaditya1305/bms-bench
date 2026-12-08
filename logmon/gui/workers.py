"""Background analysis: run pure functions on QThreadPool, deliver results on
the GUI thread, drop results that a newer request has superseded."""
from __future__ import annotations

import traceback

from PySide6 import QtCore


class _Signals(QtCore.QObject):
    done = QtCore.Signal(str, int, object, object)     # key, generation, result, error


class _Job(QtCore.QRunnable):
    def __init__(self, key, gen, fn, signals):
        super().__init__()
        self.key, self.gen, self.fn, self.signals = key, gen, fn, signals
        self.setAutoDelete(True)

    def run(self):
        try:
            res, err = self.fn(), None
        except Exception as exc:                     # reported, never fatal
            res, err = None, f"{type(exc).__name__}: {exc}\n{traceback.format_exc(limit=3)}"
        try:
            self.signals.done.emit(self.key, self.gen, res, err)
        except RuntimeError:                         # receiver already destroyed
            pass


class TaskRunner(QtCore.QObject):
    """submit(key, fn, on_done): latest request per key wins."""

    def __init__(self, parent=None, max_threads: int = 2):
        super().__init__(parent)
        self.pool = QtCore.QThreadPool(self)
        self.pool.setMaxThreadCount(max_threads)
        self.signals = _Signals()
        self.signals.done.connect(self._done)
        self.gen: dict[str, int] = {}
        self.callbacks: dict[str, object] = {}
        self.running: set[str] = set()

    def submit(self, key: str, fn, on_done) -> None:
        g = self.gen.get(key, 0) + 1
        self.gen[key] = g
        self.callbacks[key] = on_done
        self.running.add(key)
        self.pool.start(_Job(key, g, fn, self.signals))

    def busy(self, key: str) -> bool:
        return key in self.running

    def _done(self, key, gen, result, error):
        if gen != self.gen.get(key):
            return                                   # superseded
        self.running.discard(key)
        cb = self.callbacks.get(key)
        if cb is not None:
            cb(result, error)

    def wait(self, ms: int = 10_000) -> bool:
        return self.pool.waitForDone(ms)
