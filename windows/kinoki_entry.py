"""PyInstaller entry point.

PyInstaller executes the script it is given as ``__main__``, so the relative
imports inside ``kinoki.main`` have no parent package. Import the package by
its full name first, then call its main function.
"""

from __future__ import annotations

from kinoki.main import main


if __name__ == "__main__":
    raise SystemExit(main())
