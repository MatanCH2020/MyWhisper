"""Non-activating recording HUD, anchored to the cursor's screen per session."""
import ctypes
import math
import sys
import time

from PySide6.QtCore import (QEasingCurve, QPoint, QRectF, Qt, QTimer,
                            QParallelAnimationGroup, QPropertyAnimation)
from PySide6.QtGui import QColor, QCursor, QFont, QFontMetricsF, QLinearGradient, QPainter, QPen, QTextOption
from PySide6.QtWidgets import QApplication, QWidget

import icons
import theme
import hud_themes
from mode_controls import ModeSelector


RESULT_LABELS = {
    "saved": "התמלול נשמר",
    "withheld": "לא הודבק · התמלול נשמר",
    "withheld_unsaved": "לא הודבק · השמירה לא אומתה",
}


def motion_enabled():
    """Windows' client-area animation accessibility preference (SPI_GET...)."""
    if sys.platform == "win32":
        enabled = ctypes.c_int(1)
        try:
            if ctypes.windll.user32.SystemParametersInfoW(
                    0x1042, 0, ctypes.byref(enabled), 0):
                return bool(enabled.value)
        except (AttributeError, OSError):
            pass
    return True


def hud_position(available, size):
    """Qt logical coordinates; includes negative monitor origins and taskbars."""
    x = available.x() + (available.width() - size.width()) // 2
    y = available.y() + 32
    return QPoint(max(available.x(), min(x, available.right() - size.width() + 1)),
                  max(available.y(), min(y, available.bottom() - size.height() + 1)))


class Overlay(QWidget):
    CARD_W, CARD_H, SHADOW = 360, 160, 8

    def __init__(self, level_provider):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint
                         | Qt.Tool | Qt.WindowDoesNotAcceptFocus)
        self.setWindowTitle("MyWhisper — Recording HUD")
        self.setLayoutDirection(Qt.RightToLeft)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setFocusPolicy(Qt.NoFocus)
        self.setFixedSize(self.CARD_W + self.SHADOW * 2,
                          self.CARD_H + self.SHADOW * 2)
        self.mode = ModeSelector(self, nonactivating=True)
        self.mode.setGeometry(self.SHADOW + 4, self.SHADOW + 78, self.CARD_W - 8, 78)
        # The HUD always has a dark surface, independent of the main window.
        self.mode.setStyleSheet(theme.build_qss(theme.DARK))
        self.level_provider = level_provider
        self.state = "idle"
        self.frame = 0
        self._started = 0.0
        self._elapsed = 0
        self._screen = None
        self._motion = True
        self._level = 0.0
        self._mic = icons.icon("mic", "#FF777D", 24)
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)
        self._result_timer = QTimer(self)
        self._result_timer.setSingleShot(True)
        self._result_timer.timeout.connect(lambda: self.set_state("idle"))
        self._entrance = QParallelAnimationGroup(self)
        self._slide = QPropertyAnimation(self, b"pos", self._entrance)
        self._fade = QPropertyAnimation(self, b"windowOpacity", self._entrance)
        for animation in (self._slide, self._fade):
            animation.setDuration(220)
            animation.setEasingCurve(QEasingCurve.OutCubic)
            self._entrance.addAnimation(animation)
        QApplication.instance().screenRemoved.connect(self._screen_removed)
        self.set_skin(hud_themes.DEFAULT)

    def set_skin(self, key):
        self.skin_key = hud_themes.normalize(key)
        self.skin = hud_themes.THEMES[self.skin_key]
        self.CARD_W = self.skin.width
        self.CARD_H = self.skin.content_height + 80
        self.setFixedSize(self.CARD_W + self.SHADOW * 2, self.CARD_H + self.SHADOW * 2)
        self.mode.setGeometry(self.SHADOW + 4, self.SHADOW + self.skin.content_height,
                              self.CARD_W - 8, 78)
        self._reposition()
        self.update()

    def nativeEvent(self, event_type, message):
        if sys.platform == "win32":
            from ctypes import wintypes
            msg = wintypes.MSG.from_address(int(message))
            if msg.message == 0x0021:  # WM_MOUSEACTIVATE: handle click, keep editor focus
                return True, 3  # MA_NOACTIVATE
        return super().nativeEvent(event_type, message)

    def _choose_screen(self, excluded=None):
        screen = QApplication.screenAt(QCursor.pos())
        if screen is None or screen == excluded:
            screen = QApplication.primaryScreen()
        if screen == excluded:
            screen = next((s for s in QApplication.screens() if s != excluded), None)
        return screen

    def _bind_screen(self, screen):
        if self._screen is not None:
            try:
                self._screen.availableGeometryChanged.disconnect(self._reposition)
            except (RuntimeError, TypeError):
                pass  # The native screen may already have been destroyed.
        self._screen = screen
        if screen is not None:
            screen.availableGeometryChanged.connect(self._reposition)

    def _reposition(self, *_):
        if self._screen is not None and self.state != "idle":
            self._entrance.stop()
            self.setWindowOpacity(1.0)
            self.move(hud_position(self._screen.availableGeometry(), self.size()))

    def _screen_removed(self, screen):
        if screen == self._screen:
            self._bind_screen(self._choose_screen(excluded=screen))
            self._reposition()

    def set_state(self, state):
        previous = self.state
        self._result_timer.stop()
        self.state = state if state in ("recording", "transcribing", "polishing", *RESULT_LABELS) else "idle"
        if self.state == "idle":
            self._timer.stop()
            self._entrance.stop()
            self.hide()
            self.setWindowOpacity(1.0)
            self._bind_screen(None)
            return
        if self.state in RESULT_LABELS:
            # Do not surface the HUD in a new window when the active one was
            # already dismissed (for example, during fullscreen pause).
            if previous == "idle":
                self.state = "idle"
                return
            self._timer.stop()
            self._entrance.stop()
            self.setWindowOpacity(1.0)
            self._reposition()
            self.setAccessibleName(RESULT_LABELS[self.state])
            self._result_timer.start(1350 if self.state == "saved" else 2400)
            self.update()
            return
        new_recording = self.state == "recording" and previous != "recording"
        if new_recording:
            self._started = time.monotonic()
            self._elapsed = 0
            self._level = 0.0
            self._last_signal = self._started
            self._quiet_input = False
        if previous == "idle" or new_recording:
            self.frame = 0
            self._motion = motion_enabled()
            self._bind_screen(self._choose_screen())
            self._reposition()
            target = self.pos()
            if self._motion:
                self.move(target - QPoint(0, 18))
                self.setWindowOpacity(0.0)
                self._slide.setStartValue(self.pos())
                self._slide.setEndValue(target)
                self._fade.setStartValue(0.0)
                self._fade.setEndValue(1.0)
            self.show()
            self.raise_()
            if self._motion:
                self._entrance.start()
        self.setAccessibleName({"recording": "מקליט", "transcribing": "מתמלל במחשב",
                                "polishing": "מעבד עם AI בענן"}[self.state])
        self._timer.start(33 if self._motion else 100)
        self.update()

    def _tick(self):
        self.frame += 1
        if self.state == "recording":
            self._elapsed = max(0, int(time.monotonic() - self._started))
            try:
                value = float(self.level_provider())
                target = max(0.0, min(1.0, value)) if math.isfinite(value) else 0.0
            except (TypeError, ValueError, RuntimeError):
                target = 0.0
            self._level += (target - self._level) * 0.4
            now = time.monotonic()
            if target >= 0.002:
                self._last_signal = now
            quiet = now - getattr(self, "_last_signal", now) >= 3
            if quiet != getattr(self, "_quiet_input", False):
                self._quiet_input = quiet
                self.setAccessibleName("מקליט, כמעט אין קול" if quiet else "מקליט")
        self.update()

    def closeEvent(self, event):
        self.set_state("idle")
        super().closeEvent(event)

    def _text(self, painter, rect, text, pixels, color, *, rtl=False, bold=False):
        """Use physical alignment and explicit direction, independent of app RTL.

        Qt's flag-based drawText mirrors AlignLeft/Right in an RTL application.
        QTextOption plus AlignAbsolute keeps each run in its own reserved region.
        Measure the actual font so a fallback font cannot silently clip a label.
        """
        font = QFont()
        font.setFamilies([theme.pick_font(), "Segoe UI", "Arial", "Arial Hebrew"])
        font.setPixelSize(pixels)
        font.setBold(bold)
        while font.pixelSize() > 12:
            metrics = QFontMetricsF(font)
            if metrics.horizontalAdvance(text) <= rect.width() and metrics.height() <= rect.height():
                break
            font.setPixelSize(font.pixelSize() - 1)
        option = QTextOption()
        option.setTextDirection(Qt.RightToLeft if rtl else Qt.LeftToRight)
        option.setAlignment(Qt.AlignAbsolute | Qt.AlignVCenter |
                            (Qt.AlignRight if rtl else Qt.AlignLeft))
        option.setWrapMode(QTextOption.NoWrap)
        painter.setFont(font)
        painter.setPen(QColor(color))
        painter.drawText(rect, text, option)

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        s = self.SHADOW
        card = QRectF(s, s, self.CARD_W, self.CARD_H)
        p.setPen(Qt.NoPen)
        for spread in range(6, 0, -2):
            p.setBrush(QColor(0, 0, 0, 6))
            p.drawRoundedRect(card.adjusted(-spread, -spread + 2, spread, spread + 2),
                              self.skin.radius + spread, self.skin.radius + spread)
        gradient = QLinearGradient(card.topLeft(), card.bottomLeft())
        gradient.setColorAt(0, QColor(self.skin.top))
        gradient.setColorAt(1, QColor(self.skin.bottom))
        p.setBrush(gradient)
        p.setPen(QPen(QColor(self.skin.edge), 1))
        p.drawRoundedRect(card, self.skin.radius, self.skin.radius)
        if self.state in RESULT_LABELS:
            result_color = QColor("#A2F2BB" if self.state == "saved" else "#FFD187")
            center_x, center_y = s+30, s+self.skin.content_height//2
            p.setPen(QPen(result_color, 2.5, Qt.SolidLine, Qt.RoundCap))
            if self.state == "saved":
                p.drawLine(center_x-6, center_y, center_x-2, center_y+4)
                p.drawLine(center_x-2, center_y+4, center_x+7, center_y-5)
            else:
                p.drawLine(center_x, center_y-7, center_x, center_y+2)
                p.drawPoint(center_x, center_y+7)
            self._text(p, QRectF(s+57, s, self.CARD_W-73, self.skin.content_height),
                       RESULT_LABELS[self.state], 16, "#F5F6FA", rtl=True, bold=True)
            p.end()
            return
        recording = self.state == "recording"
        accent = QColor(self.skin.accent)
        status = ("מקליט" if recording else "מעבד עם \u2066AI\u2069 בענן"
                  if self.state == "polishing" else "מתמלל במחשב")
        if recording and getattr(self, "_quiet_input", False):
            status, accent = "מקליט · אין קול", QColor("#FFD187")
        w = self.CARD_W
        y = s + (9 if self.skin.stacked else 12)
        if recording:
            self._mic.paint(p, s+w-36, y+3, 17, 17)
        else:
            p.setPen(QPen(accent, 2.5, Qt.SolidLine, Qt.RoundCap))
            angle = -(self.frame * 9 % 360) if self._motion else 90
            p.drawArc(QRectF(s+w-36, y+3, 15, 15), angle * 16, 265 * 16)
        title_left = 85 if self.skin.stacked else 174
        self._text(p, QRectF(s+title_left, y, w-title_left-46, 23), status,
                   16, "#F5F6FA", rtl=True, bold=True)
        self._text(p, QRectF(s+15, y, 56, 23),
                   f"{self._elapsed // 60:02d}:{self._elapsed % 60:02d}", 14, "#CEDCE8")
        if recording and self.skin_key != "quiet":
            self._text(p, QRectF(s+w-141, s+(55 if self.skin.stacked else 36), 123, 18),
                       "\u2066Esc\u2069 לביטול", 12, "#CEDCE8", rtl=True)
        if self.skin.stacked:
            p.setPen(QPen(QColor(self.skin.edge), 1))
            p.drawLine(s+16, s+37, s+w-16, s+37)
        x = s + (w//2 - 80 if self.skin.stacked else 74)
        middle = s + (60 if self.skin.stacked else y-s+11)
        p.setPen(Qt.NoPen)
        p.setBrush(accent)
        count = 20 if self.skin.stacked else 16
        if recording:
            for i in range(count):
                phase = self.frame * 0.22 if self._motion else 0
                wave = (math.sin(phase + i * 0.55) + 1) / 2
                h = 3 + self._level * (24 if self.skin.stacked else 19) * (0.35 + 0.65 * wave)
                gap = 8 if self.skin.stacked else 6
                p.drawRoundedRect(QRectF(x+i*gap, middle-h/2, 3.5, h), 1.75, 1.75)
        else:
            for i in range(3):
                dot = QColor(accent)
                if self._motion and i != (self.frame // 6) % 3:
                    dot.setAlpha(125)
                p.setBrush(dot)
                p.drawEllipse(QRectF(x+(62 if self.skin.stacked else 0)+i*13, middle-3, 6, 6))
        p.end()
