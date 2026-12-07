"""Tests for app-level theme and startup update-check settings."""

import json

import pytest

from sfl import config, paths, prefs
from sfl.api import Api
from sfl.services import firearms, settings


@pytest.fixture(autouse=True)
def reset_themes(monkeypatch):
    monkeypatch.setattr(config, "THEMES", ("dark", "light"))


def _use_pref_path(monkeypatch, tmp_path):
    pref_path = tmp_path / "simple_firearm_logbook.pref"
    monkeypatch.setattr(paths, "_pref_path", lambda: str(pref_path))
    return pref_path


def test_set_allowed_themes_default_is_stored_and_returned():
    assert settings.set_allowed_themes(("dark", "light")) == ("dark", "light")
    assert config.THEMES == ("dark", "light")


def test_set_allowed_themes_adds_dark_before_custom_themes():
    assert settings.set_allowed_themes(("light", "ocean")) == ("dark", "light", "ocean")
    assert config.THEMES == ("dark", "light", "ocean")


@pytest.mark.parametrize("themes", ["dark", None, ("Dark",), ("bad theme",), (3,), ("x" * 40,)])
def test_set_allowed_themes_rejects_invalid_values_without_changing_allowlist(themes):
    before = config.THEMES

    with pytest.raises(ValueError):
        settings.set_allowed_themes(themes)

    assert config.THEMES == before


def test_set_allowed_themes_drops_duplicates_in_first_seen_order():
    assert settings.set_allowed_themes(("dark", "light", "light")) == ("dark", "light")


def test_save_theme_accepts_only_default_allowlist_entries(monkeypatch, tmp_path):
    pref_path = _use_pref_path(monkeypatch, tmp_path)
    assert settings.save_theme(lambda _: None, "light") == {"ok": True}
    original = pref_path.read_bytes()

    for theme in ("ocean", None, 5):
        assert settings.save_theme(lambda _: None, theme) == {"ok": False}
        assert pref_path.read_bytes() == original


def test_extra_theme_round_trips(monkeypatch, tmp_path):
    _use_pref_path(monkeypatch, tmp_path)
    settings.set_allowed_themes(("dark", "light", "ocean"))

    assert settings.save_theme(lambda _: None, "ocean") == {"ok": True}
    assert settings.get_theme() == "ocean"


def test_unknown_saved_theme_uses_dark_without_rewriting_prefs(monkeypatch, tmp_path):
    pref_path = _use_pref_path(monkeypatch, tmp_path)
    original = b'{"theme": "ocean", "geometry": {"x": 10}}'
    pref_path.write_bytes(original)

    assert settings.get_theme() == "dark"
    assert pref_path.read_bytes() == original


@pytest.mark.parametrize("value", [0, "false", None])
def test_startup_check_defaults_to_on_for_missing_or_invalid_prefs(monkeypatch, tmp_path, value):
    pref_path = _use_pref_path(monkeypatch, tmp_path)
    pref_path.write_text(json.dumps({"startup_update_check": value}), encoding="utf-8")

    assert settings._load_startup_check() is True


def test_startup_check_defaults_to_on_without_a_prefs_file(monkeypatch, tmp_path):
    _use_pref_path(monkeypatch, tmp_path)

    assert settings._load_startup_check() is True


def test_startup_check_round_trips(monkeypatch, tmp_path):
    _use_pref_path(monkeypatch, tmp_path)

    assert settings.save_startup_check(lambda _: None, False) == {"ok": True, "on": False}
    assert settings._load_startup_check() is False
    assert settings.save_startup_check(lambda _: None, True) == {"ok": True, "on": True}
    assert settings._load_startup_check() is True


@pytest.mark.parametrize("value", [0, 1, "false", None])
def test_startup_check_rejects_invalid_values_without_writing(monkeypatch, tmp_path, value):
    pref_path = _use_pref_path(monkeypatch, tmp_path)
    original = b'{"theme": "light"}'
    pref_path.write_bytes(original)

    result = settings.save_startup_check(lambda _: None, value)

    assert result["ok"] is False
    assert "error" in result
    assert pref_path.read_bytes() == original


def test_save_startup_check_preserves_other_preferences(monkeypatch, tmp_path):
    pref_path = _use_pref_path(monkeypatch, tmp_path)
    geometry = {"x": 10, "y": 20}
    pref_path.write_text(json.dumps({"theme": "light", "geometry": geometry}), encoding="utf-8")

    assert settings.save_startup_check(lambda _: None, False) == {"ok": True, "on": False}
    assert json.loads(pref_path.read_text(encoding="utf-8")) == {
        "theme": "light",
        "geometry": geometry,
        "startup_update_check": False,
    }


def test_save_startup_check_reports_save_failure(monkeypatch, tmp_path):
    _use_pref_path(monkeypatch, tmp_path)
    logged = []
    monkeypatch.setattr(prefs, "save_prefs", lambda *_: False)

    assert settings.save_startup_check(logged.append, False) == {
        "ok": False,
        "error": "Couldn't save the setting.",
    }
    assert logged == ["Could not save startup update check setting"]


def test_get_config_includes_theme_allowlist_and_startup_check(monkeypatch, tmp_path):
    _use_pref_path(monkeypatch, tmp_path)
    settings.set_allowed_themes(("light", "ocean"))
    assert settings.save_startup_check(lambda _: None, False) == {"ok": True, "on": False}

    result = firearms.get_config(lambda _: None)

    assert result["themes"] == ["dark", "light", "ocean"]
    assert result["startup_update_check"] is False


def test_api_delegates_save_startup_check(monkeypatch, tmp_path):
    _use_pref_path(monkeypatch, tmp_path)
    api = object.__new__(Api)
    api._log = lambda _: None

    assert api.save_startup_check(False) == {"ok": True, "on": False}
