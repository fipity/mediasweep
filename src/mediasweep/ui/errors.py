"""Unexpected errors, said plainly: every one is written to the error log (core/applog), and shown once in an
ErrorDialog with Copy details / Open log folder. Errors from any thread arrive through one Reporter, which keeps a
single dialog open (later errors add a line to it) and doesn't show the same problem twice in a session."""

from __future__ import annotations

from PySide6.QtCore import QObject, Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QFont, QGuiApplication
from PySide6.QtWidgets import QDialog, QHBoxLayout, QPlainTextEdit, QVBoxLayout, QWidget

from .. import __version__
from ..core import applog, paths
from . import theme, widgets


def open_log_folder() -> None:
    QDesktopServices.openUrl(QUrl.fromLocalFile(str(paths.ensure(applog.log_dir()))))


class ErrorDialog(QDialog):
    def __init__(self, rep: applog.ErrorReport, parent: QWidget | None = None):
        super().__init__(parent)
        self.reports = [rep]
        self.setWindowTitle("Something went wrong")
        self.setMinimumWidth(560)

        head = QHBoxLayout()
        head.setSpacing(theme.SPACE["m"])
        head.addWidget(widgets.IconLabel("triangle-alert", "review", 28), 0, Qt.AlignTop)
        col = QVBoxLayout()
        col.setSpacing(theme.SPACE["xs"])
        col.addWidget(widgets.label("Something went wrong", "title"))
        what = f" while {rep.where}" if rep.where else ""
        self.message = widgets.label(
            f"mediasweep ran into a problem it didn't expect{what}. Anything it had already changed is in "
            "History and can be undone. The details are saved in the error log.", wrap=True)
        col.addWidget(self.message)
        self.summary = widgets.label(rep.summary, "muted", wrap=True)
        self.summary.setTextInteractionFlags(Qt.TextSelectableByMouse)
        col.addWidget(self.summary)
        self.more = widgets.label("", "muted", wrap=True)
        self.more.setVisible(False)
        col.addWidget(self.more)
        head.addLayout(col, 1)

        self.details = QPlainTextEdit(rep.details)
        self.details.setReadOnly(True)
        self.details.setAccessibleName("Error details")
        self.details.setLineWrapMode(QPlainTextEdit.NoWrap)
        self.details.setFont(QFont(theme.mono_family()))
        self.details.setMinimumHeight(220)
        self.details.setVisible(False)

        self.toggle = widgets.button("Show details", "flat")
        self.toggle.clicked.connect(self._toggle)
        self.copy = widgets.button("Copy details", "", "copy")
        self.copy.setToolTip("Copies the error with your home folder, user name and any keys hidden, "
                             "ready to paste into a bug report.")
        self.copy.clicked.connect(self._copy)
        self.open_log = widgets.button("Open log folder", "", "folder-open")
        self.open_log.clicked.connect(open_log_folder)
        self.close_btn = widgets.button("Close", "primary")
        self.close_btn.setDefault(True)
        self.close_btn.clicked.connect(self.accept)
        buttons = QHBoxLayout()
        buttons.addWidget(self.toggle)
        buttons.addStretch(1)
        for b in (self.copy, self.open_log, self.close_btn):
            buttons.addWidget(b)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(theme.SPACE["xl"], theme.SPACE["xl"], theme.SPACE["xl"], theme.SPACE["l"])
        lay.setSpacing(theme.SPACE["l"])
        lay.addLayout(head)
        lay.addWidget(self.details, 1)
        lay.addLayout(buttons)

    def showEvent(self, ev) -> None:
        super().showEvent(ev)
        self.close_btn.setFocus(Qt.OtherFocusReason)   # Enter or Esc just closes it

    def add(self, rep: applog.ErrorReport) -> None:
        """Another problem while this dialog is open: one more line, not another window."""
        self.reports.append(rep)
        n = len(self.reports) - 1
        self.more.setText(f"…and {n} more problem{'s' if n != 1 else ''} since. All are in the error log.")
        self.more.setVisible(True)
        self.details.setPlainText(self.text())

    def text(self) -> str:
        return ("\n\n" + "-" * 40 + "\n\n").join(r.details for r in self.reports)

    def _toggle(self) -> None:
        show = not self.details.isVisible()
        self.details.setVisible(show)
        self.toggle.setText("Hide details" if show else "Show details")
        self.toggle.setAccessibleName(self.toggle.text())
        self.adjustSize()

    def _copy(self) -> None:
        QGuiApplication.clipboard().setText(self.text())
        self.copy.setText(" Copied")


class Reporter(QObject):
    """The one place errors are shown. report() may be called from any thread."""
    _incoming = Signal(object)

    def __init__(self, parent: QObject | None = None):
        super().__init__(parent)
        self.window: QWidget | None = None
        self.dialog: ErrorDialog | None = None
        self.shown: set[str] = set()
        self._incoming.connect(self._show)   # queued when emitted from a worker thread

    def report(self, rep: applog.ErrorReport) -> None:
        self._incoming.emit(rep)

    def failed(self, tb: str, where: str = "", parent: QWidget | None = None) -> applog.ErrorReport:
        """A background job's traceback: log it and show it (UI thread)."""
        rep = applog.report(tb, where, __version__)
        self._show(rep, parent)
        return rep

    def _show(self, rep: applog.ErrorReport, parent: QWidget | None = None) -> None:
        if rep.key in self.shown:     # the same problem again (a paint error repeats every frame): log only
            return
        self.shown.add(rep.key)
        if self.dialog is not None and self.dialog.isVisible():
            self.dialog.add(rep)
            return
        self.dialog = ErrorDialog(rep, parent or self.window)
        self.dialog.setAttribute(Qt.WA_DeleteOnClose)
        self.dialog.destroyed.connect(self._gone)
        self.dialog.open()

    def _gone(self, *_a) -> None:
        self.dialog = None


_reporter: Reporter | None = None


def reporter() -> Reporter:
    global _reporter
    if _reporter is None:
        from PySide6.QtWidgets import QApplication

        _reporter = Reporter(QApplication.instance())
    return _reporter


def install(window: QWidget | None = None) -> Reporter:
    """Uncaught errors from now on are logged and shown (app.py, once the QApplication exists)."""
    r = reporter()
    r.window = window
    applog.install_hooks(r.report, __version__)
    return r


def show_failure(tb: str, where: str = "", parent: QWidget | None = None) -> applog.ErrorReport:
    """For a background job's `failed` signal: log the traceback and show it."""
    return reporter().failed(tb, where, parent)
