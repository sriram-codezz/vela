"""LinuxPlatform builds the right commands. Nothing real is executed."""

import subprocess
from pathlib import Path

from vela.platform import MediaKey, PowerAction
from vela.platform.linux import LinuxPlatform


class Recorder:
    def __init__(self, responses=None):
        self.calls = []
        self.spawned = []
        self.responses = responses or {}

    def run(self, args, timeout):
        self.calls.append(list(args))
        out, code = self.responses.get(tuple(args[:2]), ("", 0))
        return subprocess.CompletedProcess(list(args), code, stdout=out, stderr="")

    def spawn(self, args):
        self.spawned.append(list(args))
        return True


def make(responses=None, which=lambda name: f"/usr/bin/{name}"):
    rec = Recorder(responses)
    return LinuxPlatform(runner=rec.run, spawner=rec.spawn, which=which), rec


def test_set_volume_clamps_and_uses_wpctl():
    plat, rec = make()
    assert plat.set_volume(150).ok
    assert rec.calls[0] == ["wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@", "1.00"]


def test_get_volume_parses_wpctl():
    plat, _ = make({("wpctl", "get-volume"): ("Volume: 0.45 [MUTED]\n", 0)})
    assert plat.get_volume() == 45


def test_media_keys():
    plat, rec = make()
    plat.media_key(MediaKey.NEXT)
    assert rec.calls[-1] == ["playerctl", "next"]


def test_pause_only_playing_players_and_resume_them():
    responses = {("playerctl", "-l"): ("spotify\nfirefox.instance1\n", 0)}
    plat, rec = make(responses)

    def run(args, timeout):
        rec.calls.append(list(args))
        if args[:2] == ["playerctl", "-l"]:
            out = "spotify\nfirefox.instance1\n"
        elif args[-1] == "status":
            out = "Playing" if args[2] == "spotify" else "Paused"
        else:
            out = ""
        return subprocess.CompletedProcess(list(args), 0, stdout=out, stderr="")

    plat._run = run
    assert plat.pause_media_for_listening() == ["spotify"]
    plat.resume_media(["spotify"])
    assert rec.calls[-1] == ["playerctl", "-p", "spotify", "play"]


def test_open_url_rejects_non_http():
    plat, rec = make()
    assert not plat.open_url("file:///etc/passwd").ok
    assert not rec.spawned


def test_trash_uses_gio_never_rm(tmp_path: Path):
    f = tmp_path / "old-report.pdf"
    f.write_text("x")
    plat, rec = make()
    assert plat.move_to_trash(f).ok
    assert rec.calls == [["gio", "trash", str(f)]]


def test_close_app_matches_wm_class():
    wm = (
        "0x01 0 Navigator.firefox host Mozilla Firefox\n"
        "0x02 0 gnome-calculator.Gnome-calculator host Calc\n"
    )
    plat, rec = make({("wmctrl", "-l"): (wm, 0)})
    assert plat.close_app("firefox").ok
    assert ["wmctrl", "-i", "-c", "0x01"] in rec.calls
    assert ["wmctrl", "-i", "-c", "0x02"] not in rec.calls


def test_lock_falls_back_when_loginctl_fails():
    plat, rec = make({("loginctl", "lock-session"): ("", 1)})
    assert plat.power(PowerAction.LOCK).ok
    assert rec.calls[-1] == ["cinnamon-screensaver-command", "-l"]
