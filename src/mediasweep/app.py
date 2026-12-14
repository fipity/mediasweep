"""Entry point: `mediasweep` or `python -m mediasweep`."""

from __future__ import annotations

import sys


def main() -> int:
    from importlib.resources import files

    from PySide6.QtGui import QIcon
    from PySide6.QtWidgets import QApplication

    from .core.config import Config
    from .ui import theme
    from .ui.main_window import MainWindow

    app = QApplication(sys.argv)
    app.setApplicationName("mediasweep")
    app.setDesktopFileName("mediasweep")
    app.setWindowIcon(QIcon.fromTheme("mediasweep", QIcon(str(files("mediasweep") / "resources" / "mediasweep.svg"))))
    config = Config.load()
    theme.install(app, config.ui_theme)
    win = MainWindow(config)
    state = win.restore_state()
    win.show()
    if not state.get("welcome_seen"):
        win.show_welcome()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
