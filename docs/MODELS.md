# Vela ONNX Models

Vela never bundles model weights in Git and never uses PyTorch or NeMo at runtime.
All models are downloaded on demand by `scripts/download_models.py` (or the Phase 4
first-run wizard) and run via `sherpa-onnx` or `onnxruntime`.

| ID | Role | Size | Source | License | Commercial safe? |
|---|---|---:|---|---|---|
| `stt_ta` | Tamil STT (IndicConformer CTC int8) | ~198 MB | AI4Bharat via `parismitaglobalsolutions/indicconformer-sherpa-onnx` | MIT / Apache-2.0 | Yes |
| `stt_en` | English STT (NeMo FastConformer CTC int8) | ~175 MB | NVIDIA via `parismitaglobalsolutions/indicconformer-sherpa-onnx` | CC-BY-4.0 / Apache-2.0 | Yes |
| `vad` | End-of-speech (Silero VAD) | ~1 MB | Silero via `k2-fsa/sherpa-onnx` | MIT | Yes |
| `wake_hey_jarvis` | Temporary wake word (`hey_jarvis`) | ~4 MB | `dscripka/openWakeWord` v0.5.1 | CC BY-NC-SA 4.0 (wake) / Apache-2.0 (features) | **No** (replaced by custom `hey_vela` in v1.1) |
| `tts_en` | English reply voice (`en_US-lessac-medium`) | ~65 MB | Piper via `k2-fsa/sherpa-onnx` | MIT | Yes |
| `speaker` | Owner voiceprint (`wespeaker_en_voxceleb_resnet34_LM`) | ~26 MB | WeSpeaker via `k2-fsa/sherpa-onnx` | Apache-2.0 | Yes |

Total speech + wake + voiceprint download: **~469 MB**.

## Storage location

Models are stored outside the repository by default:
- Linux: `~/.local/share/vela/models` (or `$XDG_DATA_HOME/vela/models`)
- Windows: `%LOCALAPPDATA%\vela\models`
- Override for testing: `VELA_MODELS_DIR=/path/to/models` or `--dir ./models` (`models/` is gitignored).
