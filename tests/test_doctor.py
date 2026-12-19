"""Tests for `vela doctor` CLI behavior (encoding and device-name handling)."""

from __future__ import annotations

import io
import sys
import types

from vela.__main__ import doctor


def test_doctor_handles_unicode_and_crlf_device_names(monkeypatch):
    fake_sd = types.ModuleType("sounddevice")
    fake_sd.query_devices = lambda: [
        {
            "name": "Headset (@System32\\bthhfenum.sys\r\n;(MOTIF \u2161))",
            "max_input_channels": 1,
            "default_samplerate": 16000.0,
        },
        {
            "name": "Output Only",
            "max_input_channels": 0,
            "default_samplerate": 48000.0,
        },
    ]
    monkeypatch.setitem(sys.modules, "sounddevice", fake_sd)

    raw = io.BytesIO()
    cp1252_out = io.TextIOWrapper(raw, encoding="cp1252", errors="strict")
    monkeypatch.setattr(sys, "stdout", cp1252_out)

    assert doctor() == 0
    cp1252_out.flush()
    text = raw.getvalue().decode("cp1252")
    assert "Input devices:" in text
    assert "[0] Headset (@System32\\bthhfenum.sys ;(MOTIF ?))  (16000 Hz)" in text
    assert "Output Only" not in text
