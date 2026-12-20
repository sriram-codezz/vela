# Vela: revised plan (after grill-me)

Vela is a public, free, offline-first voice assistant for **Windows (main target) and Linux**. It understands mixed Tamil and English and always replies in English. Your laptop is the minimum spec it must run on: Linux Mint 22.3 Cinnamon on X11, 7 GB RAM, AMD Mendocino CPU with 8 threads, no NVIDIA GPU.

## Decisions

| # | Topic | Decision |
|---|---|---|
| 1 | How you speak | English and Tanglish (mixed Tamil + English, e.g. "Chrome open pannu"); pure formal Tamil dropped from v1 after Phase 1 |
| 2 | Speech to text | **Run both recognisers (Tamil IndicConformer int8 + English Whisper-base.en int8) in parallel on every sentence after DC removal + 120 Hz high-pass filtering.** Locked in after Phase 1 benchmark (559 MB full active stack, 0.48 s parallel dual-STT). **Whisper language detection is dropped.** |
| 3 | Reply language | **Always English.** The Tamil voice is dropped; only Piper `en_US-lessac` is used |
| 4–5 | AI model | Full-quality local model (llama3.2:3b or similar). It loads only when needed and unloads after 5 minutes idle |
| 6 | Not slowing other apps | Apps are never frozen. While Vela is active it gets top CPU priority (Linux cgroup weight, Windows priority class). Music and video pause or get quieter while it listens, then resume. When idle, only the wake word and silence detector stay loaded |
| 7 | Languages | Tamil and English in v1. **Each language is a plugin folder** (recogniser, aliases, rule phrases) so others can add Hindi, Telugu, etc. |
| 8 | License | Our code is MIT or Apache-2.0. Models are downloaded by the installer, not stored in the repo. We will train our own wake word so the whole project is safe for commercial use (`hey_jarvis` is CC BY-NC-SA, so it is temporary) |
| 9–11 | Owner voice | At setup, the owner reads about 10 sentences to create a **voiceprint** (ECAPA or WeSpeaker model). Other people can only use safe actions. **Risky actions need a spoken "yes", and that "yes" must match the owner's voice, otherwise it is rejected.** AI-written shell commands are off by default, owner-only, shown on screen first, then need a confirmed "yes" |
| 10 | Whistle | An optional second way to wake Vela. **Moved to v1.1** |
| 12–13 | Interface | **Two programs:** a small background service (audio, models, actions) and a separate **PySide6 (Qt) app** that talks to it over a local socket. Closing the app saves its RAM, and a crash in the app doesn't stop voice control. The service starts at login (systemd user service on Linux, Task Scheduler on Windows) |
| 14 | Platforms | **Windows comes first.** Linux support targets X11 desktops; Wayland is best effort |
| 15 | Model runtime | **No PyTorch or NeMo when running.** All models run through ONNX (sherpa-onnx or onnxruntime), which works the same on Windows and Linux and is much lighter |
| 16 | Test setup | **Two real computers working in parallel:** this Linux laptop and a separate Windows PC. They share one GitHub repo (`sriram-codezz/vela`), and GitHub Actions runs the tests on Windows and Linux for every pull request. The Windows virtual machine is **no longer needed** |
| 17 | Name | **Vela.** The wake word stays "Hey Jarvis" until we train "Hey Vela" (v1.1) |
| 18 | Online | Weather from Open-Meteo, which needs no key. Search and YouTube requests open the browser. Cloud AI is optional and works with any OpenAI-compatible service (Gemini, Groq, OpenRouter). Keys are stored in the system keyring, never in `config.toml` |
| 19 | Local AI runtime | Setup should be as simple as normal software. **Vela starts and stops a prebuilt llama.cpp `llama-server` itself.** It uses Ollama only if Ollama is already installed. Local AI and cloud AI share one OpenAI-compatible client |
| 20 | Installers | A **small installer** (about 150 MB) with a first-run setup that downloads models, plus a separate **"offline full"** installer (about 2.5 GB). Windows gets an Inno Setup .exe; Linux gets an AppImage and a .deb |
| 21–22 | Privacy and memory | **No audio or transcripts are saved.** Vela keeps one small encrypted owner profile, written to **only when the owner says "remember that…"**. You can view, edit and delete it in the Qt app. Follow-up memory lasts only for the current session |
| 24 | Budgets (checked automatically) | Idle: ≤150 MB RAM and ≤3% of one CPU core. Active speech: ≤800 MB extra, freed after 3 idle minutes. Local AI won't load if less than 2.5 GB RAM is free; Vela then uses the cloud or says "not enough memory". Simple commands act within 2 s after you stop talking. At least 8 of 10 commands are understood correctly |

## Updated flow

```mermaid
flowchart TD
  MIC[Microphone] --> WW["Wake word (always loaded)"]
  WW --> LOAD["Load speech models in parallel<br/>while recording until silence"]
  LOAD --> STT["Tamil + English recognisers<br/>run on every sentence"]
  STT --> SPK["Owner voiceprint check"]
  SPK --> R{Router}
  R -->|stop / cancel| X[Stop]
  R -->|matches a rule in either transcript| SK[Skill]
  R -->|no match| LLM["AI model: local llama-server / Ollama / cloud"]
  LLM --> SK
  SK --> SAFE{Risky?}
  SAFE -->|safe| ACT[Run action]
  SAFE -->|risky| CONF["Spoken yes that matches owner voice"]
  CONF -->|match| ACT
  CONF -->|no match, silence, unclear| X
  ACT --> TTS["English reply (Piper) + Qt app"]
```

## Working on two computers

```mermaid
flowchart LR
  L["Linux laptop<br/>shared code + linux.py<br/>live mic tests on Linux"] -->|branch linux/*| GH[("GitHub: sriram-codezz/vela")]
  W["Windows PC<br/>windows.py + installer<br/>live mic tests on Windows"] -->|branch win/*| GH
  GH --> CI["GitHub Actions<br/>tests on Windows + Linux"]
  CI -->|both pass| MAIN[main]
```

- **Linux laptop:** shared code (audio, speech, brain, safety, Qt app), `platform/linux.py`, the AppImage and .deb.
- **Windows PC:** `platform/windows.py`, the Windows service and autostart, the Inno Setup installer, and live microphone tests on Windows.
- **The connection between them:** `platform/base.py` is one interface that both system files implement. It's written in phase 0, and changing it needs a pull request that touches both sides.
- **Rule:** nothing gets merged into `main` unless the tests pass on both Windows and Linux.

## Phases (v1.0)

| Phase | Work | Done when |
|---|---|---|
| 0 | Repo, CI (Windows and Linux), project skeleton, `platform/base.py` interface, development setup on both computers | CI passes on both; the microphone records on both computers |
| 1 | Benchmark: you record about 30 Tamil, English and mixed sentences; compare models and measure RAM and CPU | ≥8/10 commands understood and budgets met on your laptop |
| 2 | Background service and voice loop | It repeats back what you said |
| 3 | Commands, safety levels, owner voiceprint | The command table works; risky actions reject voices that aren't the owner's |
| 4 | Qt app and first-run setup | A new user can go from install to a working wake word |
| 5 | AI model, online commands, "remember that…" memory | Free-form requests work; problems when offline are explained out loud |
| 6 | Windows actions completed in parallel from phase 3 onward | All Windows skills pass with a live microphone on the Windows PC |
| 7 | Installers (small and offline full) | One-click install on Windows and Linux |

**v1.1:** whistle wake-up, custom "Hey Vela" wake word, full Wayland support.

## Risks still open

> [!WARNING]
> - **Running both recognisers on every sentence** roughly doubles speech-to-text CPU time. Phase 1 must show this fits the 2 s target on your CPU.
> - **Loading speech models after the wake word** may add delay the first time after an idle period. Phase 1 will measure it; if it's too slow, keep them loaded longer.
> - **The voiceprint can be fooled by a recording** and may sometimes reject you, for example when you have a cold. Strict rejection was your choice.
> - **Changes to the shared `platform/base.py` interface** must stay in sync on both computers, or one side breaks.
