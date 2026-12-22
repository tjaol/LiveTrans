import json

from livetrans.config import Settings


def test_defaults_translation_off(tmp_path):
    s = Settings(tmp_path)
    assert s.get("auto_translate") is False
    assert "settings_version" not in s.public()


def test_v1_migration_turns_auto_translate_off_and_fixes_model(tmp_path):
    (tmp_path / "settings.json").write_text(
        json.dumps({"auto_translate": True, "chatgpt_model": "gpt-5.1-codex-mini", "model": "my-model"}), "utf-8"
    )
    s = Settings(tmp_path)
    assert s.get("auto_translate") is False
    assert s.get("chatgpt_model") == "gpt-6-luna"
    assert s.get("model") == "my-model"
    saved = json.loads((tmp_path / "settings.json").read_text("utf-8"))
    assert saved["settings_version"] == 3 and saved["auto_translate"] is False


def test_v2_keeps_user_choice_and_raises_old_default_cache(tmp_path):
    (tmp_path / "settings.json").write_text(json.dumps({"auto_translate": True, "cache_max": 50000, "settings_version": 2}), "utf-8")
    s = Settings(tmp_path)
    assert s.get("auto_translate") is True
    assert s.get("cache_max") == 200000


def test_v3_keeps_custom_cache_size(tmp_path):
    (tmp_path / "settings.json").write_text(json.dumps({"cache_max": 50000, "settings_version": 3}), "utf-8")
    assert Settings(tmp_path).get("cache_max") == 50000


def test_internal_keys_not_user_settable(tmp_path):
    s = Settings(tmp_path)
    assert s.update({"settings_version": 1, "extension_id": "x"}) == ["settings_version", "extension_id"]


def test_default_home_per_platform(monkeypatch, tmp_path):
    import sys
    from pathlib import Path

    from livetrans.config import default_home
    monkeypatch.delenv("LIVETRANS_HOME", raising=False)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setattr(sys, "platform", "darwin")
    assert default_home() == tmp_path / "Library" / "Application Support" / "LiveTrans"
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setenv("APPDATA", str(tmp_path / "Roaming"))
    assert default_home() == tmp_path / "Roaming" / "LiveTrans"
    monkeypatch.setattr(sys, "platform", "linux")
    assert default_home() == tmp_path / ".livetrans"
    monkeypatch.setenv("LIVETRANS_HOME", str(tmp_path / "x"))
    assert default_home() == tmp_path / "x"
