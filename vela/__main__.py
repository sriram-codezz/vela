"""`python -m vela` entry point (`doctor`, `speak`, `enroll`, `run`, `ui`, `start`, `autostart`)."""

from __future__ import annotations

import argparse
import platform as _py_platform
import sys
from pathlib import Path

from . import __version__

_ENROLL_PROMPTS: tuple[str, ...] = (
    "Yes, I confirm this action with my own voice.",
    "Open Firefox and turn the volume up.",
    "Please move the old report to Trash.",
    "Set a timer for five minutes.",
    "Yes, go ahead and restart the computer.",
    "Pause the music and lower the brightness.",
    "Open the downloads folder and find my resume.",
    "Yes, confirm and shut down the system.",
    "Chrome open pannu, volume konjam kuraichudu.",
    "Yes, that is my voice, please continue.",
)


def _safe_str(text: object) -> str:
    """Sanitize strings for console output (handles CRLF and narrow encodings on Windows)."""
    cleaned = " ".join(str(text).splitlines()).strip()
    encoding = getattr(sys.stdout, "encoding", None) or "utf-8"
    return cleaned.encode(encoding, errors="replace").decode(encoding, errors="replace")


def doctor() -> int:
    from .config import load_config, user_config_dir
    from .platform import get_platform

    print(f"Vela {__version__}  |  Python {sys.version.split()[0]}  |  {_py_platform.platform()}")
    plat = get_platform()
    print(f"Platform backend: {plat.name}")
    cfg = load_config()
    print(f"Config: defaults + {user_config_dir() / 'config.toml'}")
    print(f"Languages: {cfg['speech']['languages']}  reply: {cfg['speech']['reply_language']}")
    print(f"Volume now: {plat.get_volume()}")
    print(f"Screen locked: {plat.is_screen_locked()}")
    print(f"Known folders: {', '.join(sorted(plat.known_folders()))}")
    try:
        import sounddevice as sd

        print("Input devices:")
        for i, dev in enumerate(sd.query_devices()):
            if dev["max_input_channels"] > 0:
                name = _safe_str(dev["name"])
                print(f"  [{i}] {name}  ({int(dev['default_samplerate'])} Hz)")
    except ImportError:
        print("Input devices: install extras with  pip install -e .[audio]")
    return 0


def cmd_speak(text: str, models_dir: Path | None) -> int:
    from .audio.playback import play_audio
    from .speech.models import default_models_dir
    from .speech.tts import EnglishTts

    tts = EnglishTts(models_dir or default_models_dir())
    wav, sr = tts.synthesize(text)
    play_audio(wav, sr, blocking=True)
    return 0


def _mic_bars(rms: float, width: int = 10) -> str:
    bars = min(width, max(0, int(rms * 120)))
    return "#" * bars + "." * (width - bars)


def _format_listening_meter(
    rms: float,
    vad_prob: float,
    vad_threshold: float,
    heard_speech: bool,
    countdown_s: float,
    label: str = "listening",
) -> str:
    meter = _mic_bars(rms)
    status = (
        f"SPEECH (end in {countdown_s:.1f}s)" if heard_speech else f"waiting ({countdown_s:.1f}s)"
    )
    return f"  [{label}] mic [{meter}]  vad={vad_prob:.2f}/{vad_threshold:.2f}  {status}"


def cmd_enroll(
    *,
    device: int | None = None,
    samples: int = 5,
    models_dir: Path | None = None,
    vad_threshold: float | None = None,
) -> int:
    """Interactively enroll the owner's voiceprint without saving raw audio to disk."""
    import time

    import numpy as np

    from .audio.capture import MicStream
    from .audio.vad import SileroVad, UtteranceCollector
    from .config import load_config, user_config_dir
    from .speech.models import default_models_dir
    from .speech.speaker import WeSpeakerVerifier, save_voiceprint

    if samples < 1:
        print("Error: --samples must be at least 1.", file=sys.stderr)
        return 2

    cfg = load_config()
    if vad_threshold is not None:
        cfg.setdefault("vad", {})["speech_threshold"] = vad_threshold

    m_dir = models_dir or default_models_dir()
    vad_cfg = cfg.get("vad", {})
    speech_thr = float(vad_cfg.get("speech_threshold", 0.30))
    end_ms = int(vad_cfg.get("end_of_speech_ms", 700))
    max_s = float(vad_cfg.get("max_command_s", 15))
    dev_arg = device if device is not None else cfg["audio"].get("input_device", "")

    vad = SileroVad(m_dir / "vad/silero_vad.onnx")
    collector = UtteranceCollector(
        vad,
        speech_threshold=speech_thr,
        end_of_speech_ms=end_ms,
        max_command_s=max_s,
        no_speech_timeout_s=8.0,
    )
    verifier = WeSpeakerVerifier(m_dir)
    captured: list[np.ndarray] = []

    try:
        verifier.load()
        print(
            f"Vela {__version__} owner voiceprint enrollment ({samples} samples).\n"
            "Only the compact voiceprint vector is saved — raw audio is never written to disk."
        )
        with MicStream(device=dev_arg) as mic:
            idx = 0
            while idx < samples:
                phrase = _ENROLL_PROMPTS[idx % len(_ENROLL_PROMPTS)]
                print(f'\n[{idx + 1}/{samples}] Press Enter, then read aloud:\n  "{phrase}"')
                input("Press Enter when ready (Ctrl+C to cancel)...")
                mic.drain()
                collector.reset()
                last_meter = 0.0
                while True:
                    frame = mic.read_frame(timeout=0.25)
                    if frame is None:
                        continue
                    done = collector.feed_frame(frame)
                    now = time.monotonic()
                    if now - last_meter >= 0.1:
                        last_meter = now
                        rms = float(np.sqrt(np.mean(frame**2)))
                        countdown = (
                            collector.end_of_speech_remaining_s
                            if collector.heard_speech
                            else collector.no_speech_remaining_s
                        )
                        line = _format_listening_meter(
                            rms,
                            collector.last_prob,
                            collector.speech_threshold,
                            collector.heard_speech,
                            countdown,
                            label="enrolling",
                        )
                        print(f"\r\x1b[2K{line}", end="", flush=True)
                    if done:
                        break
                print("\r\x1b[2K", end="", flush=True)
                audio = collector.get_audio()
                if audio is None or audio.size == 0:
                    print("  No speech detected. Let's try that sample again.")
                    continue
                try:
                    verifier.extract_embedding(audio, sample_rate=16000)
                except ValueError as exc:
                    print(f"  Sample rejected ({exc}). Please speak a bit louder and try again.")
                    continue
                captured.append(audio)
                idx += 1
                print(f"  Sample {idx}/{samples} accepted.")

        emb = verifier.enroll(captured, sample_rate=16000)
        captured.clear()
        vp_path = user_config_dir() / "owner_voiceprint.json"
        save_voiceprint(vp_path, emb)
        print(f"\nOwner voiceprint enrolled ({samples} samples) and saved to {vp_path}.")
        return 0
    except KeyboardInterrupt:
        print("\nEnrollment cancelled.")
        return 1
    finally:
        captured.clear()
        verifier.unload()


def cmd_run(
    *,
    device: int | None,
    models_dir: Path | None,
    no_wake: bool,
    threshold: float | None,
    vad_threshold: float | None = None,
    follow_up: float | None = None,
    echo: bool = False,
) -> int:
    from .audio.capture import MicStream
    from .audio.playback import play_audio
    from .audio.vad import SileroVad
    from .audio.wake import OnnxWakeWordDetector
    from .brain.router import CommandRouter
    from .config import load_config, user_config_dir
    from .platform import get_platform
    from .safety import SafetyGate
    from .service.ipc import IpcServer
    from .service.loop import VoiceService
    from .service.state import AssistantState, ServiceEvent
    from .skills.timers import TimerManager
    from .speech.models import default_models_dir
    from .speech.speaker import WeSpeakerVerifier, load_voiceprint
    from .speech.stt import DualRecognizer
    from .speech.tts import EnglishTts

    cfg = load_config()
    if threshold is not None:
        cfg.setdefault("wake", {})["threshold"] = threshold
    if vad_threshold is not None:
        cfg.setdefault("vad", {})["speech_threshold"] = vad_threshold
    if follow_up is not None:
        cfg.setdefault("vad", {})["follow_up_s"] = max(0.0, float(follow_up))
    m_dir = models_dir or default_models_dir()

    plat = get_platform()
    wake = OnnxWakeWordDetector(m_dir, threshold=float(cfg["wake"]["threshold"]))
    vad = SileroVad(m_dir / "vad/silero_vad.onnx")
    stt = DualRecognizer(m_dir)
    tts = EnglishTts(m_dir, voice=str(cfg["speech"]["tts_voice"]))

    router: CommandRouter | None = None
    safety: SafetyGate | None = None
    speaker: WeSpeakerVerifier | None = None
    owner_voiceprint = None

    if not echo:
        langs = tuple(cfg["speech"]["languages"])
        timer_mgr = TimerManager(
            on_fire=lambda entry: plat.notify("Vela Timer", f"Time is up: {entry.label}")
        )
        router = CommandRouter(
            plat,
            timer_manager=timer_mgr,
            languages=langs,
            extra_app_aliases=cfg.get("aliases"),
        )
        safety = SafetyGate(
            plat,
            shell_enabled=bool(cfg.get("llm", {}).get("shell_commands", False)),
            languages=langs,
        )
        speaker = WeSpeakerVerifier(m_dir)
        vp_path = user_config_dir() / "owner_voiceprint.json"
        owner_voiceprint = load_voiceprint(vp_path)

    def on_event(ev: ServiceEvent) -> None:
        if ev.type == "state":
            label = "follow-up" if ev.payload.get("follow_up") else ev.state.value
            print(f"\r\x1b[2K[{label}]", flush=True)
        elif ev.type == "transcript":
            if ev.payload.get("empty"):
                msg = "(follow-up ended)" if ev.payload.get("follow_up") else "(no speech heard)"
                print(f"\r\x1b[2K  {msg}", flush=True)
            else:
                ta = _safe_str(ev.payload.get("ta", ""))
                en = _safe_str(ev.payload.get("en", ""))
                lat = ev.payload.get("latency_s", 0.0)
                print(f"\r\x1b[2K  TA: {ta}\n  EN: {en}  ({lat:.2f}s)", flush=True)
        elif ev.type == "reply":
            print(f"\r\x1b[2K  Vela: {_safe_str(ev.payload.get('text', ''))}", flush=True)
        elif ev.type == "warning":
            print(
                f"\r\x1b[2K  WARNING: {_safe_str(ev.payload.get('message', ''))}",
                file=sys.stderr,
                flush=True,
            )
        elif ev.type == "error":
            print(
                f"\r\x1b[2K  ERROR: {_safe_str(ev.payload.get('message', ''))}",
                file=sys.stderr,
                flush=True,
            )

    service_ref: list[VoiceService] = []

    def _on_ipc_command(cmd: dict[str, object]) -> dict[str, object]:
        if not service_ref:
            return {"type": "error", "ok": False, "error": "service_starting"}
        return service_ref[0].handle_ipc_command(cmd)

    try:
        ipc = IpcServer(user_config_dir() / "service.json", on_command=_on_ipc_command)
    except TypeError:
        ipc = IpcServer(user_config_dir() / "service.json")

    out_dev = cfg["audio"].get("output_device", "")

    def _play(audio, sr):
        play_audio(audio, sr, blocking=True, device=out_dev)

    service = VoiceService(
        platform=plat,
        wake=wake,
        vad=vad,
        stt=stt,
        tts=tts,
        play_audio=_play,
        router=router,
        safety=safety,
        speaker=speaker,
        owner_voiceprint=owner_voiceprint,
        ipc=ipc,
        config=cfg,
        on_event=on_event,
    )
    service_ref.append(service)
    port = ipc.start()

    dev_arg = device if device is not None else cfg["audio"].get("input_device", "")
    mode_label = "echo" if echo else "commands"
    print(
        f"Vela {__version__} voice service ({mode_label}) running on 127.0.0.1:{port} "
        "(Ctrl+C to stop)."
    )
    if not echo:
        if owner_voiceprint is None:
            print(
                "Owner voiceprint: not enrolled "
                "(risky commands disabled; run 'python -m vela enroll')."
            )
        else:
            print("Owner voiceprint: loaded.")
    if no_wake:
        print(f"Push-to-talk mode: press Enter to talk (vad_thr={service.vad_threshold:.2f}).")
    else:
        print(
            f"Say 'Hey Jarvis' to wake "
            f"(wake_thr={service.wake_threshold:.2f}, vad_thr={service.vad_threshold:.2f})."
        )
    if service.follow_up_s > 0:
        print(
            f"Follow-up listening active (follow_up={service.follow_up_s:.1f}s) — "
            "speak again after a reply, or stay silent / say 'stop' to finish."
        )

    try:
        import time

        import numpy as np

        last_meter = 0.0
        peak_wake = 0.0
        with MicStream(device=dev_arg) as mic:
            while True:
                if service.consume_pending_wake():
                    mic.drain()
                    last_meter = 0.0
                if no_wake and service.state == AssistantState.IDLE:
                    input("\nPress Enter to speak (Ctrl+C to quit)...")
                    mic.drain()
                    if service.trigger_wake():
                        mic.drain()
                        last_meter = 0.0
                frame = mic.read_frame(timeout=0.25)
                if frame is None:
                    if service.consume_pending_wake():
                        mic.drain()
                        last_meter = 0.0
                    service.maybe_unload_idle()
                    continue
                prev_state = service.state
                reply = service.feed_frame(frame)
                if prev_state == AssistantState.IDLE and service.state == AssistantState.LISTENING:
                    # Drop wake-chime audio captured while the blocking beep played.
                    mic.drain()
                    last_meter = 0.0
                elif (
                    reply is not None
                    and service.state == AssistantState.LISTENING
                    and service.in_follow_up
                ):
                    # Drop TTS reply audio so follow-up listening never hears Vela's own voice.
                    mic.drain()
                    last_meter = 0.0
                elif (
                    prev_state != AssistantState.CONFIRMING
                    and service.state == AssistantState.CONFIRMING
                ):
                    # Drop confirmation-prompt TTS audio so Vela cannot hear itself.
                    mic.drain()
                    last_meter = 0.0
                elif prev_state != AssistantState.IDLE and service.state == AssistantState.IDLE:
                    # Drop audio captured during STT/TTS so playback cannot self-trigger.
                    mic.drain()

                if service.state == AssistantState.IDLE and not no_wake:
                    if service.last_wake_score > peak_wake:
                        peak_wake = service.last_wake_score
                    now = time.monotonic()
                    if now - last_meter >= 0.2:
                        last_meter = now
                        rms = float(np.sqrt(np.mean(frame**2)))
                        meter = _mic_bars(rms)
                        print(
                            f"\r\x1b[2K  [idle] mic [{meter}]  wake={service.last_wake_score:.2f} "
                            f"(peak {peak_wake:.2f} / thr {service.wake_threshold:.2f})  "
                            "Say 'Hey Jarvis' ",
                            end="",
                            flush=True,
                        )
                elif service.state in (AssistantState.LISTENING, AssistantState.CONFIRMING):
                    peak_wake = 0.0
                    now = time.monotonic()
                    if now - last_meter >= 0.1:
                        last_meter = now
                        rms = float(np.sqrt(np.mean(frame**2)))
                        meter_label = (
                            "follow-up"
                            if service.state == AssistantState.LISTENING and service.in_follow_up
                            else service.state.value
                        )
                        line = _format_listening_meter(
                            rms,
                            service.last_vad_prob,
                            service.vad_threshold,
                            service.heard_speech,
                            service.listening_countdown_s,
                            label=meter_label,
                        )
                        print(f"\r\x1b[2K{line}", end="", flush=True)
                else:
                    peak_wake = 0.0
    except KeyboardInterrupt:
        print("\nStopping Vela.")
    finally:
        stt.unload()
        tts.unload()
        if speaker is not None:
            speaker.unload()
        ipc.stop()
    return 0


def cmd_ui(
    *,
    demo: bool = False,
    wizard: bool = False,
    settings: bool = False,
    tray: bool = False,
) -> int:
    from .ui.app import run_ui

    return run_ui(demo=demo, open_wizard=wizard, open_settings=settings, start_in_tray=tray)


def cmd_start(*, wizard: bool = False, settings: bool = False, tray: bool = False) -> int:
    from .service.launcher import start_app

    return start_app(open_wizard=wizard, open_settings=settings, start_in_tray=tray)


def cmd_autostart(action: str) -> int:
    from .service.autostart import autostart_status, disable_autostart, enable_autostart

    if action == "enable":
        st = enable_autostart()
    elif action == "disable":
        st = disable_autostart()
    elif action == "status":
        st = autostart_status()
    else:
        print(f"Unknown autostart action: {action}", file=sys.stderr)
        return 2
    state_word = "enabled" if st.enabled else "disabled"
    print(f"Vela autostart ({st.platform}): {state_word}")
    if st.details:
        print(f"  {st.details}")
    return 0


def cmd_update(*, install: bool = False, silent: bool = False) -> int:
    from .update import check_for_update, download_and_verify_update, launch_update_installer

    info = check_for_update()
    if info.error:
        print(f"Vela {info.current_version}: {info.error}")
        return 0
    if not info.update_available:
        print(f"Vela {info.current_version} is up to date (latest: {info.latest_version}).")
        return 0

    print(f"Update available: Vela {info.current_version} -> {info.latest_version}")
    print(f"Release page: {info.release_url}")
    if not install:
        if info.asset_name:
            print(f"Installer: {info.asset_name}")
            print("Run `vela update --install` to download and upgrade in place.")
        return 0

    if not info.download_url:
        print("No prebuilt installer for this platform on the latest release.")
        return 1

    print(f"Downloading {info.asset_name}...")
    try:
        installer = download_and_verify_update(info)
    except (OSError, ValueError) as exc:
        print(f"Update failed: {exc}")
        return 1

    ok, msg = launch_update_installer(installer, silent=silent)
    print(msg)
    return 0 if ok else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="vela")
    parser.add_argument("--version", action="version", version=f"vela {__version__}")
    sub = parser.add_subparsers(dest="cmd")

    sub.add_parser("doctor", help="check this machine's setup")

    p_speak = sub.add_parser("speak", help="speak an English phrase via Piper TTS")
    p_speak.add_argument("text", help="English text to speak")
    p_speak.add_argument("--models-dir", type=Path, default=None)

    p_enroll = sub.add_parser("enroll", help="enroll the owner's voiceprint for risky commands")
    p_enroll.add_argument("--device", type=int, default=None, help="input mic device index")
    p_enroll.add_argument(
        "--samples", type=int, default=5, help="number of voice samples to record (default: 5)"
    )
    p_enroll.add_argument("--models-dir", type=Path, default=None)
    p_enroll.add_argument(
        "--vad-threshold", type=float, default=None, help="VAD speech probability threshold"
    )

    p_run = sub.add_parser("run", help="start the live voice loop")
    p_run.add_argument("--device", type=int, default=None, help="input mic device index")
    p_run.add_argument("--models-dir", type=Path, default=None)
    p_run.add_argument("--no-wake", action="store_true", help="press Enter instead of wake word")
    p_run.add_argument("--threshold", type=float, default=None, help="wake-word threshold")
    p_run.add_argument(
        "--vad-threshold", type=float, default=None, help="VAD speech probability threshold"
    )
    p_run.add_argument(
        "--follow-up",
        type=float,
        default=None,
        metavar="SECONDS",
        help="follow-up listening window after each command in seconds (0 disables)",
    )
    p_run.add_argument(
        "--echo",
        action="store_true",
        help="run in Phase 2 echo mode instead of executing Phase 3 commands",
    )

    p_ui = sub.add_parser("ui", help="launch the separate-process monochrome orb & tray UI")
    p_ui.add_argument(
        "--demo",
        action="store_true",
        help="preview all orb states with synthetic voice levels (no voice service required)",
    )
    p_ui.add_argument(
        "--wizard",
        action="store_true",
        help="open the First-Run Setup Wizard on launch",
    )
    p_ui.add_argument(
        "--settings",
        action="store_true",
        help="open the Settings dialog on launch",
    )
    p_ui.add_argument(
        "--tray",
        "--hidden",
        action="store_true",
        dest="tray",
        help="start hidden in the system tray until wake word",
    )

    p_start = sub.add_parser(
        "start",
        help="start the background voice service and launch the tray & orb desktop app",
    )
    p_start.add_argument(
        "--wizard",
        action="store_true",
        help="open the First-Run Setup Wizard on launch",
    )
    p_start.add_argument(
        "--settings",
        action="store_true",
        help="open the Settings dialog on launch",
    )
    p_start.add_argument(
        "--tray",
        "--hidden",
        action="store_true",
        dest="tray",
        help="start silently hidden in the system tray (used by login autostart)",
    )

    p_autostart = sub.add_parser(
        "autostart",
        help="enable, disable, or inspect user-level automatic startup at login",
    )
    p_autostart.add_argument(
        "action",
        choices=("enable", "disable", "status"),
        help="autostart action to perform",
    )

    p_update = sub.add_parser(
        "update",
        help="check GitHub Releases for a newer version and optionally install it",
    )
    p_update.add_argument(
        "--install",
        action="store_true",
        help="download, verify SHA-256, and launch the installer to upgrade in place",
    )
    p_update.add_argument(
        "--silent",
        action="store_true",
        help="pass /SILENT to the Windows installer during in-place upgrade",
    )

    args = parser.parse_args(argv)
    if args.cmd == "doctor":
        return doctor()
    if args.cmd == "speak":
        return cmd_speak(args.text, args.models_dir)
    if args.cmd == "enroll":
        return cmd_enroll(
            device=args.device,
            samples=args.samples,
            models_dir=args.models_dir,
            vad_threshold=args.vad_threshold,
        )
    if args.cmd == "run":
        return cmd_run(
            device=args.device,
            models_dir=args.models_dir,
            no_wake=args.no_wake,
            threshold=args.threshold,
            vad_threshold=args.vad_threshold,
            follow_up=args.follow_up,
            echo=args.echo,
        )
    if args.cmd == "ui":
        return cmd_ui(demo=args.demo, wizard=args.wizard, settings=args.settings, tray=args.tray)
    if args.cmd == "start":
        return cmd_start(wizard=args.wizard, settings=args.settings, tray=args.tray)
    if args.cmd == "autostart":
        return cmd_autostart(args.action)
    if args.cmd == "update":
        return cmd_update(install=args.install, silent=args.silent)
    parser.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
