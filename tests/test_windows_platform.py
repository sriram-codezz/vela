"""WindowsPlatform unit tests. All external calls are faked; nothing real is executed."""

from __future__ import annotations

import ctypes
import json
import subprocess
import sys
from pathlib import Path

import pytest

from vela.platform import MediaKey, PowerAction, Priority
from vela.platform.windows import (
    _ABOVE_NORMAL_PRIORITY_CLASS,
    _BELOW_NORMAL_PRIORITY_CLASS,
    _FALLBACK_MEDIA_HANDLE,
    _FOF_ALLOWUNDO,
    _GSMTC_PREAMBLE,
    _KNOWN_FOLDER_GUIDS,
    _VK_MEDIA,
    WindowsPlatform,
    _default_move_to_trash,
    _default_runner,
    _default_set_priority_class,
    _default_spawner,
    _ok,
    _ps_encoded,
    _toast_xml,
)

pytestmark = [
    pytest.mark.windows_only,
    pytest.mark.skipif(sys.platform != "win32", reason="Windows-only tests"),
]


class Recorder:
    def __init__(self, responses: dict[tuple[str, ...], tuple[str, int]] | None = None):
        self.calls: list[list[str]] = []
        self.spawned: list[list[str]] = []
        self.responses = responses or {}

    def run(self, args, timeout):
        cmd = list(args)
        self.calls.append(cmd)
        out, code = self.responses.get(tuple(cmd[:2]), ("", 0))
        return subprocess.CompletedProcess(cmd, code, stdout=out, stderr="")

    def spawn(self, args):
        self.spawned.append(list(args))
        return True


class FakeAudioEndpoint:
    def __init__(self, scalar: float = 0.5, muted: int = 0, fail: bool = False):
        self.scalar = scalar
        self.muted = muted
        self.fail = fail
        self.calls: list[tuple[str, object]] = []

    def GetMasterVolumeLevelScalar(self) -> float:
        if self.fail:
            raise OSError("COM error")
        return self.scalar

    def SetMasterVolumeLevelScalar(self, value: float, context) -> None:
        if self.fail:
            raise OSError("COM error")
        self.calls.append(("set_volume", value))
        self.scalar = value

    def SetMute(self, muted: int, context) -> None:
        if self.fail:
            raise OSError("COM error")
        self.calls.append(("set_mute", muted))
        self.muted = muted


class FakeMediaBackend:
    def __init__(
        self,
        playing: list[str] | None = None,
        key_ok: bool = True,
        fail: bool = False,
    ):
        self.playing = list(playing or [])
        self.key_ok = key_ok
        self.fail = fail
        self.keys: list[MediaKey] = []
        self.resumed: list[list[str]] = []

    def media_key(self, key: MediaKey) -> bool:
        if self.fail:
            raise RuntimeError("winrt failed")
        self.keys.append(key)
        return self.key_ok

    def pause_playing(self) -> list[str]:
        if self.fail:
            raise RuntimeError("winrt failed")
        paused, self.playing = self.playing, []
        return paused

    def resume(self, handles) -> None:
        if self.fail:
            raise RuntimeError("winrt failed")
        self.resumed.append(list(handles))
        self.playing.extend(handles)


def make(
    responses=None,
    which=lambda name: f"C:\\Windows\\System32\\{name}.exe",
    audio: FakeAudioEndpoint | None = None,
    media: FakeMediaBackend | None = None,
    vk_log: list[int] | None = None,
    vk_ok: bool = True,
    startfile_log: list[str] | None = None,
    app_paths: dict[str, str] | None = None,
    start_menu_dirs: list[Path] | None = None,
    apps_folder: dict[str, str] | None = None,
    windows: list[tuple[int, str, str]] | None = None,
    closed_hwnds: list[int] | None = None,
    trash_log: list[tuple[Path, int]] | None = None,
    trash_ok: bool = True,
    known_folder_map: dict[str, Path] | None = None,
    lock_log: list[str] | None = None,
    lock_ok: bool = True,
    sleep_log: list[str] | None = None,
    sleep_ok: bool = True,
    desktop_name: str | None = "Default",
    brightness_log: list[int] | None = None,
    brightness_result: bool | None = True,
    priority_log: list[int] | None = None,
    notify_log: list[tuple[str, str]] | None = None,
    notifier_ok: bool = False,
):
    rec = Recorder(responses)
    ep = audio if audio is not None else FakeAudioEndpoint()
    sent_vks = vk_log if vk_log is not None else []
    started = startfile_log if startfile_log is not None else []
    reg = app_paths or {}
    menu_dirs = start_menu_dirs if start_menu_dirs is not None else []
    win_list = windows if windows is not None else []
    closed = closed_hwnds if closed_hwnds is not None else []
    trashed = trash_log if trash_log is not None else []
    kf_map = known_folder_map or {}
    locks = lock_log if lock_log is not None else []
    sleeps = sleep_log if sleep_log is not None else []
    brights = brightness_log if brightness_log is not None else []
    priorities = priority_log if priority_log is not None else []
    notifs = notify_log if notify_log is not None else []

    def send_vk(vk: int) -> bool:
        sent_vks.append(vk)
        return vk_ok

    def startfile(target: str) -> None:
        started.append(target)

    def post_close(hwnd: int) -> bool:
        closed.append(hwnd)
        return True

    def trash_fn(path: Path, flags: int) -> bool:
        trashed.append((path, flags))
        return trash_ok

    def lock_fn() -> bool:
        locks.append("lock")
        return lock_ok

    def sleep_fn() -> bool:
        sleeps.append("sleep")
        return sleep_ok

    def brightness_fn(percent: int) -> bool | None:
        brights.append(percent)
        return brightness_result

    def set_priority_class(cls: int) -> bool:
        priorities.append(cls)
        return True

    def notifier(title: str, body: str) -> bool:
        notifs.append((title, body))
        return notifier_ok

    plat = WindowsPlatform(
        runner=rec.run,
        spawner=rec.spawn,
        which=which,
        audio_endpoint=lambda: ep,
        media_backend=lambda: media,
        send_vk=send_vk,
        startfile=startfile,
        app_path_lookup=lambda name: reg.get(name.lower()),
        start_menu_dirs=lambda: menu_dirs,
        apps_folder=lambda: apps_folder,
        enum_windows=lambda: win_list,
        post_close=post_close,
        trash_fn=trash_fn,
        known_folder_fn=lambda guid: kf_map.get(guid),
        lock_fn=lock_fn,
        sleep_fn=sleep_fn,
        input_desktop_name=lambda: desktop_name,
        brightness_fn=brightness_fn,
        set_priority_class=set_priority_class,
        notifier=notifier,
    )
    return plat, rec


def test_constructor_injects_runner_spawner_and_which():
    plat, rec = make()
    assert plat._run == rec.run
    assert plat._spawn == rec.spawn
    assert plat._which("notepad") == "C:\\Windows\\System32\\notepad.exe"


def test_default_runner_uses_create_no_window(monkeypatch):
    seen = {}

    def fake_run(args, **kwargs):
        seen["args"] = args
        seen["kwargs"] = kwargs
        return subprocess.CompletedProcess(args, 0, stdout="hi", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    cp = _default_runner(["echo", "hi"], 2.0)
    assert _ok(cp)
    assert seen["args"] == ["echo", "hi"]
    assert seen["kwargs"]["creationflags"] & subprocess.CREATE_NO_WINDOW
    assert seen["kwargs"]["timeout"] == 2.0


def test_default_runner_handles_missing_binary_and_timeout(monkeypatch):
    def raise_missing(*args, **kwargs):
        raise FileNotFoundError("no such binary")

    monkeypatch.setattr(subprocess, "run", raise_missing)
    assert _default_runner(["nonexistent"], 1.0) is None

    def raise_timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired(cmd=["slow"], timeout=1.0)

    monkeypatch.setattr(subprocess, "run", raise_timeout)
    assert _default_runner(["slow"], 1.0) is None


def test_default_spawner_uses_create_no_window_and_detaches(monkeypatch):
    seen = {}

    def fake_popen(args, **kwargs):
        seen["args"] = args
        seen["kwargs"] = kwargs
        return object()

    monkeypatch.setattr(subprocess, "Popen", fake_popen)
    assert _default_spawner(["notepad.exe"]) is True
    assert seen["args"] == ["notepad.exe"]
    assert seen["kwargs"]["creationflags"] & subprocess.CREATE_NO_WINDOW
    assert seen["kwargs"]["creationflags"] & subprocess.CREATE_NEW_PROCESS_GROUP
    assert seen["kwargs"]["stdin"] is subprocess.DEVNULL
    assert seen["kwargs"]["stdout"] is subprocess.DEVNULL
    assert seen["kwargs"]["stderr"] is subprocess.DEVNULL


def test_default_spawner_handles_errors(monkeypatch):
    def raise_perm(*args, **kwargs):
        raise PermissionError("denied")

    monkeypatch.setattr(subprocess, "Popen", raise_perm)
    assert _default_spawner(["blocked.exe"]) is False


def test_get_volume_reads_and_rounds_scalar():
    ep = FakeAudioEndpoint(scalar=0.446)
    plat, _ = make(audio=ep)
    assert plat.get_volume() == 45


def test_get_volume_returns_none_when_unavailable_or_error():
    plat_missing = WindowsPlatform(audio_endpoint=lambda: None)
    assert plat_missing.get_volume() is None

    plat_err, _ = make(audio=FakeAudioEndpoint(fail=True))
    assert plat_err.get_volume() is None


def test_set_volume_clamps_and_sets_scalar():
    ep = FakeAudioEndpoint()
    plat, _ = make(audio=ep)

    res_hi = plat.set_volume(150)
    assert res_hi.ok
    assert res_hi.data == {"volume": 100}
    assert ep.scalar == pytest.approx(1.0)

    res_lo = plat.set_volume(-10)
    assert res_lo.ok
    assert res_lo.data == {"volume": 0}
    assert ep.scalar == pytest.approx(0.0)

    res_mid = plat.set_volume(35)
    assert res_mid.ok
    assert res_mid.message == "Volume 35 percent"
    assert ep.scalar == pytest.approx(0.35)


def test_set_volume_fails_gracefully_without_endpoint():
    plat_missing = WindowsPlatform(audio_endpoint=lambda: None)
    assert not plat_missing.set_volume(50).ok

    plat_err, _ = make(audio=FakeAudioEndpoint(fail=True))
    assert not plat_err.set_volume(50).ok


def test_set_mute_toggles_and_handles_errors():
    ep = FakeAudioEndpoint(muted=0)
    plat, _ = make(audio=ep)

    r1 = plat.set_mute(True)
    assert r1.ok and r1.message == "Muted"
    assert ep.muted == 1

    r2 = plat.set_mute(False)
    assert r2.ok and r2.message == "Unmuted"
    assert ep.muted == 0

    plat_missing = WindowsPlatform(audio_endpoint=lambda: None)
    assert not plat_missing.set_mute(True).ok

    plat_err, _ = make(audio=FakeAudioEndpoint(fail=True))
    assert not plat_err.set_mute(True).ok


def test_media_key_prefers_winrt_and_falls_back_to_vk():
    media = FakeMediaBackend(key_ok=True)
    vks: list[int] = []
    plat, _ = make(media=media, vk_log=vks)
    assert plat.media_key(MediaKey.NEXT).ok
    assert media.keys == [MediaKey.NEXT]
    assert vks == []

    # When winrt is unavailable, fall back to VK_MEDIA_*
    vks2: list[int] = []
    plat_vk, _ = make(media=None, vk_log=vks2)
    assert plat_vk.media_key(MediaKey.PREVIOUS).ok
    assert vks2 == [_VK_MEDIA[MediaKey.PREVIOUS]]

    # When VK send also fails, return ActionResult.fail
    plat_fail, _ = make(media=None, vk_ok=False)
    assert not plat_fail.media_key(MediaKey.STOP).ok


def test_pause_and_resume_media_via_winrt_only_resumes_playing():
    media = FakeMediaBackend(playing=["Spotify.exe", "Brave.exe"])
    vks: list[int] = []
    plat, rec = make(media=media, vk_log=vks)

    handles = plat.pause_media_for_listening()
    assert handles == ["Spotify.exe", "Brave.exe"]
    assert vks == []
    assert rec.calls == []

    plat.resume_media(handles)
    assert media.resumed == [["Spotify.exe", "Brave.exe"]]
    assert vks == []


def test_pause_and_resume_media_via_powershell_gsmtc():
    vks: list[int] = []
    plat, rec = make(
        responses={("powershell", "-NoProfile"): ("Spotify.exe\n", 0)},
        media=None,
        vk_log=vks,
    )
    handles = plat.pause_media_for_listening()
    assert handles == ["Spotify.exe"]
    assert vks == []
    assert rec.calls[0][0] == "powershell"
    assert "-EncodedCommand" in rec.calls[0]

    plat.resume_media(handles)
    assert len(rec.calls) == 2
    assert rec.calls[1][0] == "powershell"
    assert vks == []


def test_pause_media_nothing_playing_does_not_send_vk():
    vks: list[int] = []
    plat, _ = make(
        responses={("powershell", "-NoProfile"): ("", 0)},
        media=None,
        vk_log=vks,
    )
    assert plat.pause_media_for_listening() == []
    assert vks == []


def test_pause_and_resume_media_falls_back_to_vk_play_pause():
    vks: list[int] = []
    plat, _ = make(
        responses={("powershell", "-NoProfile"): ("", 1)},
        media=None,
        vk_log=vks,
    )
    handles = plat.pause_media_for_listening()
    assert handles == [_FALLBACK_MEDIA_HANDLE]
    assert vks == [_VK_MEDIA[MediaKey.PLAY_PAUSE]]

    plat.resume_media(handles)
    assert vks == [_VK_MEDIA[MediaKey.PLAY_PAUSE], _VK_MEDIA[MediaKey.PLAY_PAUSE]]


def test_resume_media_empty_handles_is_noop():
    media = FakeMediaBackend()
    vks: list[int] = []
    plat, rec = make(media=media, vk_log=vks)
    plat.resume_media([])
    assert media.resumed == []
    assert rec.calls == []
    assert vks == []


def test_open_app_handles_chrome_via_app_paths():
    chrome_exe = r"C:\Program Files\Google\Chrome\Application\chrome.exe"
    plat, rec = make(which=lambda _n: None, app_paths={"chrome": chrome_exe})
    res = plat.open_app("chrome")
    assert res.ok
    assert rec.spawned == [[chrome_exe]]


def test_open_app_handles_firefox_via_start_menu_lnk(tmp_path: Path):
    lnk = tmp_path / "Mozilla Firefox.lnk"
    lnk.write_bytes(b"fake-lnk")
    started: list[str] = []
    plat, rec = make(
        which=lambda _n: None,
        startfile_log=started,
        start_menu_dirs=[tmp_path],
    )
    res = plat.open_app("firefox")
    assert res.ok
    assert started == [str(lnk)]
    assert rec.spawned == []


def test_open_app_handles_calculator_uwp_via_apps_folder():
    plat, rec = make(which=lambda _n: None)
    res = plat.open_app("calculator")
    assert res.ok
    assert rec.spawned == [
        ["explorer.exe", r"shell:AppsFolder\Microsoft.WindowsCalculator_8wekyb3d8bbwe!App"]
    ]


def test_open_app_handles_store_app_from_apps_folder():
    plat, rec = make(
        which=lambda _n: None,
        apps_folder={"Spotify": r"shell:AppsFolder\SpotifyAB.SpotifyMusic_zpdnekdrzrea0!Spotify"},
    )
    res = plat.open_app("spotify")
    assert res.ok
    assert rec.spawned == [
        ["explorer.exe", r"shell:AppsFolder\SpotifyAB.SpotifyMusic_zpdnekdrzrea0!Spotify"]
    ]


def test_open_app_handles_notepad_via_path():
    plat, rec = make(
        which=lambda name: r"C:\Windows\System32\notepad.exe" if name == "notepad" else None
    )
    res = plat.open_app("notepad")
    assert res.ok
    assert rec.spawned == [[r"C:\Windows\System32\notepad.exe"]]


def test_open_app_unknown_returns_fail():
    plat, rec = make(responses={("powershell", "-NoProfile"): ("[]", 0)}, which=lambda _n: None)
    res = plat.open_app("nonexistent_app_xyz")
    assert not res.ok
    assert rec.spawned == []


def test_close_app_posts_wm_close_to_matching_windows_and_uwp():
    windows = [
        (101, "chrome", "GitHub - Google Chrome"),
        (102, "chrome", "Docs - Google Chrome"),
        (201, "firefox", "Mozilla Firefox"),
        (301, "applicationframehost", "Calculator"),
        (302, "applicationframehost", "Settings"),
    ]
    closed: list[int] = []
    plat, _ = make(windows=windows, closed_hwnds=closed)

    res = plat.close_app("chrome")
    assert res.ok and res.data == {"windows": 2}
    assert closed == [101, 102]

    closed.clear()
    res_calc = plat.close_app("calculator")
    assert res_calc.ok and res_calc.data == {"windows": 1}
    assert closed == [301]

    closed.clear()
    res_missing = plat.close_app("notepad")
    assert not res_missing.ok
    assert closed == []


def test_list_installed_apps_merges_start_menu_and_store_apps(tmp_path: Path):
    (tmp_path / "Google Chrome.lnk").write_bytes(b"x")
    (tmp_path / "Uninstall Chrome.lnk").write_bytes(b"x")
    store_json = json.dumps(
        [
            {"Name": "Calculator", "AppID": "Microsoft.WindowsCalculator_8wekyb3d8bbwe!App"},
            {"Name": "Google Chrome", "AppID": "Chrome"},
        ]
    )
    plat, _ = make(
        responses={("powershell", "-NoProfile"): (store_json, 0)},
        start_menu_dirs=[tmp_path],
    )
    apps = plat.list_installed_apps()
    assert apps["Google Chrome"] == str(tmp_path / "Google Chrome.lnk")
    assert apps["Calculator"] == r"shell:AppsFolder\Microsoft.WindowsCalculator_8wekyb3d8bbwe!App"
    assert "Uninstall Chrome" not in apps


def test_open_path_uses_startfile_and_checks_exists(tmp_path: Path):
    f = tmp_path / "notes.txt"
    f.write_text("hello", encoding="utf-8")
    started: list[str] = []
    plat, _ = make(startfile_log=started)

    assert plat.open_path(f).ok
    assert started == [str(f)]

    started.clear()
    assert not plat.open_path(tmp_path / "missing.txt").ok
    assert started == []


def test_open_url_allows_http_https_only():
    started: list[str] = []
    plat, _ = make(startfile_log=started)

    assert plat.open_url("https://example.com").ok
    assert plat.open_url("http://example.com/a").ok
    assert started == ["https://example.com", "http://example.com/a"]

    started.clear()
    for bad in ("file:///C:/Windows/win.ini", "javascript:alert(1)", "cmd.exe", "ftp://host/x"):
        assert not plat.open_url(bad).ok
    assert started == []


def test_move_to_trash_uses_fof_allowundo_never_permanent_delete(tmp_path: Path):
    f = tmp_path / "draft.txt"
    f.write_text("x", encoding="utf-8")
    trashed: list[tuple[Path, int]] = []
    plat, _ = make(trash_log=trashed)

    res = plat.move_to_trash(f)
    assert res.ok
    assert len(trashed) == 1
    assert trashed[0][0] == f.resolve()
    assert trashed[0][1] & _FOF_ALLOWUNDO

    # Missing file never invokes trash_fn
    trashed.clear()
    assert not plat.move_to_trash(tmp_path / "nope.txt").ok
    assert trashed == []

    # Default helper refuses calls without FOF_ALLOWUNDO
    with pytest.raises(ValueError, match="FOF_ALLOWUNDO"):
        _default_move_to_trash(f, 0)


def test_known_folders_respects_onedrive_redirection_and_fallbacks():
    onedrive_docs = Path(r"C:\Users\Test\OneDrive\Documents")
    onedrive_desk = Path(r"C:\Users\Test\OneDrive\Desktop")
    plat, _ = make(
        known_folder_map={
            _KNOWN_FOLDER_GUIDS["documents"]: onedrive_docs,
            _KNOWN_FOLDER_GUIDS["desktop"]: onedrive_desk,
        }
    )
    folders = plat.known_folders()
    assert folders["home"] == Path.home()
    assert folders["documents"] == onedrive_docs
    assert folders["desktop"] == onedrive_desk
    assert folders["downloads"] == Path.home() / "Downloads"
    assert set(folders) == {
        "home",
        "desktop",
        "documents",
        "downloads",
        "music",
        "pictures",
        "videos",
    }


def test_power_actions_all_faked():
    locks: list[str] = []
    sleeps: list[str] = []
    plat, rec = make(lock_log=locks, sleep_log=sleeps)

    assert plat.power(PowerAction.LOCK).ok
    assert locks == ["lock"]

    assert plat.power(PowerAction.SLEEP).ok
    assert sleeps == ["sleep"]

    assert plat.power(PowerAction.SHUTDOWN).ok
    assert rec.calls[-1] == ["shutdown", "/s", "/t", "0"]

    assert plat.power(PowerAction.RESTART).ok
    assert rec.calls[-1] == ["shutdown", "/r", "/t", "0"]

    assert plat.power(PowerAction.LOGOUT).ok
    assert rec.calls[-1] == ["shutdown", "/l"]


def test_power_actions_report_failures():
    plat_fail, _ = make(
        responses={("shutdown", "/s"): ("", 1)},
        lock_ok=False,
        sleep_ok=False,
    )
    assert not plat_fail.power(PowerAction.LOCK).ok
    assert not plat_fail.power(PowerAction.SLEEP).ok
    assert not plat_fail.power(PowerAction.SHUTDOWN).ok


def test_is_screen_locked_detects_default_winlogon_and_denied():
    plat_unlocked, _ = make(desktop_name="Default")
    assert plat_unlocked.is_screen_locked() is False

    plat_winlogon, _ = make(desktop_name="Winlogon")
    assert plat_winlogon.is_screen_locked() is True

    plat_denied, _ = make(desktop_name=None)
    assert plat_denied.is_screen_locked() is True


def test_set_brightness_clamps_and_fails_gracefully_on_desktop():
    levels: list[int] = []
    plat, _ = make(brightness_log=levels, brightness_result=True)
    r_hi = plat.set_brightness(150)
    r_lo = plat.set_brightness(0)
    assert r_hi.ok and r_hi.data == {"brightness": 100}
    assert r_lo.ok and r_lo.data == {"brightness": 1}
    assert levels == [100, 1]

    # Desktop monitor without WMI brightness support fails gracefully
    plat_desktop, _ = make(brightness_result=False)
    assert not plat_desktop.set_brightness(50).ok

    # When COM helper returns None, falls back to PowerShell WMI via runner
    plat_ps, rec = make(
        responses={("powershell", "-NoProfile"): ("OK\n", 0)},
        brightness_result=None,
    )
    assert plat_ps.set_brightness(70).ok
    assert rec.calls[0][0] == "powershell"

    plat_ps_fail, _ = make(
        responses={("powershell", "-NoProfile"): ("", 1)},
        brightness_result=None,
    )
    assert not plat_ps_fail.set_brightness(70).ok


def test_set_self_priority_uses_below_and_above_normal_only():
    classes: list[int] = []
    plat, _ = make(priority_log=classes)

    plat.set_self_priority(Priority.BACKGROUND)
    plat.set_self_priority(Priority.ACTIVE)
    assert classes == [_BELOW_NORMAL_PRIORITY_CLASS, _ABOVE_NORMAL_PRIORITY_CLASS]

    # Never allows HIGH (0x80) or REALTIME (0x100)
    with pytest.raises(ValueError, match="Disallowed priority class"):
        _default_set_priority_class(0x00000080)
    with pytest.raises(ValueError, match="Disallowed priority class"):
        _default_set_priority_class(0x00000100)


def test_notify_prefers_winrt_and_falls_back_to_hidden_powershell():
    notifs: list[tuple[str, str]] = []
    plat_winrt, rec_winrt = make(notify_log=notifs, notifier_ok=True)
    plat_winrt.notify("Vela", "Volume 50 percent")
    assert notifs == [("Vela", "Volume 50 percent")]
    assert rec_winrt.spawned == []

    # Fallback spawns hidden PowerShell toast/balloon with EncodedCommand
    notifs2: list[tuple[str, str]] = []
    plat_ps, rec_ps = make(notify_log=notifs2, notifier_ok=False)
    plat_ps.notify("Vela <Test>", "A & B")
    assert notifs2 == [("Vela <Test>", "A & B")]
    assert len(rec_ps.spawned) == 1
    assert rec_ps.spawned[0][0] == "powershell"
    assert "-EncodedCommand" in rec_ps.spawned[0]

    # XML escaping prevents malformed toast payloads
    xml = _toast_xml("A <B>", "C & D")
    assert "A &lt;B&gt;" in xml
    assert "C &amp; D" in xml


@pytest.mark.live
def test_live_default_runner_executes_hidden_python():
    cp = _default_runner([sys.executable, "-c", "print('vela-ok')"], 5.0)
    assert _ok(cp)
    assert cp is not None and cp.stdout.strip() == "vela-ok"


@pytest.mark.live
def test_live_get_volume_reads_master_volume():
    vol = WindowsPlatform().get_volume()
    assert vol is None or (0 <= vol <= 100)


@pytest.mark.live
def test_live_gsmtc_session_manager_reachable():
    script = _GSMTC_PREAMBLE + "Write-Output $mgr.GetSessions().Count\n"
    cp = _default_runner(_ps_encoded(script), 5.0)
    assert _ok(cp)
    assert cp is not None and cp.stdout.strip().isdigit()


@pytest.mark.live
def test_live_list_installed_apps_finds_standard_windows_apps():
    apps = WindowsPlatform().list_installed_apps()
    assert len(apps) > 0
    lower_names = {k.lower() for k in apps}
    assert "calculator" in lower_names or "notepad" in lower_names


@pytest.mark.live
def test_live_known_folders_resolves_real_windows_paths():
    folders = WindowsPlatform().known_folders()
    expected = {"home", "desktop", "documents", "downloads", "music", "pictures", "videos"}
    assert expected.issubset(folders.keys())
    assert folders["home"].is_dir()
    assert folders["documents"].is_dir()


@pytest.mark.live
def test_live_is_screen_locked_reads_active_desktop():
    locked = WindowsPlatform().is_screen_locked()
    assert isinstance(locked, bool)
    assert locked is False


@pytest.mark.live
def test_live_set_self_priority_switches_and_restores():
    kernel32 = ctypes.windll.kernel32
    kernel32.GetCurrentProcess.restype = ctypes.c_void_p
    kernel32.GetPriorityClass.argtypes = [ctypes.c_void_p]
    kernel32.GetPriorityClass.restype = ctypes.c_uint32
    kernel32.SetPriorityClass.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    proc = kernel32.GetCurrentProcess()
    original = kernel32.GetPriorityClass(proc)
    plat = WindowsPlatform()
    try:
        plat.set_self_priority(Priority.BACKGROUND)
        assert kernel32.GetPriorityClass(proc) == _BELOW_NORMAL_PRIORITY_CLASS
        plat.set_self_priority(Priority.ACTIVE)
        assert kernel32.GetPriorityClass(proc) == _ABOVE_NORMAL_PRIORITY_CLASS
    finally:
        kernel32.SetPriorityClass(proc, original)
