"""Synthetic dictation delivery test; native input requires a disposable Windows guest."""
import argparse
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
MARKER = Path(r"C:\MyWhisperGuestOnly\isolated.txt")
SAMPLE = "\u05ea\u05de\u05dc\u05d5\u05dc Windows 12:30"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--native-guest", action="store_true")
    opt = parser.parse_args()
    if opt.native_guest:
        if (sys.platform != "win32" or not MARKER.is_file()
                or MARKER.read_text(encoding="utf-8").strip() != "MYWHISPER_DISPOSABLE_GUEST"):
            parser.error("Native input requires the marker created inside an isolated Windows guest.")
        os.environ.pop("QT_QPA_PLATFORM", None)
    else:
        os.environ["QT_QPA_PLATFORM"] = "offscreen"
    sys.path.insert(0, str(ROOT / "app"))
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QLabel, QLineEdit, QVBoxLayout, QWidget

    app = QApplication([])
    window = QWidget()
    window.setWindowTitle("MyWhisper fictional delivery fixture")
    layout = QVBoxLayout(window)
    label = QLabel("Fictional conversation A")
    a, b = QLineEdit(), QLineEdit()
    for widget in (label, a, b):
        layout.addWidget(widget)
    window.show()
    app.processEvents()

    def select(field):
        field.setFocus()
        app.processEvents()
        if app.focusWidget() is not field:
            raise RuntimeError("Fixture could not focus its synthetic editor.")

    def set_context(name, field):
        label.setText("Fictional conversation " + name)
        select(field)

    select(a)
    set_context("B", b)
    assert a.window() is b.window() and a is not b
    set_context("B (reuses A editor)", a)
    assert app.focusWidget() is a and not a.text() and not b.text()
    if not opt.native_guest:
        print("PASS: offscreen fixtures; no native input, microphone, or clipboard access.")
        return 0

    from delivery import DestinationGuard, foreground_window
    from paste import paste_text

    window.activateWindow()
    QTest.qWait(350)
    hwnd = int(window.winId())
    if foreground_window() != hwnd:
        raise RuntimeError("Fixture is not foreground; no input dispatched.")

    def check(scenario, switch, expect_insert):
        set_context("A", a)
        a.clear()
        b.clear()
        guard = DestinationGuard().start()
        try:
            if not guard.unchanged():
                raise RuntimeError("Could not establish the real destination guard.")
            switch()
            QTest.qWait(100)
            sent = paste_text(
                SAMPLE, restore_clipboard=False,
                destination_check=lambda: foreground_window() == hwnd and guard.unchanged(),
            )
            QTest.qWait(120)
            passed = ((sent is True and a.text() == SAMPLE and not b.text())
                      if expect_insert else
                      (sent is False and not a.text() and not b.text()))
            print(f"{'PASS' if passed else 'FAIL'}: {scenario}")
            return passed
        finally:
            guard.close()

    if not check("unchanged A receives text", lambda: None, True):
        return 1
    results = [
        check("A to B with a separate editor must withhold",
              lambda: set_context("B", b), False),
        check("A to B reusing A's editor must withhold",
              lambda: set_context("B", a), False),
    ]
    return 0 if all(results) else 2


if __name__ == "__main__":
    raise SystemExit(main())
