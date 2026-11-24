"""Small QRunnable helper so scraping never blocks the Qt event loop."""

from __future__ import annotations

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal

# QThreadPool owns the C++ object, but the Python wrapper (and its signals)
# must stay alive until the queued signal has been delivered to the GUI thread.
_active_workers: set["Worker"] = set()


class WorkerSignals(QObject):
    result = Signal(object)
    error = Signal(str)
    finished = Signal()


class Worker(QRunnable):
    def __init__(self, function, *args, **kwargs):  # noqa: ANN001, ANN002, ANN003
        super().__init__()
        self.function = function
        self.args = args
        self.kwargs = kwargs
        self.signals = WorkerSignals()

    def run(self) -> None:
        try:
            try:
                value = self.function(*self.args, **self.kwargs)
            except Exception as error:  # noqa: BLE001
                self._emit(self.signals.error, str(error))
            else:
                self._emit(self.signals.result, value)
        finally:
            self._emit(self.signals.finished)

    @staticmethod
    def _emit(signal, *value) -> None:  # noqa: ANN001, ANN002
        # At application shutdown the pool can release a worker before its
        # queued signal is delivered; there is nobody left to receive it.
        try:
            signal.emit(*value)
        except RuntimeError:
            pass


def run_in_background(  # noqa: ANN001, ANN002, ANN003
    function, on_result=None, on_error=None, *args, pool=None, **kwargs
) -> Worker:
    worker = Worker(function, *args, **kwargs)
    if on_result is not None:
        worker.signals.result.connect(on_result)
    if on_error is not None:
        worker.signals.error.connect(on_error)

    def cleanup() -> None:
        _active_workers.discard(worker)

    worker.signals.finished.connect(cleanup)
    _active_workers.add(worker)
    (pool or QThreadPool.globalInstance()).start(worker)
    return worker
