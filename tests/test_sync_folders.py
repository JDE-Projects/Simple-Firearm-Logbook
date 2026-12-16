"""Tests for cloud-sync folder advice."""

import json
import os

import pytest

from sfl.services import sync_folders


class FakeKey:
    def __init__(self, subkeys=None, values=None):
        self.subkeys = subkeys or {}
        self.values = values or {}

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False


class FakeWinreg:
    """Stands in for winreg with an in-memory HKEY_CURRENT_USER."""

    HKEY_CURRENT_USER = "HKCU"

    def __init__(self, tree):
        self.tree = tree

    def OpenKey(self, parent, name):
        key = self.tree if parent == self.HKEY_CURRENT_USER else parent
        for part in name.split("\\"):
            if part not in key.subkeys:
                raise FileNotFoundError(name)
            key = key.subkeys[part]
        return key

    def EnumKey(self, key, index):
        names = list(key.subkeys)
        if index >= len(names):
            raise OSError("no more keys")
        return names[index]

    def QueryValueEx(self, key, name):
        if name not in key.values:
            raise FileNotFoundError(name)
        return key.values[name], 1


def onedrive_tree(accounts):
    return FakeKey({"Software": FakeKey({"Microsoft": FakeKey({"OneDrive": FakeKey({"Accounts": FakeKey(accounts)})})})})


@pytest.fixture(autouse=True)
def no_real_registry(monkeypatch):
    monkeypatch.setattr(sync_folders, "winreg", FakeWinreg(FakeKey()))


def test_onedrive_registry_detected_without_env(tmp_path, monkeypatch):
    root = tmp_path / "OneDrive"
    inside = root / "C&R"
    inside.mkdir(parents=True)
    accounts = {"Personal": FakeKey(values={"UserFolder": str(root)})}
    monkeypatch.setattr(sync_folders, "winreg", FakeWinreg(onedrive_tree(accounts)))

    assert sync_folders.in_known_sync_folder([str(inside)], {}) is True


def test_onedrive_registry_reads_every_account(monkeypatch):
    accounts = {
        "Personal": FakeKey(values={"UserFolder": "C:\\Users\\A\\OneDrive"}),
        "Business1": FakeKey(values={"UserFolder": "C:\\Users\\A\\OneDrive - Org"}),
        "Business2": FakeKey(),
        "Odd": FakeKey(values={"UserFolder": 7}),
    }
    monkeypatch.setattr(sync_folders, "winreg", FakeWinreg(onedrive_tree(accounts)))

    assert sync_folders._onedrive_registry_roots() == ["C:\\Users\\A\\OneDrive", "C:\\Users\\A\\OneDrive - Org"]


def test_onedrive_registry_missing_or_unavailable(monkeypatch):
    assert sync_folders._onedrive_registry_roots() == []
    monkeypatch.setattr(sync_folders, "winreg", None)
    assert sync_folders._onedrive_registry_roots() == []


def test_onedrive_registry_not_signed_in_not_detected(tmp_path, monkeypatch):
    leftover = tmp_path / "OneDrive" / "C&R"
    leftover.mkdir(parents=True)
    monkeypatch.setattr(sync_folders, "winreg", FakeWinreg(onedrive_tree({})))

    assert sync_folders.in_known_sync_folder([str(leftover)], {"USERPROFILE": str(tmp_path)}) is False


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


def test_drive_roots_only_for_checked_drives(monkeypatch):
    probed = []

    def label(drive_root):
        probed.append(drive_root)
        return "Google Drive"

    monkeypatch.setattr(sync_folders, "_volume_label", label)
    roots = sync_folders.candidate_drive_roots([None, "D:\\Logbook\\CR Backups", "E:\\Other"])

    assert probed == ["D:\\", "E:\\"]
    assert roots == ["D:\\", "E:\\"]


@pytest.mark.parametrize("label", ["Google Drive", "GOOGLE DRIVE"])
@pytest.mark.parametrize("path", ["G:\\My Drive\\C&R", "G:\\Mi unidad\\C&R", "G:\\Shared drives\\Team\\C&R"])
def test_whole_google_drive_drive_counts(monkeypatch, label, path):
    monkeypatch.setattr(sync_folders, "_volume_label", lambda _root: label)

    assert sync_folders.candidate_drive_roots([path]) == ["G:\\"]


@pytest.mark.parametrize("label", ["Data", "", None, "My Google Drive backup"])
def test_ordinary_drive_my_drive_not_counted(monkeypatch, label):
    monkeypatch.setattr(sync_folders, "_volume_label", lambda _root: label)

    assert sync_folders.candidate_drive_roots(["D:\\My Drive\\C&R"]) == []


@pytest.mark.parametrize("path", ["\\\\server\\share\\My Drive\\C&R", "//server/share/My Drive/C&R"])
def test_network_share_my_drive_not_counted(monkeypatch, path):
    probed = []

    def label(drive_root):
        probed.append(drive_root)
        return "Google Drive"

    monkeypatch.setattr(sync_folders, "_volume_label", label)

    assert sync_folders.candidate_drive_roots([path]) == []
    assert probed == []


def test_volume_label_reads_a_real_drive():
    label = sync_folders._volume_label(os.path.splitdrive(os.getcwd())[0] + os.sep)

    assert label is None or isinstance(label, str)


def test_volume_label_bad_drive_gives_none():
    assert sync_folders._volume_label("not a drive") is None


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
