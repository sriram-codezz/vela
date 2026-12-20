"""Phase 3 tests: language packs, skills, rules, CommandRouter, and SafetyGate.

All tests use FakePlatform (never real deletes, shutdowns, or volume changes)
and deterministic clocks (never sleep).
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from vela.brain import CommandRouter, match_rules
from vela.lang import discover_languages, load_aliases
from vela.platform.base import ActionResult, MediaKey, PowerAction
from vela.platform.fake import FakePlatform
from vela.safety import RiskLevel, SafetyGate, is_affirmative
from vela.skills.files import find_files, trash_file
from vela.skills.timers import TimerEntry, TimerManager, parse_duration_seconds
from vela.speech.stt import TranscriptPair


class TempFoldersFakePlatform(FakePlatform):
    """FakePlatform whose known_folders point to a pytest tmp_path directory."""

    def __init__(self, root: Path) -> None:
        super().__init__()
        self._folders = {
            "home": root,
            "desktop": root / "Desktop",
            "documents": root / "Documents",
            "downloads": root / "Downloads",
            "music": root / "Music",
            "pictures": root / "Pictures",
            "videos": root / "Videos",
        }
        for folder in self._folders.values():
            folder.mkdir(parents=True, exist_ok=True)

    def known_folders(self) -> dict[str, Path]:
        return dict(self._folders)


class FakeClock:
    def __init__(self, start: float = 1000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


# ---- Language packs ---------------------------------------------------------


def test_language_packs_discover_and_load_aliases() -> None:
    langs = discover_languages()
    assert "en" in langs
    assert "ta" in langs

    catalog = load_aliases(extra_app_aliases={"my editor": "vscode"})
    assert catalog.apps["chrome"] == "chrome"
    assert catalog.apps["குரோம்"] == "chrome"
    assert catalog.apps["ஃபயர்பாக்ஸ்"] == "firefox"
    assert catalog.apps["கால்குலேட்டர்"] == "calculator"
    assert catalog.apps["my editor"] == "vscode"
    assert catalog.folders["downloads"] == "downloads"
    assert catalog.folders["டவுன்லோட்ஸ்"] == "downloads"
    assert "aamam" in catalog.confirm_yes
    assert "ஆமாம்" in catalog.confirm_yes


# ---- Apps & fuzzy aliases ---------------------------------------------------


@pytest.mark.parametrize(
    ("pair", "expected_app"),
    [
        (TranscriptPair(ta="", en="open Chrome"), "chrome"),
        (TranscriptPair(ta="", en="Chrome open pannu"), "chrome"),
        (TranscriptPair(ta="குரோம் ஓபன் பண்ணு", en=""), "chrome"),
        (TranscriptPair(ta="குரோம் ஓபன் பண்ணு", en="thank you"), "chrome"),
        (TranscriptPair(ta="ஃபயர்பாக்ஸ் திற", en=""), "firefox"),
        (TranscriptPair(ta="கால்குலேட்டர் ஓபன் பண்ணு", en=""), "calculator"),
        # Fuzzy matching against aliases / installed apps
        (TranscriptPair(ta="", en="open Google Chrom"), "chrome"),
        (TranscriptPair(ta="", en="calculater open pannu"), "calculator"),
        (TranscriptPair(ta="", en="firefx open pannu"), "firefox"),
    ],
)
def test_open_app_english_tanglish_and_fuzzy(pair: TranscriptPair, expected_app: str) -> None:
    platform = FakePlatform()
    router = CommandRouter(platform)
    gate = SafetyGate(platform)

    route = router.route(pair)
    assert route.intent == "apps.open"
    assert route.risk == RiskLevel.SAFE
    assert route.reply_prompt.isascii()  # Hard rule: replies are ALWAYS English

    outcome = gate.evaluate(route)
    assert outcome.executed is True
    assert outcome.result is not None and outcome.result.ok
    assert ("open_app", (expected_app,)) in platform.calls


def test_close_app_english_and_tanglish() -> None:
    platform = FakePlatform()
    platform.open_apps.add("firefox")
    router = CommandRouter(platform)
    gate = SafetyGate(platform)

    route = router.route(TranscriptPair(ta="ஃபயர்பாக்ஸ் மூடு", en=""))
    assert route.intent == "apps.close"
    assert route.risk == RiskLevel.SAFE
    assert route.reply_prompt.isascii()

    outcome = gate.evaluate(route)
    assert outcome.executed is True
    assert outcome.result is not None and outcome.result.ok
    assert ("close_app", ("firefox",)) in platform.calls


# ---- System: volume, brightness, power --------------------------------------


def test_volume_commands_english_and_tanglish() -> None:
    platform = FakePlatform()
    platform.volume = 50
    router = CommandRouter(platform)
    gate = SafetyGate(platform)

    # Tanglish: volume konjam kammi pannu (-10 -> 40)
    out = gate.evaluate(router.route(TranscriptPair(ta="", en="volume konjam kammi pannu")))
    assert out.executed and platform.volume == 40

    # Tamil script: வால்யூம் அதிகம் பண்ணு (+10 -> 50)
    out = gate.evaluate(router.route(TranscriptPair(ta="வால்யூம் அதிகம் பண்ணு", en="")))
    assert out.executed and platform.volume == 50

    # Explicit set
    out = gate.evaluate(router.route(TranscriptPair(ta="", en="set volume to 85")))
    assert out.executed and platform.volume == 85

    # Tanglish set
    out = gate.evaluate(router.route(TranscriptPair(ta="", en="volume 30 vai")))
    assert out.executed and platform.volume == 30

    # Mute & unmute
    out = gate.evaluate(router.route(TranscriptPair(ta="", en="volume mute pannu")))
    assert out.executed and platform.muted is True

    out = gate.evaluate(router.route(TranscriptPair(ta="", en="unmute")))
    assert out.executed and platform.muted is False


def test_brightness_commands_and_clamping() -> None:
    platform = FakePlatform()
    router = CommandRouter(platform)
    gate = SafetyGate(platform)

    out = gate.evaluate(router.route(TranscriptPair(ta="", en="set brightness to 80")))
    assert out.executed
    assert ("set_brightness", (80,)) in platform.calls

    out = gate.evaluate(router.route(TranscriptPair(ta="", en="brightness kammi pannu")))
    assert out.executed
    assert ("set_brightness", (65,)) in platform.calls

    out = gate.evaluate(router.route(TranscriptPair(ta="", en="brightness up by 50")))
    assert out.executed
    assert ("set_brightness", (100,)) in platform.calls


def test_power_lock_is_safe_but_destructive_power_is_risky() -> None:
    platform = FakePlatform()
    router = CommandRouter(platform)
    gate = SafetyGate(platform)

    # Lock is SAFE and executes immediately.
    lock_route = router.route(TranscriptPair(ta="", en="screen lock pannu"))
    assert lock_route.intent == "system.power"
    assert lock_route.risk == RiskLevel.SAFE
    out = gate.evaluate(lock_route)
    assert out.executed is True
    assert ("power", (PowerAction.LOCK,)) in platform.calls

    # Shutdown, restart, sleep, logout are ALL RISKY.
    for phrase, expected in (
        ("shut down the computer", PowerAction.SHUTDOWN),
        ("laptop restart pannu", PowerAction.RESTART),
        ("go to sleep", PowerAction.SLEEP),
        ("log out", PowerAction.LOGOUT),
    ):
        platform.calls.clear()
        route = router.route(TranscriptPair(ta="", en=phrase))
        assert route.intent == "system.power"
        assert route.risk == RiskLevel.RISKY

        submit_out = gate.evaluate(route)
        assert submit_out.executed is False
        assert submit_out.needs_confirmation is True
        assert platform.calls == []  # Never executed before confirmation!

        # Approve with owner voice.
        conf = gate.confirm("yes", "", is_owner_voice=True)
        assert conf.approved is True
        assert conf.executed is True
        assert ("power", (expected,)) in platform.calls


# ---- Media ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("phrase", "expected_key"),
    [
        ("next song podu", MediaKey.NEXT),
        ("adutha paatu podu", MediaKey.NEXT),
        ("previous track", MediaKey.PREVIOUS),
        ("pause music", MediaKey.PLAY_PAUSE),
        ("paatu podu", MediaKey.PLAY_PAUSE),
        ("stop music", MediaKey.STOP),
        ("paatu niruthu", MediaKey.STOP),
    ],
)
def test_media_commands(phrase: str, expected_key: MediaKey) -> None:
    platform = FakePlatform()
    router = CommandRouter(platform)
    gate = SafetyGate(platform)

    out = gate.evaluate(router.route(TranscriptPair(ta="", en=phrase)))
    assert out.executed is True
    assert ("media_key", (expected_key,)) in platform.calls


# ---- Files: folders, find, and trash safety ---------------------------------


def test_open_known_folder_english_tanglish_and_tamil() -> None:
    platform = FakePlatform()
    router = CommandRouter(platform)
    gate = SafetyGate(platform)

    for pair in (
        TranscriptPair(ta="", en="Downloads folder open pannu"),
        TranscriptPair(ta="", en="open Downloads"),
        TranscriptPair(ta="டவுன்லோட்ஸ் ஓபன் பண்ணு", en=""),
    ):
        platform.calls.clear()
        route = router.route(pair)
        assert route.intent == "files.open_folder"
        assert route.risk == RiskLevel.SAFE
        assert route.reply_prompt.isascii()

        out = gate.evaluate(route)
        assert out.executed is True
        assert ("open_path", (Path("/home/test/Downloads"),)) in platform.calls


def test_find_and_trash_file_uses_move_to_trash_only_and_never_unlinks(tmp_path: Path) -> None:
    platform = TempFoldersFakePlatform(tmp_path)
    report = tmp_path / "Documents" / "old_report.pdf"
    report.write_text("quarterly report", encoding="utf-8")

    router = CommandRouter(platform)
    gate = SafetyGate(platform)

    # Find file (SAFE)
    find_route = router.route(TranscriptPair(ta="", en="old report enga irukku"))
    assert find_route.intent == "files.find"
    assert find_route.risk == RiskLevel.SAFE
    find_out = gate.evaluate(find_route)
    assert find_out.executed is True
    assert find_out.result is not None and find_out.result.ok
    assert find_out.result.data["path"] == str(report)

    # Trash file (ALWAYS RISKY)
    trash_route = router.route(TranscriptPair(ta="", en="old report delete pannu"))
    assert trash_route.intent == "files.trash"
    assert trash_route.risk == RiskLevel.RISKY
    assert "old_report.pdf" in trash_route.reply_prompt

    submit = gate.evaluate(trash_route)
    assert submit.needs_confirmation is True
    assert submit.executed is False
    assert platform.calls == []
    assert report.exists()

    # Confirm with owner voice using Tanglish "aamam"
    conf = gate.confirm("", "ஆமாம்", is_owner_voice=True)
    assert conf.approved is True
    assert conf.executed is True
    assert ("move_to_trash", (report,)) in platform.calls
    # FakePlatform.move_to_trash only logs — verifying trash_file NEVER unlinked the file itself!
    assert report.exists()


def test_find_files_skips_hidden_dirs(tmp_path: Path) -> None:
    platform = TempFoldersFakePlatform(tmp_path)
    secret_dir = tmp_path / "Documents" / ".git"
    secret_dir.mkdir()
    (secret_dir / "old_report.pdf").write_text("hidden", encoding="utf-8")
    visible = tmp_path / "Downloads" / "old_report.pdf"
    visible.write_text("visible", encoding="utf-8")

    matches = find_files(platform, "old report")
    assert matches == [visible]

    res = trash_file(platform, "nonexistent_file_xyz")
    assert res.ok is False
    assert platform.calls == []


# ---- Timers (deterministic, zero sleep) -------------------------------------


def test_parse_duration_english_tanglish_tamil() -> None:
    assert parse_duration_seconds("set a 10 minute timer") == 600.0
    assert parse_duration_seconds("ten minutes timer vai") == 600.0
    assert parse_duration_seconds("paththu nimisham timer podu") == 600.0
    assert parse_duration_seconds("5 நிமிஷம் டைமர் வை") == 300.0
    assert parse_duration_seconds("1 hour 30 minutes") == 5400.0
    assert parse_duration_seconds("half an hour") == 1800.0
    assert parse_duration_seconds("45 seconds") == 45.0
    assert parse_duration_seconds("no numbers here") is None


def test_timers_deterministic_set_fire_and_cancel() -> None:
    clock = FakeClock(start=100.0)
    fired: list[TimerEntry] = []
    manager = TimerManager(clock=clock, on_fire=fired.append)
    platform = FakePlatform()
    router = CommandRouter(platform, timer_manager=manager)
    gate = SafetyGate(platform, clock=clock)

    # Set 10-minute timer via Tanglish
    out = gate.evaluate(router.route(TranscriptPair(ta="", en="ten minutes timer vai")))
    assert out.executed is True
    assert out.result is not None and out.result.ok
    assert len(manager.active_timers()) == 1

    # Advance 9 minutes -> not fired yet
    clock.advance(540.0)
    assert manager.poll() == []
    assert fired == []

    # Check status -> 1 minute left
    status_out = gate.evaluate(router.route(TranscriptPair(ta="", en="how much time left")))
    assert status_out.executed and "1 minute" in status_out.reply

    # Advance final 60s -> fires exactly once
    clock.advance(60.0)
    now_fired = manager.poll()
    assert len(now_fired) == 1
    assert len(fired) == 1
    assert manager.poll() == []  # does not double-fire

    # Set another timer and cancel before expiry
    gate.evaluate(router.route(TranscriptPair(ta="", en="set a 5 minute timer")))
    assert len(manager.active_timers()) == 1
    cancel_out = gate.evaluate(router.route(TranscriptPair(ta="", en="timer cancel pannu")))
    assert cancel_out.executed and cancel_out.result is not None and cancel_out.result.ok
    assert manager.active_timers() == []

    clock.advance(600.0)
    assert manager.poll() == []  # cancelled timer never fires


# ---- Dual-transcript routing, stop/cancel priority, and unmatched -----------


def test_stop_cancel_takes_priority_across_both_transcripts() -> None:
    platform = FakePlatform()
    router = CommandRouter(platform)

    # Duck-typed TranscriptPair with cancel in Tamil while English has a command
    duck_pair = SimpleNamespace(ta="நிறுத்து", en="open Chrome")
    route = router.route(duck_pair)
    assert route.intent == "control.cancel"
    assert route.risk == RiskLevel.SAFE

    hit = match_rules(TranscriptPair(ta="குரோம் ஓபன் பண்ணு", en="cancel"))
    assert hit is not None and hit.intent == "control.cancel"


def test_unmatched_fallback_ready_for_llm() -> None:
    platform = FakePlatform()
    router = CommandRouter(platform)

    route = router.route(TranscriptPair(ta="", en="explain quantum entanglement simply"))
    assert route.intent == "unmatched"
    assert route.matched is False
    assert route.execute_fn is None
    assert route.risk == RiskLevel.SAFE


# ---- SafetyGate hard rules --------------------------------------------------


def test_safety_gate_blocks_when_screen_locked() -> None:
    platform = FakePlatform()
    platform.locked = True
    router = CommandRouter(platform)
    gate = SafetyGate(platform)

    # Safe command blocked while locked
    safe_out = gate.evaluate(router.route(TranscriptPair(ta="", en="open Chrome")))
    assert safe_out.blocked is True
    assert safe_out.executed is False
    assert safe_out.reason == "screen_locked"
    assert platform.calls == []

    # Risky command also blocked while locked (does not even become pending)
    risky_out = gate.evaluate(router.route(TranscriptPair(ta="", en="shut down")))
    assert risky_out.blocked is True
    assert risky_out.needs_confirmation is False
    assert gate.has_pending is False

    # Screen locks AFTER risky action was queued -> confirmation must reject & clear
    platform.locked = False
    queued = gate.evaluate(router.route(TranscriptPair(ta="", en="shut down")))
    assert queued.needs_confirmation is True
    assert gate.has_pending is True

    platform.locked = True
    conf = gate.confirm("yes", "", is_owner_voice=True)
    assert conf.approved is False
    assert conf.executed is False
    assert conf.reason == "screen_locked"
    assert gate.has_pending is False
    assert platform.calls == []


def test_safety_gate_rejects_non_owner_on_risky_and_clears_pending() -> None:
    platform = FakePlatform()
    router = CommandRouter(platform)
    gate = SafetyGate(platform)

    out = gate.evaluate(router.route(TranscriptPair(ta="", en="restart computer")))
    assert out.needs_confirmation is True
    assert gate.has_pending is True

    # Non-owner says "yes" -> MUST be rejected and pending cleared!
    conf = gate.confirm("yes", "", is_owner_voice=False)
    assert conf.approved is False
    assert conf.executed is False
    assert conf.reason == "not_owner_voice"
    assert gate.has_pending is False
    assert platform.calls == []


@pytest.mark.parametrize(
    ("en", "ta", "expected_reason"),
    [
        ("", "", "empty_or_unclear"),
        ("   ", "  ", "empty_or_unclear"),
        ("no", "", "not_affirmative"),
        ("cancel", "", "not_affirmative"),
        ("vendam", "", "not_affirmative"),
        ("", "வேண்டாம்", "not_affirmative"),
        ("maybe later", "", "not_affirmative"),
        ("no yes", "", "not_affirmative"),
    ],
)
def test_safety_gate_rejects_silence_no_or_unclear_even_from_owner(
    en: str, ta: str, expected_reason: str
) -> None:
    platform = FakePlatform()
    router = CommandRouter(platform)
    gate = SafetyGate(platform)

    gate.evaluate(router.route(TranscriptPair(ta="", en="shut down")))
    assert gate.has_pending is True

    conf = gate.confirm(en, ta, is_owner_voice=True)
    assert conf.approved is False
    assert conf.executed is False
    assert conf.reason == expected_reason
    assert gate.has_pending is False
    assert platform.calls == []


@pytest.mark.parametrize(
    ("en", "ta"),
    [
        ("yes", ""),
        ("yeah", ""),
        ("ok", ""),
        ("confirm", ""),
        ("aamam", ""),
        ("", "ஆமாம்"),
    ],
)
def test_safety_gate_accepts_owner_affirmatives(en: str, ta: str) -> None:
    platform = FakePlatform()
    router = CommandRouter(platform)
    gate = SafetyGate(platform)

    gate.evaluate(router.route(TranscriptPair(ta="", en="shut down")))
    conf = gate.confirm(en, ta, is_owner_voice=True)
    assert conf.approved is True
    assert conf.executed is True
    assert conf.reason == "approved"
    assert gate.has_pending is False
    assert ("power", (PowerAction.SHUTDOWN,)) in platform.calls


def test_safety_gate_blocks_web_text_and_disabled_shell() -> None:
    platform = FakePlatform()
    clock = FakeClock(start=50.0)
    gate = SafetyGate(platform, shell_enabled=False, confirm_timeout_s=10.0, clock=clock)
    ran = []

    # Web text can NEVER trigger even a SAFE action
    web_out = gate.submit(
        intent="apps.open",
        risk=RiskLevel.SAFE,
        description="open chrome",
        execute_fn=lambda: ran.append("web") or ActionResult.success("ok"),
        from_web=True,
    )
    assert web_out.blocked is True
    assert web_out.reason == "web_source_blocked"
    assert ran == []

    # Shell action blocked when disabled
    shell_out = gate.submit(
        intent="shell.run",
        risk=RiskLevel.SHELL,
        description="run ls",
        execute_fn=lambda: ran.append("shell") or ActionResult.success("ok"),
        shell_command="ls -la",
    )
    assert shell_out.blocked is True
    assert shell_out.reason == "shell_disabled"
    assert ran == []

    # Shell enabled -> still requires owner confirmation + respects timeout
    shell_gate = SafetyGate(platform, shell_enabled=True, confirm_timeout_s=10.0, clock=clock)
    pending_out = shell_gate.submit(
        intent="shell.run",
        risk=RiskLevel.SHELL,
        description="run ls",
        execute_fn=lambda: ran.append("shell") or ActionResult.success("listed"),
        shell_command="ls -la",
    )
    assert pending_out.needs_confirmation is True
    assert pending_out.pending is not None
    assert pending_out.pending.shell_command == "ls -la"

    # Expire the confirmation window -> rejected
    clock.advance(15.0)
    expired = shell_gate.confirm("yes", "", is_owner_voice=True)
    assert expired.approved is False
    assert expired.reason == "expired"
    assert ran == []

    # Nothing pending anymore
    none_out = shell_gate.confirm("yes", "", is_owner_voice=True)
    assert none_out.reason == "no_pending_action"


def test_is_affirmative_strictness() -> None:
    assert is_affirmative("yes") is True
    assert is_affirmative("yeah") is True
    assert is_affirmative("ok") is True
    assert is_affirmative("confirm") is True
    assert is_affirmative("aamam") is True
    assert is_affirmative("", "ஆமாம்") is True
    assert is_affirmative("no") is False
    assert is_affirmative("yes", "வேண்டாம்") is False
    assert is_affirmative("") is False
    assert is_affirmative("I think maybe we could yes probably do something else later") is False
