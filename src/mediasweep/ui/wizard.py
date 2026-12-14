"""The step-by-step frame every tool page shares: Choose -> Scan -> Review -> Apply -> Done.

ToolWizard only arranges and switches the steps. The tools keep their own logic and tell the wizard where they
are (main_window wires their signals to go()). Nothing here touches files."""

from __future__ import annotations

from PySide6.QtCore import QEasingCurve, QPropertyAnimation, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFontMetrics, QPainter, QPen
from PySide6.QtWidgets import (
    QAbstractButton, QAbstractItemView, QGraphicsOpacityEffect, QHBoxLayout, QLabel, QProgressBar, QPushButton, QSizePolicy,
    QStackedWidget, QVBoxLayout, QWidget,
)

from ..core.eta import Eta
from . import icons, theme, widgets
from .progress import show as show_progress

CHOOSE, SCAN, REVIEW, APPLY, DONE = range(5)


# --- stepper -------------------------------------------------------------------------------------------------


class _Step(QAbstractButton):
    """One step: a numbered circle (a tick once done) and its name. Clickable when the wizard allows it."""

    D = 26

    def __init__(self, index: int, name: str, parent=None):
        super().__init__(parent)
        self.index, self.name = index, name
        self.state = "future"  # done / current / future
        self._keyboard_focus = False
        self.setText(name)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        theme.manager().changed.connect(self.update)

    def sizeHint(self) -> QSize:
        f = self.font()
        f.setWeight(f.Weight.DemiBold)
        return QSize(self.D + 8 + QFontMetrics(f).horizontalAdvance(self.name) + 6, self.D + 6)

    def focusInEvent(self, ev) -> None:
        self._keyboard_focus = ev.reason() in (Qt.TabFocusReason, Qt.BacktabFocusReason, Qt.ShortcutFocusReason)
        super().focusInEvent(ev)

    def paintEvent(self, _ev) -> None:
        c = theme.colours()
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        circle = QRectF(1, (self.height() - self.D) / 2, self.D, self.D)
        f = self.font()
        if self.state == "current":
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(c.accent))
            p.drawEllipse(circle)
            p.setPen(QColor(c.on_accent))
        elif self.state == "done":
            p.setPen(Qt.NoPen)
            p.setBrush(theme.tint("accent"))
            p.drawEllipse(circle)
        else:
            p.setPen(QPen(QColor(c.border_strong), 1.5))
            p.setBrush(QColor(c.card))
            p.drawEllipse(circle.adjusted(0.75, 0.75, -0.75, -0.75))
            p.setPen(QColor(c.muted))
        if self.state == "done":
            icons.icon("check", "accent").paint(p, circle.adjusted(6, 6, -6, -6).toRect())
        else:
            nf = f
            nf.setWeight(nf.Weight.DemiBold)
            p.setFont(nf)
            p.drawText(circle, Qt.AlignCenter, str(self.index + 1))
        f = self.font()
        if self.state == "current":
            f.setWeight(f.Weight.DemiBold)
        p.setFont(f)
        p.setPen(QColor(c.text if self.state != "future" else c.muted))
        text = QRectF(circle.right() + 8, 0, self.width() - circle.right() - 8, self.height())
        p.drawText(text, Qt.AlignVCenter | Qt.AlignLeft, self.name)
        if self.isEnabled() and self.underMouse() and self.state != "current":
            fm = p.fontMetrics()
            y = text.center().y() + fm.ascent() / 2 + 2
            p.setPen(QPen(QColor(c.muted), 1))
            p.drawLine(int(text.left()), int(y), int(text.left() + fm.horizontalAdvance(self.name)), int(y))
        if self.hasFocus() and self._keyboard_focus:
            p.setPen(QPen(QColor(c.accent), 2))
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(QRectF(self.rect()).adjusted(1, 1, -1, -1), 6, 6)

    def enterEvent(self, ev) -> None:
        self.update()
        super().enterEvent(ev)

    def leaveEvent(self, ev) -> None:
        self.update()
        super().leaveEvent(ev)


class _Line(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.done = False
        self.setMinimumWidth(24)
        self.setFixedHeight(32)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        theme.manager().changed.connect(self.update)

    def paintEvent(self, _ev) -> None:
        c = theme.colours()
        p = QPainter(self)
        p.setPen(QPen(QColor(c.accent if self.done else c.border_strong), 2))
        y = self.height() // 2
        p.drawLine(6, y, self.width() - 6, y)


class Stepper(QWidget):
    """1 Choose — 2 Scan — 3 Review — 4 Apply — 5 Done."""

    step_clicked = Signal(int)

    def __init__(self, names: list[str], parent=None):
        super().__init__(parent)
        self.steps: list[_Step] = []
        self.lines: list[_Line] = []
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        for i, name in enumerate(names):
            if i:
                line = _Line()
                self.lines.append(line)
                lay.addWidget(line, 1)
            s = _Step(i, name)
            s.clicked.connect(lambda _=False, i=i: self.step_clicked.emit(i))
            self.steps.append(s)
            lay.addWidget(s)
        self.setMaximumWidth(760)
        self.current = 0

    def set_current(self, current: int, reachable: set[int]) -> None:
        self.current = current
        for s in self.steps:
            s.state = "current" if s.index == current else ("done" if s.index < current else "future")
            s.setEnabled(s.index in reachable and s.index != current)
            s.setCursor(Qt.PointingHandCursor if s.isEnabled() else Qt.ArrowCursor)
            s.setAccessibleName(f"Step {s.index + 1} of {len(self.steps)}: {s.name}"
                                + (", current" if s.state == "current" else ", done" if s.state == "done" else ""))
            s.update()
        for i, line in enumerate(self.lines):
            line.done = i < current
            line.update()


# --- the steps ---------------------------------------------------------------------------------------------


class ElidedLabel(QLabel):
    """One line, shortened in the middle to fit (for file paths)."""

    def __init__(self, role: str = "small", parent=None):
        super().__init__(parent)
        self.full = ""
        theme.set_role(self, role)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)

    def set_full(self, text: str) -> None:
        self.full = text
        self.setToolTip(text)
        self._elide()

    def resizeEvent(self, ev) -> None:
        super().resizeEvent(ev)
        self._elide()

    def _elide(self) -> None:
        self.setText(self.fontMetrics().elidedText(self.full, Qt.ElideMiddle, max(40, self.width())))


class ChoosePanel(QWidget):
    """Step 1: where to look (the shared drives panel goes into `slot`) and the tool's options, then Start."""

    def __init__(self, options: QWidget | None, start_buttons: list[QPushButton], hint: str, parent=None):
        super().__init__(parent)
        where = widgets.Card()
        self.slot = QVBoxLayout()
        self.slot.setContentsMargins(0, 0, 0, 0)
        where.lay.addLayout(self.slot, 1)

        right = QVBoxLayout()
        right.setSpacing(theme.SPACE["l"])
        if options is not None:
            opts = widgets.Card()
            opts.lay.addWidget(widgets.label("Options", "heading"))
            opts.lay.addWidget(options)
            right.addWidget(opts)
        go = widgets.Card()
        top = QHBoxLayout()
        top.addWidget(widgets.IconLabel("eye", "accent", 22), 0, Qt.AlignTop)
        top.addWidget(widgets.label(hint, "muted", wrap=True), 1)
        go.lay.addLayout(top)
        self.note = widgets.label("", "", wrap=True)
        self.note.setTextFormat(Qt.RichText)
        self.note.setVisible(False)
        self.note.setAccessibleName("Note")
        go.lay.addWidget(self.note)
        row = QHBoxLayout()
        row.setSpacing(theme.SPACE["s"])
        for b in start_buttons:
            row.addWidget(b)
        row.addStretch(1)
        go.lay.addLayout(row)
        right.addWidget(go)
        right.addStretch(1)

        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(theme.SPACE["l"])
        where.setMinimumWidth(380)
        lay.addWidget(where, 5)
        lay.addLayout(right, 4)

    def say(self, text: str) -> None:
        self.note.setText(text)
        self.note.setVisible(bool(text))


class ProgressPanel(QWidget):
    """Steps 2 and 4: what's happening, how far, time left, Pause / Cancel. Never frozen: the work runs in a
    worker thread and reports here."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.eta = Eta()
        card = widgets.Card(padding=theme.SPACE["xl"])
        card.setMaximumWidth(640)
        card.setMinimumWidth(420)
        self.icon = widgets.IconLabel("scan-search", "accent", 36)
        self.title = widgets.label("", "title")
        self.title.setAlignment(Qt.AlignCenter)
        self.phase = widgets.label("", "heading")
        self.bar = QProgressBar()
        self.bar.setTextVisible(False)
        self.bar.setRange(0, 0)
        self.bar.setAccessibleName("Progress")
        self.detail = widgets.label("", "")
        self.left = widgets.label("", "muted")
        self.current = ElidedLabel("small")
        self.pause_btn = widgets.button("Pause", "", "pause")
        self.cancel_btn = widgets.button("Cancel", "", "x")
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        buttons.addWidget(self.pause_btn)
        buttons.addWidget(self.cancel_btn)
        buttons.addStretch(1)
        safe = widgets.label("", "small", wrap=True)
        safe.setAlignment(Qt.AlignCenter)
        self.safe = safe
        card.lay.addWidget(self.icon, 0, Qt.AlignHCenter)
        card.lay.addWidget(self.title)
        card.lay.addSpacing(theme.SPACE["s"])
        card.lay.addWidget(self.phase)
        card.lay.addWidget(self.bar)
        card.lay.addWidget(self.detail)
        card.lay.addWidget(self.left)
        card.lay.addWidget(self.current)
        card.lay.addSpacing(theme.SPACE["s"])
        card.lay.addLayout(buttons)
        card.lay.addWidget(safe)
        lay = QVBoxLayout(self)
        lay.addStretch(1)
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(card, 3)
        row.addStretch(1)
        lay.addLayout(row)
        lay.addStretch(2)

    def start(self, title: str, icon_name: str = "scan-search", can_pause: bool = False, safe: str = "") -> None:
        self.title.setText(title)
        self.icon.set(icon_name)
        self.phase.setText("Starting…")
        self.detail.setText("")
        self.left.setText("")
        self.current.set_full("")
        self.bar.setRange(0, 0)
        self.eta.reset()
        self.pause_btn.setVisible(can_pause)
        self.pause_btn.setText(" Pause")
        self.pause_btn.setEnabled(True)
        self.cancel_btn.setEnabled(True)
        self.safe.setText(safe)
        self.safe.setVisible(bool(safe))

    def report(self, phase: str, done, total, what: str, current: str = "") -> str:
        """Move the bar and show one progress update; returns the ' · about 4 min left …' text (or '')."""
        left = show_progress(self.bar, self.eta, phase, done, total)
        self.show_text(phase, what, left, current)
        return left

    def show_text(self, phase: str, what: str, left: str, current: str = "") -> None:
        self.phase.setText(phase)
        self.detail.setText(what)
        if left:
            left = left.removeprefix(" · ")
            self.left.setText(left[:1].upper() + left[1:])
        else:
            self.left.setText("")
        self.current.set_full(current)

    def paused(self, on: bool) -> None:
        self.pause_btn.setText(" Resume" if on else " Pause")
        self.pause_btn.setAccessibleName("Resume" if on else "Pause")
        if on:
            self.left.setText("Paused")


class DonePanel(QWidget):
    """Step 5: what happened, with Undo right there."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.card = card = widgets.Card(padding=theme.SPACE["xl"])
        card.setMaximumWidth(720)
        card.setMinimumWidth(460)
        self.icon = widgets.IconLabel("circle-check", "keep", 44)
        self.title = widgets.label("", "title")
        self.title.setAlignment(Qt.AlignCenter)
        self.title.setWordWrap(True)
        self.body = widgets.label("", "", wrap=True)
        self.body.setTextFormat(Qt.RichText)
        self.body.setAlignment(Qt.AlignCenter)
        self.extra = QVBoxLayout()
        self.extra.setSpacing(theme.SPACE["s"])
        self.buttons_row = QVBoxLayout()
        self.buttons_row.setSpacing(theme.SPACE["s"])
        self.buttons: dict[str, QPushButton] = {}
        card.lay.addWidget(self.icon, 0, Qt.AlignHCenter)
        card.lay.addWidget(self.title)
        card.lay.addWidget(self.body)
        card.lay.addLayout(self.extra)
        card.lay.addSpacing(theme.SPACE["s"])
        card.lay.addLayout(self.buttons_row)
        lay = QVBoxLayout(self)
        lay.addStretch(1)
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(card, 3)
        row.addStretch(1)
        lay.addLayout(row)
        lay.addStretch(2)

    def show_result(self, title: str, body: str, actions: list[tuple[str, str, str, object]], ok: bool = True,
                    extra: list[QWidget] | None = None) -> None:
        """actions: (text, kind, icon name, callback); the first 'primary' one gets the focus."""
        self.icon.set("circle-check" if ok else "triangle-alert", "keep" if ok else "review")
        self.title.setText(title)
        self.body.setText(body)
        self.body.setVisible(bool(body))
        _clear(self.extra)
        for w in extra or []:
            self.extra.addWidget(w)
        _clear(self.buttons_row)
        self.buttons = {}
        first = None
        per_row = 3 if len(actions) > 4 else 4   # five buttons: two centred rows, not one overflowing row
        for start in range(0, len(actions), per_row):
            row = QWidget()
            rl = QHBoxLayout(row)
            rl.setContentsMargins(0, 0, 0, 0)
            rl.setSpacing(theme.SPACE["s"])
            rl.addStretch(1)
            for text, kind, icon_name, fn in actions[start:start + per_row]:
                b = widgets.button(text.replace("&", "&&"), kind, icon_name or None)   # "&" is not a mnemonic
                b.clicked.connect(fn)
                self.buttons[text] = b
                rl.addWidget(b)
                if kind == "primary" and first is None:
                    first = b
            rl.addStretch(1)
            self.buttons_row.addWidget(row)
        if first is not None:
            first.setDefault(True)
            first.setFocus()


def _clear(layout) -> None:
    while layout.count():
        item = layout.takeAt(0)
        w = item.widget()
        if w is not None:
            w.hide()
            w.deleteLater()


class ToolWizard(QWidget):
    """Stepper on top; Choose, progress (Scan and Apply), Review and Done underneath."""

    def __init__(self, steps: list[str], options: QWidget | None, start_buttons: list[QPushButton],
                 review: QWidget, hint: str, review_status: QLabel | None = None, parent=None):
        super().__init__(parent)
        self.stepper = Stepper(steps)
        self.stepper.step_clicked.connect(self._clicked)
        self.choose = ChoosePanel(options, start_buttons, hint)
        self.slot = self.choose.slot
        self.progress = ProgressPanel()
        self.done = DonePanel()
        self.has_results = False
        self.busy = False

        self.review_host = QWidget()
        rl = QVBoxLayout(self.review_host)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.setSpacing(theme.SPACE["s"])
        bar = QHBoxLayout()
        self.back_btn = widgets.button("Look somewhere else", "flat", "chevron-left")
        self.back_btn.setToolTip("Back to step 1. What's shown here stays until you scan again.")
        self.back_btn.clicked.connect(lambda: self.go(CHOOSE))
        bar.addWidget(self.back_btn, 0, Qt.AlignTop)
        if review_status is not None:
            bar.addWidget(review_status, 1)
        else:
            bar.addStretch(1)
        rl.addLayout(bar)
        rl.addWidget(review, 1)

        self.stack = QStackedWidget()
        for w in (self.choose, self.progress, self.review_host, self.done):
            self.stack.addWidget(w)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(theme.SPACE["l"])
        lay.addWidget(self.stepper)
        lay.addWidget(self.stack, 1)
        self.step = CHOOSE
        self._anim = None
        self.go(CHOOSE, animate=False)

    def reachable(self) -> set[int]:
        if self.busy:
            return set()
        out = {CHOOSE}
        if self.has_results:
            out.add(REVIEW)
        if self.step == DONE:
            out.add(DONE)
        return out

    def _clicked(self, i: int) -> None:
        if i in self.reachable():
            self.go(i)

    def go(self, step: int, animate: bool = True) -> None:
        self.busy = step in (SCAN, APPLY)
        page = {CHOOSE: self.choose, SCAN: self.progress, REVIEW: self.review_host, APPLY: self.progress,
                DONE: self.done}[step]
        changed = self.stack.currentWidget() is not page
        self.step = step
        self.stack.setCurrentWidget(page)
        self.stepper.set_current(step, self.reachable())
        if step != CHOOSE:
            self.choose.say("")
        if changed:  # keyboard users land on the list of this step, not on whatever button came first
            for view in page.findChildren(QAbstractItemView):   # the first one that is showing
                if view.isVisibleTo(self):
                    view.setFocus(Qt.OtherFocusReason)
                    break
        ms = theme.manager().ms("page") if animate and changed else 0
        if ms:
            effect = QGraphicsOpacityEffect(page)
            page.setGraphicsEffect(effect)
            anim = QPropertyAnimation(effect, b"opacity", self)
            anim.setDuration(ms)
            anim.setStartValue(0.0)
            anim.setEndValue(1.0)
            anim.setEasingCurve(QEasingCurve.OutCubic)
            anim.finished.connect(lambda p=page: p.setGraphicsEffect(None))
            anim.start()
            self._anim = anim


class TidyBar(widgets.Card):
    """Shown on the tool pages while "Tidy this drive" walks through Duplicates, Movies & TV and Photos."""

    def __init__(self, parent=None):
        super().__init__(parent, padding=theme.SPACE["m"])
        self.text = widgets.label("", "")
        self.text.setTextFormat(Qt.RichText)
        self.text.setAccessibleName("Tidy this drive")
        self.next_btn = widgets.button("Next", "primary", "arrow-right")
        self.stop_btn = widgets.button("Stop tidying", "flat", "x")
        row = QHBoxLayout()
        row.setSpacing(theme.SPACE["m"])
        row.addWidget(widgets.IconLabel("sparkles", "accent", 20))
        row.addWidget(self.text, 1)
        row.addWidget(self.stop_btn)
        row.addWidget(self.next_btn)
        self.lay.addLayout(row)
        self.hide()
