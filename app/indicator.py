"""Opt-in recording status. Only fixed labels and the microphone level are displayed."""
import math
import sys
import time

from PySide6.QtCore import QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QCursor, QFont, QPainter
from PySide6.QtWidgets import QApplication, QWidget

import theme


def _target_screen():
    if sys.platform == "win32" and QApplication.platformName() == "windows":
        from fullscreen import foreground_monitor_origin
        origin = foreground_monitor_origin()
        for screen in QApplication.screens():
            if screen.geometry().topLeft().toTuple() == origin:
                return screen
    return QApplication.screenAt(QCursor.pos()) or QApplication.primaryScreen()


class RecordingIndicator(QWidget):
    RECORDING = {
        "recording": "מקליט",
        "clipboard": "מקליט ללוח",
        "detached": "מקליט להיסטוריה",
        "paused": "מקליט · ממתין לשדה",
        "deferred": "מקליט להוספה בסוף",
        "privacy": "מקליט · בודק פרטיות",
    }
    PROCESSING = {"transcribing": "מתמלל במחשב", "polishing": "עורך בענן"}
    RESULTS = {
        "done": "ההכתבה הסתיימה", "copied": "התמלול הועתק ללוח",
        "edited_history": "השכתוב נשמר בהיסטוריה",
        "remainder": "המשך ההכתבה הועתק ללוח", "history": "התמלול זמין בהיסטוריה",
        "cancelled": "ההקלטה בוטלה", "empty": "לא זוהה דיבור", "silent": "אין קול מהמיקרופון",
        "blocked": "ההכתבה נחסמה להגנת הפרטיות", "error": "התמלול לא הושלם",
        "microphone": "שגיאה בהקלטה · בדוק מיקרופון", "loading": "המודל נטען · נסה שוב בעוד רגע",
        "local": "נשאר הנוסח המקומי · ללא שכתוב",
        "save_error": "השמירה בהיסטוריה נכשלה",
    }

    def __init__(self, level_provider):
        super().__init__(None, Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint
                         | Qt.WindowDoesNotAcceptFocus | Qt.WindowTransparentForInput)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setFocusPolicy(Qt.NoFocus)
        self.setFixedSize(264, 42)
        self.setWindowTitle("MyWhisper")
        self._font_family = theme.pick_font()
        self._level_provider = level_provider
        self._level = self._started = 0
        self.state = "idle"
        self._meter = QTimer(self, interval=60)
        self._meter.timeout.connect(self._sample)
        self._timeout = QTimer(self, singleShot=True)
        self._timeout.timeout.connect(self.reset)
        self._busy = QTimer(self, singleShot=True)
        self._busy.timeout.connect(self._refresh)

    def reset(self):
        self._meter.stop()
        self._timeout.stop()
        self._busy.stop()
        self.state = "idle"
        self.hide()

    def show_status(self, state):
        if state == "idle":
            if not self._timeout.isActive():
                self.reset()
            return
        if state == "busy":
            if self.state in self.PROCESSING:
                self._busy.start(1100)
                self._refresh()
            return
        if state not in self.RECORDING and state not in self.PROCESSING and state not in self.RESULTS:
            return
        starting = state in self.RECORDING and self.state not in self.RECORDING
        self._busy.stop()
        self._timeout.stop()
        self.state = state
        if starting or not self.isVisible():
            area = _target_screen().availableGeometry()
            self.move(area.x() + (area.width() - self.width()) // 2, area.y() + 12)
        if starting:
            self._started = time.monotonic()
            self._level = 0
            self._meter.start()
        elif state not in self.RECORDING:
            self._meter.stop()
        if state in self.RESULTS:
            self._timeout.start(1250 if state in ("done", "cancelled") else 2600)
        self._refresh()
        self.show()

    def _refresh(self):
        label = (self.RECORDING.get(self.state) or self.PROCESSING.get(self.state)
                 or self.RESULTS.get(self.state, ""))
        self.setAccessibleName("עדיין " + label if self._busy.isActive() else label)
        self.update()

    def _sample(self):
        try:
            value = float(self._level_provider())
            self._level = min(1, max(0, value)) if math.isfinite(value) else 0
        except (TypeError, ValueError, RuntimeError):
            self._level = 0
        self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(QColor("#495465"))
        p.setBrush(QColor("#141B28"))
        p.drawRoundedRect(QRectF(1, 1, 262, 40), 20, 20)
        recording = self.state in self.RECORDING
        color = ("#FF6371" if recording else "#7BC4FF" if self.state in self.PROCESSING
                 else "#65E5B6" if self.state in ("done", "copied") else "#FFCA72")
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(color))
        p.drawEllipse(QRectF(238, 16, 10, 10))
        font = QFont(self._font_family)
        font.setBold(True)
        font.setPixelSize(15)
        p.setFont(font)
        p.setPen(QColor("#F5F8FF"))
        label = self.accessibleName()
        box = QRectF(98 if recording else 8, 0, 136 if recording else 224, 42)
        while p.fontMetrics().horizontalAdvance(label) > box.width() and font.pixelSize() > 11:
            font.setPixelSize(font.pixelSize() - 1)
            p.setFont(font)
        p.drawText(box, Qt.AlignCenter, label)
        if recording:
            elapsed = int(time.monotonic() - self._started)
            font.setPixelSize(13)
            p.setFont(font)
            p.drawText(QRectF(9, 0, 49, 42), Qt.AlignCenter,
                       f"{elapsed // 60:02d}:{elapsed % 60:02d}")
            p.setPen(Qt.NoPen)
            bars = round(self._level * 8)
            for i in range(8):
                p.setBrush(QColor("#65E5B6" if i < bars else "#465265"))
                height = 6 + i * 2
                p.drawRoundedRect(QRectF(60 + 5*i, 21 - height/2, 3, height), 1.5, 1.5)
        p.end()
