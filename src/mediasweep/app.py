"""Entry point: `mediasweep` or `python -m mediasweep`."""

from __future__ import annotations

import sys


def main() -> int:
    from importlib.resources import files

    from PySide6.QtCore import qVersion
    from PySide6.QtGui import QIcon
    from PySide6.QtWidgets import QApplication

    from . import __version__
    from .core import applog
    from .core.config import Config
    from .ui import errors, theme

    applog.setup(__version__, f"Qt {qVersion()}")
    crashed = applog.take_previous_crash()   # before the crash file is armed again
    applog.enable_crash_file()
    app = QApplication(sys.argv)
    app.setApplicationName("mediasweep")
    app.setDesktopFileName("mediasweep")
    app.setWindowIcon(QIcon.fromTheme("mediasweep", QIcon(str(files("mediasweep") / "resources" / "mediasweep.svg"))))
    reporter = errors.install()
    try:
        from .ui.main_window import MainWindow

        config = Config.load()
        theme.install(app, config.ui_theme)
        win = MainWindow(config)
        state = win.restore_state()
    except Exception:   # the window couldn't even open: say so instead of vanishing
        dlg = errors.ErrorDialog(applog.report_exception(*sys.exc_info(), where="starting", version=__version__))
        dlg.exec()
        return 1
    reporter.window = win
    win.show()
    if crashed:
        win.toast("mediasweep closed unexpectedly last time. The details are in the error log.", "warn",
                  ("Open log folder", errors.open_log_folder))
    elif not state.get("welcome_seen"):
        win.show_welcome()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
