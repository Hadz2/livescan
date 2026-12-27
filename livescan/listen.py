"""Hears the LIVE through this PC's speakers and turns talking into text, all on this PC.

Runs as its own low-priority process (python -m livescan.listen) so it can't slow down reading bids.
Sound is held in memory only until it is read. Only the words are kept.
"""
import hashlib
import json
import os
import queue
import sys
import threading
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FOLDER = ROOT / "models" / "speech"
_ZIP = "https://huggingface.co/csukuangfj/sherpa-onnx-zipformer-gigaspeech-2023-12-12/resolve/d9287641a1f7c433205d323b44d196e7c6b50f68/"
FILES = {      # Apache-2.0 speech reader (k2-fsa, trained on GigaSpeech) and the MIT-licensed Silero voice detector
    "encoder.onnx": (_ZIP + "encoder-epoch-30-avg-1.int8.onnx", "d3eff4b1bd747bd781a47966795988539227d05638524b0313f26d3a166962d7"),
    "decoder.onnx": (_ZIP + "decoder-epoch-30-avg-1.onnx", "b30469881871c594cd230a790744aea45f6f38047293c3ce79711f134e9aed6b"),
    "joiner.onnx": (_ZIP + "joiner-epoch-30-avg-1.int8.onnx", "80160e45cca71dd52f6b0a6d3d12be18126f5308b2d4ba03f001300fea377c64"),
    "tokens.txt": (_ZIP + "tokens.txt", "0ef7d736bf4de3ef947292e4b119ef13f6808cd5f3aec225a843a7135ac1c2ce"),
    "voice.onnx": ("https://huggingface.co/csukuangfj/vad/resolve/fba88cd2e921609e7675c3aaf51e0b9b295da4bc/silero_vad.onnx",
                   "a35ebf52fd3ce5f1469b2a36158dba761bc47b973ea3382b3186ca15b1f5af28")}
RATE = 16000
BACKLOG = 40              # most sentences waiting to be read before the oldest is dropped


def ready():
    return all((FOLDER / f).exists() for f in FILES)


def download():
    """Fetch the speech reader once (77 MB) and check every file is exactly the expected one."""
    FOLDER.mkdir(parents=True, exist_ok=True)
    for name, (url, want) in FILES.items():
        out = FOLDER / name
        if out.exists():
            continue
        part, digest = out.with_suffix(".part"), hashlib.sha256()
        with urllib.request.urlopen(url, timeout=60) as r, part.open("wb") as f:
            while chunk := r.read(1 << 20):
                f.write(chunk)
                digest.update(chunk)
        if digest.hexdigest() != want:
            part.unlink()
            raise ValueError("the downloaded file was damaged")
        os.replace(part, out)


class Reader:
    def __init__(self, words=()):
        import sherpa_onnx as so
        f = lambda n: str(FOLDER / n)
        self.net = so.OfflineRecognizer.from_transducer(
            encoder=f("encoder.onnx"), decoder=f("decoder.onnx"), joiner=f("joiner.onnx"), tokens=f("tokens.txt"),
            num_threads=1, decoding_method="modified_beam_search", modeling_unit="bpe",
            bpe_vocab=str(Path(__file__).with_name("speech_words.vocab")), hotwords_score=2.0)
        clean = ("".join(c if "A" <= c <= "Z" else " " for c in w.upper()).split() for w in words)
        self.words = "/".join(dict.fromkeys(" ".join(w) for w in clean if w))

    def read(self, sound):
        s = self.net.create_stream(hotwords=self.words) if self.words else self.net.create_stream()
        s.accept_waveform(RATE, sound)
        self.net.decode_stream(s)
        return s.result.text.strip().lower()


def splitter():
    """Cuts sound into spoken sentences and drops everything without a voice."""
    import sherpa_onnx as so
    c = so.VadModelConfig()
    c.silero_vad.model = str(FOLDER / "voice.onnx")
    c.silero_vad.min_silence_duration = 0.35
    c.silero_vad.max_speech_duration = 12
    c.sample_rate = RATE
    return so.VoiceActivityDetector(c, buffer_size_in_seconds=60)


def speaker():
    import soundcard as sc
    s = sc.default_speaker()
    return s.id if sys.platform == "win32" else s.id + ".monitor"


def sounds():
    """Blocks of whatever the PC is playing, following the user from speakers to headphones."""
    import warnings
    import soundcard as sc
    warnings.simplefilter("ignore")
    while True:
        name = speaker()
        mic = sc.get_microphone(name, include_loopback=True)
        with mic.recorder(samplerate=RATE, blocksize=RATE // 10) as rec:
            checked = time.time()
            while True:
                yield rec.record(numframes=RATE // 5).mean(axis=1)
                if time.time() - checked > 5:
                    checked = time.time()
                    if speaker() != name:
                        break


def main():
    lock = threading.Lock()

    def tell(**what):
        with lock:
            sys.stdout.write(json.dumps(what) + "\n")
            sys.stdout.flush()

    stop, jobs = threading.Event(), queue.Queue()

    def orders():
        # LiveScan closing, even by a crash, closes this pipe, so this process can never be left behind.
        for line in sys.stdin:
            if line.strip() == "stop":
                stop.set()
        if not stop.is_set():
            os._exit(0)

    words = json.loads(sys.stdin.readline() or "[]")
    threading.Thread(target=orders, daemon=True).start()
    reader, cut = Reader(words), splitter()

    def read():
        while (job := jobs.get()) is not None:
            start, sound = job
            text = reader.read(sound)
            if text and text not in ("um", "uh", "oh", "mhm", "hmm"):
                tell(start=start, end=start + len(sound) / RATE, text=text)
    worker = threading.Thread(target=read, daemon=True)
    worker.start()

    import numpy as np
    fed, rest, loud, said = 0, np.zeros(0, np.float32), 0.0, 0.0

    def collect():
        while not cut.empty():
            s = cut.front
            start = time.time() - (fed - s.start) / RATE
            if jobs.qsize() >= BACKLOG:
                try:
                    jobs.get_nowait()
                    tell(dropped=1)
                except queue.Empty:
                    pass
            jobs.put((start, np.array(s.samples, np.float32)))
            cut.pop()

    fails = 0
    tell(state="listening")
    while not stop.is_set():
        try:
            for block in sounds():
                fails = 0
                block = block.astype(np.float32)
                loud = max(loud, float(np.abs(block).max()) if len(block) else 0.0)
                rest = np.concatenate((rest, block))
                while len(rest) >= 512:
                    cut.accept_waveform(rest[:512])
                    rest, fed = rest[512:], fed + 512
                    collect()
                if time.time() - said > 2:
                    tell(loud=round(loud, 4))
                    said, loud = time.time(), 0.0
                if stop.is_set():
                    break
        except Exception as e:                   # headphones unplugged, sound driver restarted
            fails += 1
            tell(problem=f"{type(e).__name__}: {e}"[:200])
            stop.wait(min(10, 2 * fails))
    cut.flush()
    collect()
    jobs.put(None)
    worker.join(20)
    os._exit(0)


if __name__ == "__main__":
    main()
