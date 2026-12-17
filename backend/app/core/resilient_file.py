"""Файловий handler логів, що переживає відмову файлу.

Логи пишуться в три місця: stdout (docker logs), кільцевий буфер у пам'яті
(UI «Логи») і файл. Файл — "компонент, який має записуватись": його можна
видалити, диск може переповнитись або стати read-only. Стандартний
RotatingFileHandler у такому разі або мовчки пише у видалений inode (логи
зникають), або на КОЖЕН запис друкує traceback у stderr.

ResilientFileHandler:
  * раз на CHECK_SEC перевіряє, що файл на місці (той самий inode), інакше
    перевідкриває його (як WatchedFileHandler) — видалений/ротований файл
    створюється знову;
  * помилка запису/відкриття → стан "degraded": записи у файл пропускаються
    (лічильник dropped), застосунок працює далі, stdout і буфер UI — повні;
    повторна спроба відкрити файл раз на RETRY_SEC; при відновленні — WARNING;
  * fault injection для демонстрації: set_fault(True) імітує відмову диска
    (POST /api/admin/fault/logfile), щоб показати, що система не падає.
"""

from __future__ import annotations

import logging
import logging.handlers
import os
import time
from typing import Any

CHECK_SEC = 1.0
RETRY_SEC = 5.0

_instances: list["ResilientFileHandler"] = []


class ResilientFileHandler(logging.handlers.RotatingFileHandler):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        kwargs.setdefault("delay", True)
        super().__init__(*args, **kwargs)
        self.degraded = False
        self.error: str | None = None
        self.dropped = 0
        self.fault = False
        self.reopened = 0
        self._next_check = 0.0
        self._next_retry = 0.0
        self._ino: tuple[int, int] | None = None
        _instances.append(self)

    # --- службове

    def _fail(self, e: BaseException) -> None:
        if not self.degraded:
            # без logging (рекурсія): одне повідомлення у stderr
            print(f"[logging] файл логів {self.baseFilename} недоступний ({e}) — "
                  f"продовжую без файлу (stdout + буфер UI), повтор кожні {RETRY_SEC:.0f} с", flush=True)
        self.degraded = True
        self.error = f"{e.__class__.__name__}: {e}"
        self._next_retry = time.monotonic() + RETRY_SEC
        if self.stream is not None:
            try:
                self.stream.close()
            except Exception:
                pass
            self.stream = None

    def _open_checked(self) -> None:
        if self.fault:
            raise OSError(5, "Input/output error (імітація відмови диска)")
        self.stream = self._open()
        st = os.fstat(self.stream.fileno())
        self._ino = (st.st_dev, st.st_ino)

    def _ensure_stream(self) -> bool:
        now = time.monotonic()
        if self.degraded:
            if now < self._next_retry:
                return False
            try:
                self._open_checked()
            except OSError as e:
                self._fail(e)
                return False
            was = self.dropped
            self.degraded, self.error = False, None
            print(f"[logging] файл логів знову доступний ({self.baseFilename}); пропущено записів: {was}", flush=True)
            return True
        if self.fault:
            self._fail(OSError(5, "Input/output error (імітація відмови диска)"))
            return False
        if self.stream is None:
            try:
                self._open_checked()
            except OSError as e:
                self._fail(e)
                return False
        elif now >= self._next_check:
            self._next_check = now + CHECK_SEC
            try:
                st = os.stat(self.baseFilename)
                same = self._ino == (st.st_dev, st.st_ino)
            except OSError:
                same = False
            if not same:  # файл видалили / перемістили — перевідкрити
                try:
                    self.stream.close()
                except Exception:
                    pass
                self.stream = None
                try:
                    self._open_checked()
                    self.reopened += 1
                except OSError as e:
                    self._fail(e)
                    return False
        return True

    # --- logging API

    def emit(self, record: logging.LogRecord) -> None:
        if not self._ensure_stream():
            self.dropped += 1
            return
        try:
            if self.shouldRollover(record):
                self.doRollover()
                st = os.fstat(self.stream.fileno())
                self._ino = (st.st_dev, st.st_ino)
            logging.FileHandler.emit(self, record)
            if self.stream is not None:
                self.stream.flush()
        except OSError as e:
            self.dropped += 1
            self._fail(e)
        except Exception:
            self.handleError(record)

    def set_fault(self, on: bool) -> None:
        self.fault = on
        if not on:
            self._next_retry = 0.0

    def status(self) -> dict[str, Any]:
        return {"path": self.baseFilename, "ok": not self.degraded, "error": self.error,
                "dropped": self.dropped, "reopened": self.reopened, "fault_injected": self.fault}


def file_handlers() -> list[ResilientFileHandler]:
    root = logging.getLogger()
    live = {id(h) for lg in [root] + [logging.getLogger(n) for n in logging.root.manager.loggerDict]
            if isinstance(lg, logging.Logger) for h in lg.handlers}
    return [h for h in _instances if id(h) in live]
