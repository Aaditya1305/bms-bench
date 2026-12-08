"""Replay a saved log (raw.log or plain Zephyr text) into an Engine."""
from __future__ import annotations

import threading
from pathlib import Path

from .config import Config
from .engine import Engine
from .parsing import replay_input
from .sink import Sink


class BackgroundJob:
    """A cancellable worker with progress in [0, 1]. Subclasses implement work()."""

    def __init__(self):
        self.cancel_evt = threading.Event()
        self.done_evt = threading.Event()
        self.progress = 0.0
        self.error: str | None = None
        self.thread = threading.Thread(target=self.run, name=type(self).__name__, daemon=True)

    def start(self):
        self.thread.start()
        return self

    def run(self):
        try:
            self.work()
        except Exception as exc:
            self.error = f"{type(exc).__name__}: {exc}"
        finally:
            self.done_evt.set()

    def work(self):  # pragma: no cover - abstract
        raise NotImplementedError

    @property
    def cancelled(self) -> bool:
        return self.cancel_evt.is_set()

    @property
    def done(self) -> bool:
        return self.done_evt.is_set()

    def stop(self, timeout: float = 30.0):
        """Cancel and wait for the worker to finish its cleanup."""
        self.cancel_evt.set()
        if self.thread.is_alive():
            self.thread.join(timeout)


class ReplayJob(BackgroundJob):
    """Feeds every line of `path` to `engine`, then finishes it and closes its
    sink exactly once (also when cancelled or failing)."""

    def __init__(self, cfg: Config, engine: Engine, path):
        super().__init__()
        self.cfg, self.engine, self.path = cfg, engine, Path(path)
        self.lines = 0

    def work(self):
        eng = self.engine
        eng.mark_stopped("REPLAYING")
        size = max(self.path.stat().st_size, 1)
        now, pos = 0.0, 0
        try:
            with open(self.path, "rb") as fh:
                for raw in fh:
                    if self.cancel_evt.is_set():
                        break
                    pos += len(raw)
                    line = raw.decode("utf-8", "replace").rstrip("\r\n")
                    line, now, wall = replay_input(line, eng.tz, now)
                    eng.feed_line(line, now, wall)
                    self.lines += 1
                    if not self.lines & 0x3FF:
                        self.progress = pos / size
            eng.finish(now)
            self.progress = 1.0
            eng.mark_stopped("REPLAY CANCELLED" if self.cancelled else "REPLAY DONE")
        except Exception as exc:
            eng.mark_stopped(f"REPLAY FAILED {type(exc).__name__}: {exc}")
            raise
        finally:
            if eng.sink:
                eng.sink.close()


def replay_file(cfg: Config, path, quiet: bool = False) -> Engine:
    """Synchronous replay used by the CLI."""
    eng = Engine(cfg, Sink(cfg, f"replay of {Path(path).name}") if cfg.write_files else None)
    job = ReplayJob(cfg, eng, path)
    job.run()
    if job.error:
        raise RuntimeError(job.error)
    if not quiet:
        print(eng.report())
    return eng
