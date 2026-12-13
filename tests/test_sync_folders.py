"""Tests for cloud-sync folder advice."""

import json

import pytest

from sfl.services import sync_folders


@pytest.mark.parametrize("variable", ["OneDrive", "OneDriveConsumer", "OneDriveCommercial"])
def test_onedrive_env_detected(tmp_path, variable):
    root = tmp_path / "OneDrive"
    inside = root / "C&R"
    inside.mkdir(parents=True)

    assert sync_folders.in_known_sync_folder([str(inside)], {variable: str(root)}) is True


@pytest.mark.parametrize("variable, account", [("APPDATA", "personal"), ("LOCALAPPDATA", "business")])
def test_dropbox_info_json_detected(tmp_path, variable, account):
    app_data = tmp_path / variable
    info_folder = app_data / "Dropbox"
    info_folder.mkdir(parents=True)
    root = tmp_path / f"dropbox-{account}"
    inside = root / "C&R"
    inside.mkdir(parents=True)
    (info_folder / "info.json").write_text(json.dumps({account: {"path": str(root)}}), encoding="utf-8")

    assert sync_folders.in_known_sync_folder([str(inside)], {variable: str(app_data)}) is True


@pytest.mark.parametrize("name", ["Google Drive", "My Drive"])
def test_google_drive_user_folders_detected(tmp_path, name):
    root = tmp_path / name
    inside = root / "C&R"
    inside.mkdir(parents=True)

    assert sync_folders.in_known_sync_folder([str(inside)], {"USERPROFILE": str(tmp_path)}) is True


def test_google_drive_letter_detected(tmp_path, monkeypatch):
    root = tmp_path / "Z My Drive"
    inside = root / "C&R"
    inside.mkdir(parents=True)
    monkeypatch.setattr(sync_folders, "candidate_drive_roots", lambda _paths: [str(root)])

    assert sync_folders.in_known_sync_folder([str(inside)], {}) is True


def test_drive_roots_only_for_checked_drives():
    roots = sync_folders.candidate_drive_roots([None, "D:\\Logbook\\CR Backups", "E:\\Other"])

    assert roots == ["D:\\My Drive", "E:\\My Drive"]


def test_unrelated_folder_not_detected(tmp_path):
    root = tmp_path / "OneDrive"
    sibling = tmp_path / "OneDrive2" / "C&R"
    root.mkdir()
    sibling.mkdir(parents=True)

    assert sync_folders.in_known_sync_folder([str(sibling)], {"OneDrive": str(root)}) is False


def test_missing_roots_and_bad_info_json(tmp_path):
    app_data = tmp_path / "AppData"
    info_folder = app_data / "Dropbox"
    info_folder.mkdir(parents=True)
    (info_folder / "info.json").write_text("not json", encoding="utf-8")

    assert sync_folders.in_known_sync_folder(
        [str(tmp_path / "unrelated")],
        {"OneDrive": str(tmp_path / "missing"), "APPDATA": str(app_data)},
    ) is False


def test_none_paths_skipped(tmp_path):
    root = tmp_path / "OneDrive"
    inside = root / "C&R"
    inside.mkdir(parents=True)
    env = {"OneDrive": str(root)}

    assert sync_folders.in_known_sync_folder([None, str(inside)], env) is True
    assert sync_folders.in_known_sync_folder([None], env) is False
