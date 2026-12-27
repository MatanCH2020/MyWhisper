"""Explicit, local browser integration. No network listener or background page scraping."""
import json
import os
from pathlib import Path
import secrets
import time

from PySide6.QtNetwork import QLocalSocket
from live_field import SecureInput, Snapshot, index, utf16


def host_directory():
    return Path(os.environ["LOCALAPPDATA"]) / "MatanDigital" / "MyWhisper" / "Browser"


def pipe_name():
    return (host_directory() / "channel").read_text("ascii").strip()


class BrowserField:
    single_line = True

    def __init__(self, name=None):
        self.socket = QLocalSocket()
        self.socket.connectToServer(name or pipe_name())
        if not self.socket.waitForConnected(80):
            raise OSError("browser not paired")
        self.session = secrets.token_hex(16)
        self.insert_only = False
        self._ask("open")

    def _ask(self, op, **data):
        payload = json.dumps(dict(op=op, session=self.session, **data),
                             ensure_ascii=False).encode() + b"\n"
        if self.socket.write(payload) != len(payload):
            raise OSError("browser disconnected")
        self.socket.flush()
        deadline = time.monotonic() + .18
        while not self.socket.canReadLine():
            left = int((deadline-time.monotonic())*1000)
            if left <= 0 or not self.socket.waitForReadyRead(left):
                self.socket.abort()
                raise TimeoutError("browser inactive")
        reply = json.loads(bytes(self.socket.readLine()))
        if op == "open" and isinstance(reply, dict) and reply.get("protected") is True:
            self.socket.abort()
            raise SecureInput
        if not isinstance(reply, dict) or not isinstance(reply.get("text"), str):
            raise ValueError("unsupported or changed browser field")
        if op == "open":
            from live_privacy import STYLES
            style = reply.get("profile")
            self.profile = style if isinstance(style, str) and style in STYLES else "neutral"
        self.insert_only = reply.get("insertOnly") is True
        text = reply["text"]
        return Snapshot(text, index(text, reply["start"]), index(text, reply["end"]))

    def snapshot(self):
        return self._ask("read")

    def replace(self, expected, start, end, value):
        self._ask("replace", start=utf16(expected.text[:start]), end=utf16(expected.text[:end]),
                  value=value, expected=dict(text=expected.text,
                                             start=utf16(expected.text[:expected.start]),
                                             end=utf16(expected.text[:expected.end])))

    def close(self):
        if self.socket.state() == QLocalSocket.ConnectedState:
            self.socket.write(json.dumps(dict(op="close", session=self.session)).encode()+b"\n")
            self.socket.flush()
            self.socket.disconnectFromServer()
