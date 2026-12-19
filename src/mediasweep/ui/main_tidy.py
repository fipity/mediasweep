""""Tidy this drive": Duplicates, Movies & TV, Photos & Videos, then Empty folders on one drive, with a TidyBar on each
tool page and a Next button on each Done step. self.tidy = {drive, step} or None."""

from __future__ import annotations

import html

from ..core.drives import Drive
from .icons import icon


class TidyMixin:
    """MainWindow's Tidy this drive walk."""

    TIDY = [("duplicates", "Duplicates"), ("movies", "Movies & TV"), ("photos", "Photos & Videos"),
            ("empty", "Empty folders")]     # last: the other tools leave folders empty

    def tidy_drive(self, drive: Drive) -> None:
        """Duplicates, Movies & TV, Photos & Videos, then Empty folders, all on this drive. Each step is the tool's own
        page with its own preview; a bar on top says where you are and goes on to the next tool."""
        self.tidy = {"drive": drive, "step": 0}
        self._tidy_run()

    def tidy_next(self) -> None:
        if self.tidy is None:
            return
        self.tidy["step"] += 1
        if self.tidy["step"] >= len(self.TIDY):
            name = self.tidy["drive"].display_name
            self.tidy_stop()
            self.show_page("home")
            self.toast(f"Finished tidying {name}. Everything you changed is in History and can be undone.", "ok",
                       ("History", lambda: self.show_page("history")))
            return
        self._tidy_run()

    def tidy_stop(self) -> None:
        self.tidy = None
        self._tidy_bars()

    def _tidy_run(self) -> None:
        key = self.TIDY[self.tidy["step"]][0]
        self._tidy_bars()
        self.drive_tool(key, self.tidy["drive"])

    def _tidy_bars(self) -> None:
        t = self.tidy
        for bar in self.tidy_bars:
            bar.setVisible(t is not None)
            if t is None:
                continue
            i = t["step"]
            bar.text.setText(f"Tidying <b>{html.escape(t['drive'].display_name)}</b> · step {i + 1} of "
                             f"{len(self.TIDY)}: {self.TIDY[i][1]}. Skip what you don't need.")
            last = i + 1 >= len(self.TIDY)
            bar.next_btn.setText(" Finish" if last else f" Next: {self.TIDY[i + 1][1]}".replace("&", "&&"))
            bar.next_btn.setIcon(icon("check" if last else "arrow-right", "on_accent"))

    def _tidy_action(self) -> list:
        """A Done panel's "go on" button while tidying."""
        if self.tidy is None:
            return []
        i = self.tidy["step"]
        text = "Finish tidying" if i + 1 >= len(self.TIDY) else f"Next: {self.TIDY[i + 1][1]}"
        return [(text, "primary", "arrow-right", self.tidy_next)]

    def drive_tool(self, key: str, drive: Drive) -> None:
        if key == "duplicates":
            self.show_page("duplicates")
            self.start_scan([drive.mountpoint])
        elif key == "movies":
            self.show_page("movies")
            self.renamer.find([drive.mountpoint])
        elif key == "photos":
            self.show_page("photos")
            self.photos.find([drive.mountpoint])
        elif key == "empty":
            self.show_page("empty")
            self.empty.find([drive.mountpoint])
        elif key == "space":
            self.show_page("space")
            self.space.find([drive.mountpoint])
