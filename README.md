# Parakeet STT test client

A small Python client for testing a [Parakeet](https://github.com/achetronic/parakeet) speech-to-text server. It can transcribe audio files and microphone input, including global push-to-talk dictation on macOS.

The server exposes an OpenAI-compatible API (`POST /v1/audio/transcriptions`, `GET /v1/models`, `GET /health`).

## 1. Start the server (remote host)

On the machine that will run the model:

```bash
docker run -d \
  --name parakeet \
  --restart unless-stopped \
  -p 5092:5092 \
  ghcr.io/achetronic/parakeet:latest
```

Useful follow-ups:

```bash
docker logs -f parakeet     # watch logs
docker restart parakeet     # restart
docker stop parakeet && docker rm parakeet   # remove
```

Check it from your laptop (replace the IP with your host's):

```bash
curl http://192.168.4.24:5092/health      # {"status":"ok"}
curl http://192.168.4.24:5092/v1/models
```

## Optional: run Whisper instead

There is no official OpenAI Whisper image, but community images exist. [speaches](https://github.com/speaches-ai/speaches) (formerly `faster-whisper-server`) exposes the same OpenAI-compatible endpoint as Parakeet, so this client works with it unchanged. Image names, tags and model setup change over time, so check the project's docs before relying on this.

```bash
docker run -d \
  --name whisper \
  --restart unless-stopped \
  -p 8000:8000 \
  -v hf-cache:/home/ubuntu/.cache/huggingface/hub \
  ghcr.io/speaches-ai/speaches:latest-cpu
```

Then point the client at it, using a model name the server lists:

```bash
uv run stt.py --url http://192.168.4.24:8000 models
uv run stt.py --url http://192.168.4.24:8000 --model Systran/faster-whisper-small file audio.wav
```

The model may need to be downloaded on the server before first use (see the speaches docs).

Other images: `onerahmet/openai-whisper-asr-webservice` and `ghcr.io/ggml-org/whisper.cpp` use their own endpoints, so they are not compatible with this client without changes. `lscr.io/linuxserver/faster-whisper` speaks the Wyoming protocol (Home Assistant) and is not usable here.

## 2. Set up the client

The client uses Python 3.11 or newer. Install uv, then run `uv sync` from this directory to create the project environment and install the dependencies. `uv run` also sets up the environment automatically. [uv installation guide](https://docs.astral.sh/uv/getting-started/installation/)

```bash
uv sync
```

On macOS, allow microphone access when prompted on your first recording.

## 3. Usage

```bash
uv run stt.py --health              # server status + models
uv run stt.py models                # list models
uv run stt.py file audio.wav        # transcribe a file
uv run stt.py mic                   # Enter to start, Enter to stop
uv run stt.py mic --seconds 5       # fixed-length recording
uv run stt.py ptt                   # hold Control+Shift+Space on macOS
uv run stt.py live                  # one transcript per utterance
uv run stt.py live-rt               # realtime, line updates while you speak
```

Global options (put them before the command):

| Option | Default | Description |
| --- | --- | --- |
| `--url` | `http://192.168.4.24:5092` | Server base URL |
| `--model` | `parakeet-tdt-0.6b` | Model name (`whisper-1` is also listed by the server) |

To use a server on your Mac, run `uv run stt.py --url http://localhost:5092 file audio.wav`.

### Push-to-talk on macOS

Run one of these commands from a terminal in your macOS desktop session. Push-to-talk uses the same dependencies as the other microphone modes.

```bash
uv run stt.py ptt          # print the transcript in the terminal
uv run stt.py ptt --paste  # print the transcript and paste it into the active app
```

1. Leave the command running and place the cursor where you want the text.
2. Hold **Control + Shift + Space** while speaking. Allow Microphone access if macOS prompts you.
3. Release **Space** to send the recording to the server. Wait for the transcript before starting another recording.

With `--paste`, the transcript replaces the contents of your clipboard. Automatic paste requires **Accessibility** access for your terminal or Python under **System Settings → Privacy & Security → Accessibility**. If the app where you started recording is no longer active when the transcript arrives, or if Accessibility access is unavailable, press **Command + V** to paste it manually.

Return to the terminal and press **Control + C** to quit.

### Live modes

`live` and `live-rt` share the same microphone capture and speech detection. Stop either with Ctrl+C.

| Option | Default | Description |
| --- | --- | --- |
| `--threshold` | `0` (auto) | RMS level that counts as speech. Auto mode measures the noise floor for 1s at startup, so stay quiet then. |
| `--pause` | `0.8` | Seconds of silence that end an utterance. Raise it if sentences get split mid-thought. |
| `--min-speech` | `0.25` | Ignore bursts with less speech than this (clicks, coughs). |
| `--max-seconds` | `15` | Force a flush if you talk this long without pausing. |
| `--interval` | `0.7` | `live-rt` only: seconds between partial updates. |

- **`live`** prints one line per finished utterance, with audio duration and latency.
- **`live-rt`** re-transcribes the utterance in progress every `--interval` seconds and rewrites the current line in place. When you pause, the line is finalised. Early words can change as more audio arrives, because the server only has a batch endpoint and each update re-decodes everything said so far.

## Troubleshooting

- **Connection refused / timeout:** check that the container is running (`docker ps`), that port 5092 is open on the host firewall, and that the IP is correct.
- **Live mode never triggers, or triggers on noise:** set `--threshold` manually (try values between 150 and 1500).
- **Nothing recorded on macOS:** grant microphone access to your terminal in System Settings → Privacy & Security → Microphone.
- **Push-to-talk shortcut is already registered:** quit the other app using **Control + Shift + Space**, then restart `ptt`.
