"""Isolated recorder -> local ASR -> Qt -> actual browser field, called by check_browser_live.cjs."""
from difflib import SequenceMatcher
import json
import os
import re
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
from PySide6.QtWidgets import QApplication
from config import DEFAULTS
from recorder import Recorder
from live_session import LiveSession
from live_panel import LivePanel
from browser_live import BrowserField
from transcriber import Transcriber
from faster_whisper.audio import decode_audio
from faster_whisper.vad import get_speech_timestamps, VadOptions


def words(text):
    return re.findall(r"\w+", text.casefold())


def trial(qt, model, path, bulk):
    samples = decode_audio(str(path))
    onset = get_speech_timestamps(samples, VadOptions(speech_pad_ms=0))[0]["start"] / 16000
    expected = model.transcribe(samples)
    assert expected
    # Approximate alignment with the same model, not human annotations.
    segments, _ = model.model.transcribe(samples, language="he", word_timestamps=True,
                                         condition_on_previous_text=False, beam_size=1)
    timed = [(token, w.end) for s in segments for w in s.words for token in words(w.word)]
    mic = Recorder()
    mic.recording, mic._capture_rate, mic._stream = True, 16000, Mock()
    app = SimpleNamespace(recorder=mic, config=dict(DEFAULTS, bidi_isolate=False, clipboard_history=False),
                          transcriber=model, ui=Mock(), _finish_transcription=Mock(),
                          _dictation_notice=Mock(), cancel_recording=Mock())
    panel = LivePanel(Mock())
    with (patch("live_session.history.add") as save,
          patch("live_session.corrections.apply", side_effect=lambda s: s),
          patch("live_session.corrections.english_terms", return_value=[]),
          patch("live_session.corrections.bias_terms", return_value="")):
        session = app._live = LiveSession(app, panel, SimpleNamespace(unchanged=lambda: True),
                                          target=BrowserField())
        assert not session.draft.detached
        began = time.monotonic()
        changes, last, first, revised = [], "", {}, 0
        offset = 0
        while session.active and time.monotonic()-began < len(samples)/16000+30:
            qt.processEvents()
            elapsed = time.monotonic()-began
            while offset < len(samples) and elapsed >= min(offset+800, len(samples))/16000:
                block = samples[offset:offset+800, None]
                mic._callback(block, len(block), None, None)
                offset += len(block)
            if mic.recording and offset == len(samples):
                save.assert_not_called()
                session.stop(mic.stop(raw=True), False)
            if session.draft.written != last:
                new = session.draft.written
                current = words(new)
                for old, _, n in SequenceMatcher(None, [t[0] for t in timed], current).get_matching_blocks():
                    for i in range(old, old+n):
                        first.setdefault(i, max(0, round(1000*(elapsed-timed[i][1]))))
                revised += len(words(last)) - sum(b.size for b in SequenceMatcher(None, words(last), current).get_matching_blocks())
                last = new
                changes.append(elapsed)
            time.sleep(.004)
        assert not session.active, "final not received"
        assert not session.draft.detached, f"detached after {len(changes)} updates, uncertain={session.draft.uncertain}"
        if not bulk:
            assert session.draft.written == expected, "final differs from reference"
        assert len(changes) > 1 and changes[0] < len(samples)/16000
        save.assert_called_once_with(last)
        app._finish_transcription.assert_called_once()
        print(json.dumps(dict(updates=len(changes), first_ms=round(1000*(changes[0]-onset)),
                              tail_ms=round(1000*(time.monotonic()-began-len(samples)/16000)),
                              revised=revised, same=last == expected, aligned=len(timed),
                              words_ms=list(first.values()))), flush=True)


def main():
    sandbox = Path(__file__).resolve().parents[1] / "test-artifacts"
    local = Path(os.environ["LOCALAPPDATA"]).resolve()
    if local.parent != sandbox or not local.name.startswith("browser-"):
        raise SystemExit("Use check_browser_live.cjs with its isolated temporary channel")
    qt = QApplication([])
    model = Transcriber(dict(DEFAULTS, device="cuda"))
    model.load()
    path = Path(sys.argv[1])
    paths = sorted(path.glob("*.wav"))[int(os.environ.get("MYWHISPER_CHECK_START", "0")):30] if path.is_dir() else [path]
    assert paths
    for i, wav in enumerate(paths):
        trial(qt, model, wav, path.is_dir())
        if i+1 < len(paths):
            # Only in the synthetic fixture opened by check_browser_live.cjs.
            field = BrowserField()
            snap = field.snapshot()
            assert snap.text.startswith("שלום ")
            field.replace(snap, 5, len(snap.text), "")
            assert field.snapshot().text == "שלום "
            field.close()


if __name__ == "__main__":
    main()
