"""Movies & TV review: one row per movie or show (poster, match confidence, where it goes), and a toggle that
ticks or unticks all of its files. A view over the same Plan the file list shows: ticks go through the
PreviewModel, so the plan is re-validated exactly as when ticking rows by hand."""

from __future__ import annotations

import os
from dataclasses import dataclass, field

from PySide6.QtCore import QAbstractListModel, QModelIndex, QRect, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QListView, QStyle, QStyledItemDelegate

from ..core.media.naming import display_title, episode_code
from ..core.plan import Plan
from . import theme
from .icons import icon

ROW_H = 84
POSTER = QSize(44, 66)
TOGGLE_W = 112
SURE = 75


@dataclass
class Title:
    key: tuple
    name: str
    kind: str                    # movie / episode / none
    match: object = None
    rows: list[int] = field(default_factory=list)      # videos
    sub_rows: list[int] = field(default_factory=list)  # their subtitles
    codes: list[str] = field(default_factory=list)     # S01E01 ...
    folder: str = ""             # where they end up, relative to the drive

    def all_rows(self) -> list[int]:
        return self.rows + self.sub_rows


def build_titles(plan: Plan) -> list[Title]:
    titles: dict[tuple, Title] = {}
    of_video: dict[str, tuple] = {}
    for i, m in enumerate(plan.moves):
        if "item" not in m.info or m.info.get("junk"):
            continue
        mt = m.info.get("match")
        if mt is not None:
            key = (mt.kind, mt.title, mt.year)
            name = display_title(mt.title, mt.year)
        else:
            g = m.info["item"].guess
            key = ("none", g.title, g.year)
            name = display_title(g.title or os.path.basename(m.src), g.year)
        t = titles.setdefault(key, Title(key, name, mt.kind if mt else "none", mt))
        t.rows.append(i)
        of_video[m.src] = key
        if mt is not None and mt.kind == "episode" and mt.season is not None:
            t.codes.append(episode_code(mt.season, mt.episodes))
    for i, m in enumerate(plan.moves):
        v = m.info.get("subtitle_of")
        if v in of_video:
            titles[of_video[v]].sub_rows.append(i)
    for t in titles.values():
        dsts = [plan.moves[i] for i in t.rows if plan.moves[i].action != "trash"]
        if dsts:
            m0 = dsts[0]
            try:
                common = os.path.commonpath([os.path.dirname(m.dst) for m in dsts])
            except ValueError:
                common = os.path.dirname(m0.dst)
            if t.kind == "episode" and os.path.basename(common).lower().startswith("season"):
                common = os.path.dirname(common)
            mount = m0.dst_drive.mountpoint if m0.dst_drive else "/"
            t.folder = f"{m0.dst_drive.display_name if m0.dst_drive else ''} ▸ {os.path.relpath(common, mount)}"
        t.codes.sort()
    return sorted(titles.values(), key=lambda t: (t.kind == "none", t.name.casefold()))


class TitleModel(QAbstractListModel):
    def __init__(self, preview):
        super().__init__()
        self.preview = preview       # PreviewTable: its model holds the plan and the ticks
        self.titles: list[Title] = []

    def rebuild(self) -> None:
        self.beginResetModel()
        pm = self.preview.model
        self.titles = build_titles(pm.plan) if pm is not None else []
        self.endResetModel()

    def plan(self) -> Plan | None:
        return self.preview.model.plan if self.preview.model is not None else None

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.titles)

    def state(self, t: Title) -> str:
        plan = self.plan()
        ok = [i for i in t.rows if plan.moves[i].ok]
        if not ok:
            return "blocked"
        on = sum(plan.moves[i].checked for i in ok)
        return "on" if on == len(ok) else ("off" if on == 0 else "some")

    def confidence(self, t: Title) -> tuple[str, str]:
        """(text, colour) for the match pill."""
        mt = t.match
        if mt is None or mt.source == "parsed":
            return "No match", "muted"
        if mt.source == "manual":
            return "Your pick", "keep"
        if any(self.plan().moves[i].info.get("unsure") for i in t.rows) or mt.confidence < SURE:
            return f"{mt.confidence}% · check", "review"
        return f"{mt.confidence}% match", "keep"

    def problems(self, t: Title) -> list[str]:
        plan = self.plan()
        return [p for i in t.rows for p in plan.moves[i].problems]

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid():
            return None
        t = self.titles[index.row()]
        if role == Qt.DisplayRole:   # what a screen reader says
            state = {"on": "will be renamed", "off": "skipped", "some": "partly ticked",
                     "blocked": "can't be moved"}[self.state(t)]
            return f"{t.name}, {self.kind_text(t)}, {self.confidence(t)[0]}, {state}"
        if role == Qt.UserRole:
            return t
        return None

    def kind_text(self, t: Title) -> str:
        n = len(t.rows)
        if t.kind == "movie":
            s = "Movie" + (f" · {n} files" if n > 1 else "")
        elif t.kind == "episode":
            span = f" ({t.codes[0]}–{t.codes[-1]})" if len(t.codes) > 1 else (f" ({t.codes[0]})" if t.codes else "")
            s = f"TV show · {n} episode{'s' if n != 1 else ''}{span}"
        else:
            s = f"Not matched · {n} file{'s' if n != 1 else ''}"
        if t.sub_rows:
            s += f" · +{len(t.sub_rows)} subtitle{'s' if len(t.sub_rows) != 1 else ''}"
        return s

    def toggle(self, row: int) -> None:
        pm = self.preview.model
        t = self.titles[row]
        on = self.state(t) != "on"
        for i in t.all_rows():
            if pm.plan.moves[i].ok:
                pm.setData(pm.index(i, 0), Qt.Checked if on else Qt.Unchecked, Qt.CheckStateRole)
        self.dataChanged.emit(self.index(row), self.index(row))


def toggle_rect(r: QRect) -> QRect:
    return QRect(r.right() - TOGGLE_W - 12, r.center().y() - 15, TOGGLE_W, 30)


def _font(base: QFont, px: float, weight: int = 400) -> QFont:
    f = QFont(base)
    f.setPixelSize(round(px))
    f.setWeight(QFont.Weight(weight))
    return f


class TitleDelegate(QStyledItemDelegate):
    def __init__(self, poster, parent=None):
        super().__init__(parent)
        self.poster = poster         # path -> QPixmap or None

    def sizeHint(self, option, index) -> QSize:
        return QSize(400, ROW_H)

    def paint(self, p: QPainter, option, index) -> None:
        c = theme.colours()
        model: TitleModel = index.model()
        t: Title = index.data(Qt.UserRole)
        r = QRectF(option.rect).adjusted(2, 3, -2, -3)
        p.save()
        p.setRenderHint(QPainter.Antialiasing)
        selected = bool(option.state & QStyle.State_Selected)
        hovered = bool(option.state & QStyle.State_MouseOver)
        p.setPen(QPen(QColor(c.accent if selected else c.border), 2 if selected and option.state & QStyle.State_HasFocus
                      else 1))
        p.setBrush(theme.tint("accent", 0.08) if selected else QColor(c.card_hover if hovered else c.card))
        p.drawRoundedRect(r.adjusted(0.5, 0.5, -0.5, -0.5), theme.RADIUS["card"], theme.RADIUS["card"])
        # Poster
        pr = QRectF(r.left() + 12, r.center().y() - POSTER.height() / 2, POSTER.width(), POSTER.height())
        path = QPainterPath()
        path.addRoundedRect(pr, 5, 5)
        p.setClipPath(path)
        p.fillRect(pr, QColor(c.sidebar))
        pix = self.poster(t.match.poster_file if t.match else None)
        if pix is not None:
            p.drawPixmap(pr.toRect(), pix)
        else:
            icon("clapperboard" if t.kind != "episode" else "film", "muted").paint(p, pr.adjusted(10, 21, -10, -21)
                                                                                    .toRect())
        p.setClipping(False)
        state = model.state(t)
        tog = toggle_rect(option.rect)
        conf_text, conf_col = model.confidence(t)
        base = option.font
        # Text
        x = pr.right() + 14
        w = tog.left() - x - 140
        p.setFont(_font(base, theme.TYPE["heading"][0] - 1, 600))
        p.setPen(QColor(c.text if state != "off" else c.muted))
        fm = p.fontMetrics()
        p.drawText(QRectF(x, r.top() + 10, w, 22), Qt.AlignLeft | Qt.AlignVCenter,
                   fm.elidedText(t.name, Qt.ElideRight, int(w)))
        p.setFont(_font(base, theme.TYPE["small"][0]))
        p.setPen(QColor(c.muted))
        fm = p.fontMetrics()
        p.drawText(QRectF(x, r.top() + 32, w, 18), Qt.AlignLeft | Qt.AlignVCenter,
                   fm.elidedText(model.kind_text(t), Qt.ElideRight, int(w)))
        probs = model.problems(t)
        if probs:
            line3, col = probs[0] + (f" (+{len(probs) - 1} more)" if len(probs) > 1 else ""), "trash"
        elif conf_col == "review":
            line3, col = "Not sure this is the right title: check it (Change match…), then tick it.", "review"
        else:
            line3, col = ("→ " + t.folder) if t.folder else "", "muted"
        p.setPen(QColor(getattr(c, col)))
        p.drawText(QRectF(x, r.top() + 51, tog.left() - x - 12, 18), Qt.AlignLeft | Qt.AlignVCenter,
                   fm.elidedText(line3, Qt.ElideMiddle, int(tog.left() - x - 12)))
        # Match confidence
        p.setFont(_font(base, theme.TYPE["small"][0], 600))
        cw = p.fontMetrics().horizontalAdvance(conf_text) + 20
        self._pill(p, QRectF(tog.left() - cw - 12, r.top() + 12, cw, 22), conf_col, conf_text)
        # Rename / Skip toggle
        if state == "blocked":
            self._pill(p, QRectF(tog), "trash", "Can't move", "triangle-alert")
        elif state == "on":
            self._pill(p, QRectF(tog), "keep", "Rename", "check")
        elif state == "some":
            self._pill(p, QRectF(tog), "review", "Some", "check")
        else:
            self._pill(p, QRectF(tog), "muted", "Skip")
        p.restore()

    def _pill(self, p: QPainter, r: QRectF, colour: str, text: str, icon_name: str | None = None) -> None:
        c = theme.colours()
        p.setPen(Qt.NoPen)
        p.setBrush(theme.tint(colour))
        p.drawRoundedRect(r, r.height() / 2, r.height() / 2)
        p.setPen(QColor(getattr(c, colour)))
        if icon_name:
            w = 16 + 6 + p.fontMetrics().horizontalAdvance(text)
            x = r.center().x() - w / 2
            icon(icon_name, colour).paint(p, QRect(int(x), int(r.center().y() - 8), 16, 16))
            p.drawText(QRectF(x + 22, r.top(), r.width(), r.height()), Qt.AlignLeft | Qt.AlignVCenter, text)
        else:
            p.drawText(r, Qt.AlignCenter, text)


class TitleList(QListView):
    """Click the Rename/Skip pill (or press Space) to tick or untick a whole movie or show; Enter or a
    double-click opens Change match."""

    change_match = Signal(int)   # a plan row of the title

    def __init__(self, preview, poster, parent=None):
        super().__init__(parent)
        self.titles = TitleModel(preview)
        self.setModel(self.titles)
        self.setItemDelegate(TitleDelegate(poster, self))
        self.setMouseTracking(True)
        self.setUniformItemSizes(True)
        self.setSpacing(2)
        self.setVerticalScrollMode(QListView.ScrollPerPixel)
        self.setFrameShape(QListView.NoFrame)
        self.setAccessibleName("Movies and shows found")
        self.setProperty("surface", "page")
        self.doubleClicked.connect(lambda idx: self._change(idx.row()))
        theme.manager().changed.connect(self.viewport().update)

    def rebuild(self) -> None:
        cur = self.currentIndex().row()
        self.titles.rebuild()
        if self.titles.rowCount():
            self.setCurrentIndex(self.titles.index(max(0, min(cur, self.titles.rowCount() - 1))))

    def _change(self, row: int) -> None:
        if 0 <= row < len(self.titles.titles):
            self.change_match.emit(self.titles.titles[row].rows[0])

    def current_plan_row(self) -> int | None:
        row = self.currentIndex().row()
        return self.titles.titles[row].rows[0] if 0 <= row < len(self.titles.titles) else None

    def mousePressEvent(self, ev) -> None:
        idx = self.indexAt(ev.position().toPoint())
        if idx.isValid() and ev.button() == Qt.LeftButton and toggle_rect(self.visualRect(idx)).contains(
                ev.position().toPoint()):
            self.setCurrentIndex(idx)
            self.titles.toggle(idx.row())
            return
        super().mousePressEvent(ev)

    def keyPressEvent(self, ev) -> None:
        idx = self.currentIndex()
        if idx.isValid() and ev.key() == Qt.Key_Space:
            self.titles.toggle(idx.row())
            return
        if idx.isValid() and ev.key() in (Qt.Key_Return, Qt.Key_Enter):
            self._change(idx.row())
            return
        super().keyPressEvent(ev)
