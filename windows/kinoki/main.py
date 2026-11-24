"""Entry point: python -m kinoki.main"""

from __future__ import annotations

import sys

from PySide6.QtWidgets import QApplication

from .cast import CastHost
from .storage import State
from .ui import MainWindow


def main() -> int:
    app = QApplication(sys.argv)
    app.setStyle("Fusion")

    # The Windows machine is discoverable as a KinoKi TV from the phone as well.
    host = CastHost()
    host.start()

    window = MainWindow(State(), host)
    window.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
