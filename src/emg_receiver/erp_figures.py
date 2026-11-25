"""Keep each session's RMS ERP figures in step with its labels.

The receiver redraws them after a recording stops and after an epoch is
deleted on the preprocessing page. Drawing runs on one background thread, one
session at a time (pyplot is not thread-safe), so requests never block the
API. A session asked for again while it is being drawn is drawn once more
afterwards, so the figures always end on the latest labels.
"""

from __future__ import annotations

import logging
from pathlib import Path
import threading
from typing import Callable

from emg_receiver.tools import plot_erp


LOGGER = logging.getLogger(__name__)


def write_rms_figures(sessions_root: Path, session_key: str) -> dict[str, int]:
    """``analysis/erp_rms_*`` for one session; skipped without rise labels or EXG samples."""
    directory = sessions_root / session_key
    if not (directory / "sit_to_stand.csv").is_file() or not (directory / "exg" / "samples.csv").is_file():
        LOGGER.info("RMS ERP figures skipped for %s: no labels or EXG samples", session_key)
        return {}
    counts = plot_erp.run(
        sessions_root, [session_key], directory / "analysis", signal="rms",
        log=lambda message: LOGGER.info("RMS ERP %s: %s", session_key, message),
    )
    LOGGER.info("RMS ERP figures updated for %s: %s", session_key, counts)
    return counts


class ErpFigureWorker:
    def __init__(
        self, sessions_root: Path,
        generate: Callable[[Path, str], object] = write_rms_figures,
    ) -> None:
        self._sessions_root = Path(sessions_root)
        self._generate = generate
        self._pending: dict[str, None] = {}  # insertion-ordered set of session keys
        self._thread: threading.Thread | None = None
        self._condition = threading.Condition()

    def schedule(self, session_key: str) -> None:
        with self._condition:
            self._pending[session_key] = None
            if self._thread is None:
                self._thread = threading.Thread(target=self._drain, name="erp-figures", daemon=True)
                self._thread.start()

    def wait(self, timeout: float | None = None) -> bool:
        """Block until every scheduled session is drawn; False if ``timeout`` ran out first."""
        with self._condition:
            return self._condition.wait_for(lambda: self._thread is None, timeout)

    def _drain(self) -> None:
        while True:
            with self._condition:
                if not self._pending:
                    self._thread = None
                    self._condition.notify_all()
                    return
                session_key = next(iter(self._pending))
                del self._pending[session_key]
            try:
                self._generate(self._sessions_root, session_key)
            except Exception:
                LOGGER.exception("RMS ERP figures failed for %s", session_key)
