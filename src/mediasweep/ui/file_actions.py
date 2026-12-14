"""Small things to do with one file, shared by every list: open it, show it in the file manager, copy its path, and
the right-click menu that offers them. None of them change the file."""

from __future__ import annotations

import os

from PySide6.QtCore import QUrl
from PySide6.QtGui import QDesktopServices, QGuiApplication
from PySide6.QtWidgets import QMenu, QWidget

from .icons import icon


def open_file(path: str) -> None:
    QDesktopServices.openUrl(QUrl.fromLocalFile(path))


def show_in_folder(path: str) -> None:
    """Open the folder with the file selected (Files/Nautilus over the local session bus), else just the folder."""
    try:
        from PySide6.QtDBus import QDBusConnection, QDBusInterface

        bus = QDBusConnection.sessionBus()
        if bus.isConnected():
            fm = QDBusInterface("org.freedesktop.FileManager1", "/org/freedesktop/FileManager1",
                                "org.freedesktop.FileManager1", bus)
            if fm.isValid():
                reply = fm.call("ShowItems", [QUrl.fromLocalFile(path).toString()], "")
                if not reply.errorName():
                    return
    except Exception:
        pass
    QDesktopServices.openUrl(QUrl.fromLocalFile(os.path.dirname(path)))


def copy_path(path: str) -> None:
    QGuiApplication.clipboard().setText(path)


def file_menu(parent: QWidget, path: str, quick_look=None, extra: list | None = None) -> QMenu:
    """Right-click menu for a file. `extra`: [(text, icon name, fn)] or None for a separator, shown first."""
    menu = QMenu(parent)
    for item in extra or []:
        if item is None:
            menu.addSeparator()
        else:
            text, icon_name, fn = item
            menu.addAction(icon(icon_name, "text") if icon_name else icon("file", "text"), text, fn)
    if extra:
        menu.addSeparator()
    if quick_look is not None:
        a = menu.addAction(icon("eye", "text"), "Quick Look", quick_look)
        a.setShortcut("Space")
    menu.addAction(icon("external-link", "text"), "Open", lambda: open_file(path))
    menu.addAction(icon("folder-open", "text"), "Show in folder", lambda: show_in_folder(path))
    menu.addAction(icon("copy", "text"), "Copy path", lambda: copy_path(path))
    exists = os.path.lexists(path)
    for a in menu.actions()[-3:]:
        a.setEnabled(exists or a.text() == "Copy path")
    return menu
