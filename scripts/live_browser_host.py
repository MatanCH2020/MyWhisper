"""Native Messaging host for one explicitly paired browser document (Windows)."""
import json
from pathlib import Path
import struct
import sys
import threading

from PySide6.QtCore import QCoreApplication
from PySide6.QtNetwork import QLocalServer

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
from browser_live import pipe_name


def run():
    app = QCoreApplication([])
    server = QLocalServer()
    server.setSocketOptions(QLocalServer.UserAccessOption)
    if not server.listen(pipe_name()):
        return 1
    stop = threading.Event()

    def receive():
        while not stop.is_set():
            raw = sys.stdin.buffer.read(4)
            if len(raw) != 4:
                break
            size, = struct.unpack("<I", raw)
            if size > 512000:
                break
            data = sys.stdin.buffer.read(size)
            if len(data) != size:
                break
            incoming.put(data)
        stop.set()
        incoming.put(None)

    import queue
    incoming = queue.Queue()
    threading.Thread(target=receive, daemon=True).start()
    while not stop.is_set():
        if not server.waitForNewConnection(500)[0]:
            continue
        client = server.nextPendingConnection()
        client.setReadBufferSize(512000)
        while not stop.is_set():
            if not client.canReadLine() and not client.waitForReadyRead(1000):
                if client.state() != client.LocalSocketState.ConnectedState:
                    break
                continue
            if not client.canReadLine():
                continue
            data = bytes(client.readLine()).strip()
            sys.stdout.buffer.write(struct.pack("<I", len(data)) + data)
            sys.stdout.buffer.flush()
            try:
                reply = incoming.get(timeout=2)
            except queue.Empty:
                return 1
            if reply is None:
                return 0
            client.write(json.dumps(json.loads(reply), ensure_ascii=False).encode() + b"\n")
            client.flush()
        client.close()
        client.deleteLater()
        app.processEvents()
    return 0


if __name__ == "__main__":
    raise SystemExit(run())
