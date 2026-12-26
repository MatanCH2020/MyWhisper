"""Non-activating Hebrew dictation preview and final recovery controls."""
import sys

from PySide6.QtCore import QPoint, Qt, Signal
from PySide6.QtGui import QCursor
from PySide6.QtWidgets import (QApplication, QFrame, QHBoxLayout, QLabel,
                               QPushButton, QVBoxLayout, QWidget)
import theme


class LivePanel(QWidget):
    action = Signal(str)

    def __init__(self, copy):
        super().__init__(None, Qt.FramelessWindowHint | Qt.Tool | Qt.WindowStaysOnTopHint
                         | Qt.WindowDoesNotAcceptFocus)
        self.copy = copy
        self.setWindowTitle("MyWhisper — תמלול חי")
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setLayoutDirection(Qt.RightToLeft)
        box = QVBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 0)
        card = QFrame()
        card.setObjectName("liveCard")
        box.addWidget(card)
        body = QVBoxLayout(card)
        body.setContentsMargins(18, 14, 18, 14)
        body.setSpacing(10)
        self.title = QLabel()
        self.title.setObjectName("liveTitle")
        self.preview = QLabel()
        self.preview.setObjectName("liveText")
        for label in (self.title, self.preview):
            label.setTextFormat(Qt.PlainText)
            label.setAlignment(Qt.AlignRight | Qt.AlignAbsolute | Qt.AlignVCenter)
            label.setWordWrap(True)
            body.addWidget(label)
        self.buttons = {}
        row = QHBoxLayout()
        row.setSpacing(6)
        body.addLayout(row)
        for key, caption in [("rest", "העתק המשך"), ("all", "העתק הכול"), ("close", "סגור"),
                             ("resume", "הכנס את ההמשך"), ("confirm", "אישור ושליחה"),
                             ("decline", "להישאר מקומי")]:
            btn = QPushButton(caption)
            btn.setFocusPolicy(Qt.NoFocus)
            btn.setCursor(Qt.PointingHandCursor)
            if key in ("rest", "resume", "confirm"):
                btn.setProperty("variant", "primary")
            btn.clicked.connect(lambda checked=False, k=key: self._click(k))
            self.buttons[key] = btn
            row.addWidget(btn)
        self.setStyleSheet(theme.build_qss(theme.DARK) + """
            QFrame#liveCard {background:#1C1F29; border:1px solid #444959; border-radius:16px;}
            QLabel#liveTitle {color:#90E6CE; font-size:13px; font-weight:600;}
            QLabel#liveText {color:#F7F8FC; font-size:17px;}
            QPushButton {padding:6px 10px;}
        """)
        self.reset()

    def reset(self):
        self.hide()
        self.last_display = None
        self.anchor = None
        self.values = {}
        self.preview.clear()
        self.title.clear()

    def nativeEvent(self, event_type, message):
        if sys.platform == "win32":
            from ctypes import wintypes
            if wintypes.MSG.from_address(int(message)).message == 0x0021:
                return True, 3
        return super().nativeEvent(event_type, message)

    def show_text(self, title, text, actions=()):
        state = (title, text[-191:], actions)
        if self.isVisible() and self.last_display == state:
            return
        self.last_display = state
        if self.anchor is None:
            self.anchor = QCursor.pos()
        screen = QApplication.screenAt(self.anchor) or QApplication.primaryScreen()
        area = screen.availableGeometry()
        self.setFixedWidth(min(404, area.width()))
        self.title.setText(title)
        self.setAccessibleName(title)
        tail = text.strip()[-190:]
        lines = tail.splitlines()
        self.preview.setText(("… " if len(text) > len(tail) or len(lines) > 4 else "")
                             + "\n".join(lines[-4:]))
        for key, btn in self.buttons.items():
            btn.setVisible(key in actions)
        self.adjustSize()
        x = self.anchor.x() - self.width() + 24
        y = self.anchor.y() + 28
        if y+self.height() > area.bottom():
            y = self.anchor.y() - self.height() - 24
        self.move(QPoint(max(area.left(), min(x, area.right()+1-self.width())),
                         max(area.top(), min(y, area.bottom()+1-self.height()))))
        self.show()

    def recovery(self, full, rest, uncertain=False):
        self.values = {"all": full}
        if rest and rest != full and not uncertain:
            self.values["rest"] = rest
        self.show_text("בדוק מה כבר נכתב לפני ההעתקה" if uncertain else "התמלול מוכן להעתקה",
                       full if uncertain else rest or full, (*self.values, "close"))

    def _click(self, key):
        if key == "close":
            self.reset()
        elif key in self.values:
            ok = self.copy(self.values[key])
            self.title.setText("הטקסט הועתק" if ok is not False else "ההעתקה נכשלה, נסה שוב")
        else:
            self.action.emit(key)
