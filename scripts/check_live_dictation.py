"""Replay local FLEURS he_il WAVs at speech speed. No mic, app data or cloud."""
import argparse
import csv
import json
from pathlib import Path
import queue
import re
import sys
import time

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))
from config import DEFAULTS
from live_audio import AudioWorker, LiveDecoder
from transcriber import Transcriber
from faster_whisper.audio import decode_audio


def words(s):
    return re.findall(r"\w+", s.casefold())


def errors(ref, hyp):
    row = list(range(len(hyp) + 1))
    for i, x in enumerate(ref):
        nxt = [i + 1]
        for j, y in enumerate(hyp):
            nxt.append(min(row[j+1] + 1, nxt[j] + 1, row[j] + (x != y)))
        row = nxt
    return row[-1]


def replay(audio, decoder):
    updates = queue.SimpleQueue()
    worker = AudioWorker(decoder, lambda x: updates.put((time.monotonic(), x)))
    start = time.monotonic()
    for pos in range(0, len(audio), 1600):
        block = audio[pos:pos+1600]
        time.sleep(max(0, start + (pos+len(block))/16000 - time.monotonic()))
        worker.submit([block])
    worker.submit([], True)
    first, changes, segments, lag = None, 0, {}, []
    while True:
        timestamp, item = updates.get(timeout=180)
        if item is None:
            raise RuntimeError("Live decoder failed")
        if item.text and first is None:
            first = timestamp - start
        if item.text != segments.get(item.index, ""):
            changes += 1
            lag.append(timestamp - start - item.end/16000)
        segments[item.index] = item.text
        if item.final:
            break
    worker.thread.join()
    return item.reconciled or " ".join(segments.values()), first, changes, lag, timestamp - start - len(audio)/16000


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fixtures", type=Path)
    parser.add_argument("--long", action="store_true", help="Replay only a continuous ten minute stream")
    parser.add_argument("--count", type=int, default=30)
    parser.add_argument("--device", choices=["cpu", "cuda"], default="cuda")
    parser.add_argument("--interval", type=float, default=.32)
    parser.add_argument("--window", type=int, default=16)
    parser.add_argument("--threads", type=int, default=0)
    parser.add_argument("--model", default=DEFAULTS["model"])
    args = parser.parse_args()
    with (args.fixtures/"test.tsv").open(encoding="utf-8") as stream:
        refs = {row[1]: words(row[3]) for row in csv.reader(stream, delimiter="\t")}
    files = [p for p in sorted(args.fixtures.glob("*.wav")) if p.name in refs][:args.count]
    if not files:
        parser.error("No labelled FLEURS samples")
    model = Transcriber(dict(DEFAULTS, device=args.device, model=args.model, cpu_threads=args.threads))
    model.load()
    print(json.dumps(dict(device=model.device, window=args.window, interval=args.interval)), flush=True)
    if args.long:
        a = np.concatenate([decode_audio(str(f)) for f in files])
        limit = 600*16000
        stream = np.tile(a, 1 + limit//len(a))[:limit]
        decoder = LiveDecoder(model, 16000, interval=args.interval, window=args.window)
        _, first, changes, lag, tail = replay(stream, decoder)
        print(json.dumps(dict(minutes=10, first=first, updates=changes, tail=tail,
                              lag_per_quarter=[float(np.percentile(v,95)) for v in np.array_split(lag,4)])), flush=True)
        return
    from faster_whisper.vad import get_speech_timestamps, VadOptions
    for path in files:
        audio = decode_audio(str(path))
        ref = refs[path.name]
        before = time.monotonic()
        base = model.transcribe(audio)
        base_ms = round((time.monotonic() - before)*1000)
        decoder = LiveDecoder(model, 16000, interval=args.interval, window=args.window)
        live, first, updates, lag, tail = replay(audio, decoder)
        speech = get_speech_timestamps(audio, VadOptions(speech_pad_ms=0))
        onset = speech[0]["start"]/16000 if speech else 0
        print(json.dumps(dict(first_from_voice_ms=round((first-onset)*1000) if first else None,
            seconds=round(len(audio)/16000, 2), words=len(ref),
            base_errors=errors(ref, words(base)), live_errors=errors(ref, words(live)),
            base_ms=base_ms, first_ms=round(first*1000) if first else None, updates=updates,
            p95_processing_ms=round(np.percentile(lag, 95)*1000) if lag else None,
            tail_ms=round(tail*1000))), flush=True)


if __name__ == "__main__":
    main()
