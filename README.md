# Vela

An offline-first voice assistant for **Windows and Linux** that understands
**mixed Tamil and English** ("Chrome open pannu", "சத்தத்தை குறை") and replies in English.

> **Status: phase 0 (skeleton).** Nothing usable yet. See [docs/PLAN.md](docs/PLAN.md).

- Runs on modest laptops (7 GB RAM is the minimum spec) without slowing other apps.
- Speech never leaves your machine. Online features (weather, search) send only text.
- Risky actions (delete, shutdown) require a spoken "yes" from the owner's voice.

## Develop
```
python -m venv .venv
.venv/bin/pip install -e ".[dev,audio]"        # Windows: .venv\Scripts\pip install -e ".[dev,audio,windows]"
pytest -q -m "not live"
python -m vela doctor
```

### Linux UI setup
Install UI extras with `.venv/bin/pip install -e ".[ui]"`. On Linux X11, Qt 6's `xcb` plugin also requires `libxcb-cursor0`:
```
sudo apt install libxcb-cursor0
```

Contributors and AI agents: read [AGENTS.md](AGENTS.md) first.

## Licenses
Code: MIT. Models are downloaded separately and keep their own licenses
(listed in `docs/MODELS.md` once chosen). The temporary `hey_jarvis` wake word
model is CC BY-NC-SA (non-commercial) and will be replaced by our own.
