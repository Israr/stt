#!/usr/bin/env python3
"""Test client for a Parakeet container (OpenAI-compatible /v1/audio/transcriptions).

Usage:
  uv run stt.py --health
  uv run stt.py models
  uv run stt.py file path/to/audio.wav
  uv run stt.py mic              # press Enter to start/stop recording
  uv run stt.py mic --seconds 5  # fixed-length recording
  uv run stt.py ptt              # hold Control+Shift+Space to record on macOS
  uv run stt.py live             # transcribes each utterance after a pause
  uv run stt.py live-rt          # updates the transcript while you speak
"""
import argparse
import io
import sys
import time
import wave

import requests

DEFAULT_URL = "http://192.168.4.24:5092"
DEFAULT_MODEL = "parakeet-tdt-0.6b"
RATE = 16000


def transcribe(url, model, name, data, content_type, timeout=120):
    t0 = time.time()
    r = requests.post(
        f"{url}/v1/audio/transcriptions",
        files={"file": (name, data, content_type)},
        data={"model": model, "response_format": "json"},
        timeout=timeout,
    )
    r.raise_for_status()
    return r.json().get("text", ""), time.time() - t0


def pcm_to_wav(pcm_int16_bytes):
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(pcm_int16_bytes)
    return buf.getvalue()


def cmd_health(a):
    print("health:", requests.get(f"{a.url}/health", timeout=5).text)
    print("models:", requests.get(f"{a.url}/v1/models", timeout=5).text)


def cmd_models(a):
    r = requests.get(f"{a.url}/v1/models", timeout=5)
    r.raise_for_status()
    for m in r.json().get("data", []):
        loaded = "loaded" if m.get("loaded") else "not loaded"
        print(f"{m['id']}\t{m.get('owned_by', '')}\t{loaded}")


def cmd_file(a):
    import mimetypes
    import os

    ctype = mimetypes.guess_type(a.path)[0] or "application/octet-stream"
    with open(a.path, "rb") as f:
        data = f.read()
    text, dt = transcribe(a.url, a.model, os.path.basename(a.path), data, ctype)
    print(text)
    print(f"[{dt:.2f}s]", file=sys.stderr)


def _sd():
    try:
        import numpy as np
        import sounddevice as sd
    except ImportError:
        sys.exit("Microphone modes require sounddevice and numpy. Run the client with uv run stt.py.")
    return np, sd


def cmd_mic(a):
    np, sd = _sd()
    if a.seconds:
        print(f"Recording {a.seconds}s... speak now")
        audio = sd.rec(int(a.seconds * RATE), samplerate=RATE, channels=1, dtype="int16")
        sd.wait()
    else:
        chunks = []
        stream = sd.InputStream(samplerate=RATE, channels=1, dtype="int16",
                                callback=lambda d, f, t, s: chunks.append(d.copy()))
        input("Press Enter to start recording...")
        with stream:
            input("Recording... press Enter to stop.")
        if not chunks:
            sys.exit("no audio captured")
        audio = np.concatenate(chunks)
    text, dt = transcribe(a.url, a.model, "mic.wav", pcm_to_wav(audio.tobytes()), "audio/wav")
    print(text)
    print(f"[{len(audio)/RATE:.1f}s audio, {dt:.2f}s latency]", file=sys.stderr)


def cmd_ptt(a):
    if sys.platform != "darwin":
        sys.exit("ptt requires macOS")

    import queue
    import subprocess
    import threading

    from macos_ptt import GlobalHotkey, HOTKEY, PasteTarget

    _, sd = _sd()
    results = queue.Queue()

    def upload(audio, target):
        try:
            text, latency = transcribe(a.url, a.model, "ptt.wav", pcm_to_wav(audio), "audio/wav")
            results.put((text.strip(), latency, target, None))
        except Exception as exc:
            results.put(("", 0, target, exc))

    def report(text, latency, target, error):
        if error is not None:
            print(f"[transcribe error: {error}]", file=sys.stderr)
            return
        if not text:
            print("No speech transcribed.", file=sys.stderr)
            return
        print(text, flush=True)
        print(f"[{latency:.2f}s latency]", file=sys.stderr)
        if paste is not None:
            try:
                if not paste.copy_and_paste(text, target):
                    print("Transcript copied. Press Command+V to paste it.", file=sys.stderr)
            except (OSError, subprocess.SubprocessError) as exc:
                print(f"[clipboard error: {exc}]", file=sys.stderr)

    stream = None
    hotkey = None
    held = False
    uploading = False
    chunks = []
    target = None
    try:
        paste = PasteTarget() if a.paste else None
        hotkey = GlobalHotkey()
        if paste is not None and not paste.has_permission():
            print("Enable Accessibility for your terminal or Python in System Settings "
                  "→ Privacy & Security to auto-paste. Transcripts will be copied meanwhile.",
                  file=sys.stderr)
        print(f"Hold {HOTKEY} to record. Release to transcribe. Ctrl+C to quit.", file=sys.stderr)

        while True:
            if uploading:
                try:
                    result = results.get_nowait()
                except queue.Empty:
                    pass
                else:
                    uploading = False
                    report(*result)

            pressed = hotkey.poll()
            if pressed is None or pressed == held:
                continue
            held = pressed
            if held:
                if uploading:
                    continue
                target = paste.front_pid() if paste is not None else None
                chunks.clear()
                try:
                    stream = sd.RawInputStream(
                        samplerate=RATE, channels=1, dtype="int16",
                        callback=lambda data, frames, time_info, status: chunks.append(bytes(data)),
                    )
                    stream.start()
                except sd.PortAudioError as exc:
                    if stream is not None:
                        stream.close()
                        stream = None
                    print(f"[recording error: {exc}]", file=sys.stderr)
                else:
                    print("Recording…", file=sys.stderr)
            elif stream is not None:
                stream.close()
                stream = None
                if chunks:
                    audio = b"".join(chunks)
                    chunks.clear()
                    uploading = True
                    print("Transcribing…", file=sys.stderr)
                    threading.Thread(target=upload, args=(audio, target), daemon=True).start()
                else:
                    print("No audio captured.", file=sys.stderr)
    except KeyboardInterrupt:
        pass
    except (OSError, RuntimeError) as exc:
        sys.exit(f"ptt: {exc}")
    finally:
        if stream is not None:
            stream.close()
        if hotkey is not None:
            hotkey.close()


def _segments(a):
    """Mic capture + energy-based utterance segmentation, as a generator of events:
      ("start", None)   speech began
      ("block", utt)    new audio; utt is the list of int16 blocks so far (do not mutate)
      ("end", utt|None) utterance finished (None if it had too little speech)

    - the audio callback feeds a queue, so capture never blocks on the network
    - noise floor is calibrated at startup (unless --threshold is given)
    - 300 ms pre-roll keeps the quiet start of the first word; --max-seconds forces a flush
    """
    import collections
    import queue

    np, sd = _sd()
    block = int(RATE * 0.03)  # 30 ms
    bsec = block / RATE
    audio_q = queue.Queue()

    def cb(data, frames, t, status):
        if status:
            print(f"[audio status: {status}]", file=sys.stderr)
        audio_q.put(data[:, 0].copy())

    def rms(x):
        return float(np.sqrt(np.mean(x.astype(np.float32) ** 2)))

    preroll = collections.deque(maxlen=int(0.3 / bsec))
    utt, speech, silence, speaking = [], 0.0, 0.0, False
    with sd.InputStream(samplerate=RATE, channels=1, dtype="int16", blocksize=block, callback=cb):
        if a.threshold:
            thr = a.threshold
        else:
            print("Calibrating noise floor (stay quiet for 1s)...", file=sys.stderr)
            levels = [rms(audio_q.get()) for _ in range(int(1.0 / bsec))]
            thr = max(150.0, float(np.percentile(levels, 90)) * 3)
        print(f"Listening (Ctrl+C to quit). threshold={thr:.0f}, pause={a.pause}s", file=sys.stderr)
        while True:
            data = audio_q.get()
            loud = rms(data) > thr
            if not speaking:
                preroll.append(data)
                if loud:
                    speaking, speech, silence = True, bsec, 0.0
                    utt = list(preroll)
                    preroll.clear()
                    yield "start", None
                    yield "block", utt
                continue
            utt.append(data)
            if loud:
                speech, silence = speech + bsec, 0.0
            else:
                silence += bsec
            if silence >= a.pause or len(utt) * bsec >= a.max_seconds:
                yield "end", (np.concatenate(utt) if speech >= a.min_speech else None)
                utt, speaking, speech, silence = [], False, 0.0, 0.0
            else:
                yield "block", utt


def cmd_live(a):
    """Transcribe each utterance after a pause; one printed line per utterance."""
    import queue
    import threading

    job_q = queue.Queue()

    def worker():
        while True:
            audio = job_q.get()
            if audio is None:
                return
            try:
                text, dt = transcribe(a.url, a.model, "live.wav", pcm_to_wav(audio.tobytes()), "audio/wav")
            except Exception as e:  # keep the session alive on server/network errors
                print(f"[transcribe error: {e}]", file=sys.stderr)
                continue
            if text.strip():
                print(f"> {text.strip()}   [{len(audio)/RATE:.1f}s audio, {dt:.2f}s]", flush=True)

    t = threading.Thread(target=worker, daemon=True)
    t.start()
    try:
        for ev, payload in _segments(a):
            if ev == "end" and payload is not None:
                job_q.put(payload)
    except KeyboardInterrupt:
        pass
    job_q.put(None)
    t.join(timeout=10)


def cmd_live_rt(a):
    """Realtime transcription: while you speak, the current line is re-transcribed every
    --interval seconds and rewritten in place; when you pause it is finalized."""
    import shutil
    import threading
    import time as _t

    np, _ = _sd()
    cond = threading.Condition()
    st = {"partial": None, "finals": [], "ended": 0, "stop": False}  # partial=(id, audio)

    def show(text, final):
        width = shutil.get_terminal_size((100, 20)).columns - 4
        if not final and len(text) > width:
            text = "…" + text[-(width - 1):]
        sys.stdout.write("\r\033[K" + text + ("\n" if final and text else ""))
        sys.stdout.flush()

    def run(audio):
        try:
            return transcribe(a.url, a.model, "live.wav", pcm_to_wav(audio.tobytes()), "audio/wav")[0].strip()
        except Exception as e:
            print(f"\n[transcribe error: {e}]", file=sys.stderr)
            return None

    def worker():
        while True:
            with cond:
                while not (st["finals"] or st["partial"] or st["stop"]):
                    cond.wait()
                if st["finals"]:
                    kind, (uid, audio) = "final", st["finals"].pop(0)
                elif st["partial"]:
                    kind, (uid, audio) = "partial", st["partial"]
                    st["partial"] = None
                else:
                    return
            if audio is None:  # utterance discarded (too little speech): clear its partial line
                show("", True)
                continue
            text = run(audio)
            if text is None:
                continue
            if kind == "final":
                show(text, True)
            else:
                with cond:
                    stale = uid <= st["ended"]
                if not stale:
                    show(text, False)

    t = threading.Thread(target=worker, daemon=True)
    t.start()
    uid, last = 0, 0.0
    try:
        for ev, payload in _segments(a):
            with cond:
                if ev == "start":
                    uid += 1
                    last = _t.time()
                elif ev == "block":
                    if _t.time() - last >= a.interval and st["partial"] is None:
                        audio = np.concatenate(payload)
                        if len(audio) / RATE >= 0.3:
                            st["partial"] = (uid, audio)
                            last = _t.time()
                            cond.notify()
                else:  # end
                    st["ended"] = uid
                    st["partial"] = None
                    st["finals"].append((uid, payload))
                    cond.notify()
    except KeyboardInterrupt:
        pass
    with cond:
        st["stop"] = True
        cond.notify()
    t.join(timeout=10)
    print()


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--url", default=DEFAULT_URL)
    p.add_argument("--model", default=DEFAULT_MODEL)
    p.add_argument("--health", action="store_true", help="check server and list models")
    sub = p.add_subparsers(dest="cmd")
    sub.add_parser("models", help="list models available on the server")
    f = sub.add_parser("file"); f.add_argument("path")
    m = sub.add_parser("mic"); m.add_argument("--seconds", type=float)
    ptt = sub.add_parser("ptt", help="hold Control+Shift+Space to record on macOS")
    ptt.add_argument("--paste", action="store_true", help="paste if the recording app is still active")
    live_args = argparse.ArgumentParser(add_help=False)
    live_args.add_argument("--threshold", type=float, default=0, help="RMS speech threshold (int16 scale); 0 = auto-calibrate")
    live_args.add_argument("--pause", type=float, default=0.8, help="silence seconds that ends an utterance")
    live_args.add_argument("--min-speech", type=float, default=0.25, help="ignore bursts with less speech than this (s)")
    live_args.add_argument("--max-seconds", type=float, default=15, help="force a flush after this long")
    sub.add_parser("live", parents=[live_args], help="one transcript per utterance")
    rt = sub.add_parser("live-rt", parents=[live_args], help="realtime: line updates while you speak")
    rt.add_argument("--interval", type=float, default=0.7, help="seconds between partial updates")
    a = p.parse_args()

    if a.health:
        return cmd_health(a)
    {"models": cmd_models, "file": cmd_file, "mic": cmd_mic, "ptt": cmd_ptt, "live": cmd_live, "live-rt": cmd_live_rt}.get(a.cmd, lambda _: p.print_help())(a)


if __name__ == "__main__":
    main()
