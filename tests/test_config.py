from vela.config import load_config


def test_defaults_load():
    cfg = load_config()
    assert cfg["speech"]["reply_language"] == "en"
    assert cfg["llm"]["shell_commands"] is False
    assert cfg["owner"]["voiceprint_required_for_risky"] is True


def test_user_file_overrides(tmp_path):
    user = tmp_path / "config.toml"
    user.write_text("[wake]\nthreshold = 0.8\n", encoding="utf-8")
    cfg = load_config(user)
    assert cfg["wake"]["threshold"] == 0.8
    assert cfg["wake"]["model"] == "hey_jarvis"  # untouched default kept
