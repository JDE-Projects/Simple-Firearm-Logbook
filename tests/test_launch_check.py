"""Tests for the cancellable automatic-backup launch check."""
import threading
import time

import pytest

from sfl import config, db, paths
from sfl.services import auto_backup, launch_check

def QUIET(_message):
    return None


class _Api:
    def __init__(self, conn):
        self._conn = conn
        self.logs = []
        self.notified = 0

    def _log(self, message):
        self.logs.append(message)

    def notify_backup_warning(self):
        self.notified += 1


@pytest.fixture
def backup(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "_pref_path", lambda: str(tmp_path / "prefs.json"))
    conn = db.open_db(str(tmp_path / config.DB_FILENAME))
    conn.execute("INSERT INTO firearms (log_number, make, model, created_at, updated_at) VALUES ('1', 'A', 'B', '', '')")
    firearm_id = conn.execute("SELECT id FROM firearms").fetchone()[0]
    (tmp_path / "photos").mkdir()
    (tmp_path / "photos" / "one.jpg").write_bytes(b"photo-one")
    conn.execute("INSERT INTO photos (firearm_id, filename, seq, is_primary) VALUES (?, 'photos/one.jpg', 1, 1)",
                 (firearm_id,))
    conn.commit()
    saved = auto_backup.create_backup(conn, str(tmp_path), config.SCHEMA_VERSION, QUIET, force=True)
    yield tmp_path, conn, saved, _Api(conn)
    conn.close()


def test_complete_deep_pass_clears_unchecked_and_repair_failure(backup, monkeypatch):
    folder, _conn, _saved, api = backup
    launch_check.record_problem("unchecked", api._log)
    launch_check.record_problem("repair_failed", api._log)
    monkeypatch.setattr(auto_backup, "deep_check", lambda *args, **kwargs: auto_backup.VerifyResult("good", pass_complete=True))
    launch_check.run(api, str(folder), config.SCHEMA_VERSION)
    assert launch_check.problems(api._log) == {"repair_failed": None, "files_missing": None, "unchecked": None}


def test_partial_deep_pass_keeps_repair_failure(backup, monkeypatch):
    folder, _conn, _saved, api = backup
    launch_check.record_problem("repair_failed", api._log)
    monkeypatch.setattr(auto_backup, "deep_check", lambda *args, **kwargs: auto_backup.VerifyResult("good", pass_complete=False))
    launch_check.run(api, str(folder), config.SCHEMA_VERSION)
    assert launch_check.read_problem("repair_failed", api._log) is not None


def test_quick_damage_repaired_and_verified(backup):
    folder, _conn, saved, api = backup
    payload = auto_backup._read_list(str(folder / config.BACKUPS_DIRNAME / auto_backup._list_name(saved.name)))
    (folder / config.BACKUPS_DIRNAME / payload["files"][0]["object"]).unlink()
    launch_check.run(api, str(folder), config.SCHEMA_VERSION)
    newest = auto_backup.newest_backup_name(str(folder), api._log)
    assert auto_backup.quick_check(str(folder), newest, config.SCHEMA_VERSION, api._log).status == "good"
    assert launch_check.read_problem("repair_failed", api._log) is None


def test_deep_damage_repaired_with_matching_object_hash(backup):
    folder, _conn, saved, api = backup
    payload = auto_backup._read_list(str(folder / config.BACKUPS_DIRNAME / auto_backup._list_name(saved.name)))
    target = folder / config.BACKUPS_DIRNAME / payload["files"][0]["object"]
    target.write_bytes(b"photo-two")  # Same length as the stored photo-one bytes.
    launch_check.run(api, str(folder), config.SCHEMA_VERSION)
    newest = auto_backup.newest_backup_name(str(folder), api._log)
    checked = auto_backup.deep_check(str(folder), newest, api._log, time_limit=60, byte_limit=10**9)
    assert not checked.damaged


def test_repair_with_missing_live_file_records_files_missing(backup):
    folder, _conn, saved, api = backup
    payload = auto_backup._read_list(str(folder / config.BACKUPS_DIRNAME / auto_backup._list_name(saved.name)))
    (folder / config.BACKUPS_DIRNAME / payload["files"][0]["object"]).unlink()
    (folder / "photos" / "one.jpg").unlink()
    launch_check.run(api, str(folder), config.SCHEMA_VERSION)
    assert launch_check.read_problem("files_missing", api._log) is not None


def test_file_already_missing_from_damaged_backup_is_not_reported(backup):
    folder, conn, _saved, api = backup
    firearm_id = conn.execute("SELECT id FROM firearms").fetchone()[0]
    conn.execute("INSERT INTO photos (firearm_id, filename, seq, is_primary) VALUES (?, 'photos/gone.jpg', 2, 0)",
                 (firearm_id,))
    conn.commit()
    time.sleep(1.1)  # Backup names carry the second; keep this one the newest.
    damaged = auto_backup.create_backup(conn, str(folder), config.SCHEMA_VERSION, QUIET, force=True)
    payload = auto_backup._read_list(str(folder / config.BACKUPS_DIRNAME / auto_backup._list_name(damaged.name)))
    (folder / config.BACKUPS_DIRNAME / payload["files"][0]["object"]).unlink()
    launch_check.run(api, str(folder), config.SCHEMA_VERSION)
    assert len(auto_backup.list_backups(str(folder))) == 3  # The replacement was made.
    assert launch_check.read_problem("files_missing", api._log) is None


def test_online_only_files_still_clear_unchecked(backup, monkeypatch):
    folder, _conn, _saved, api = backup
    launch_check.record_problem("unchecked", api._log)
    monkeypatch.setattr(auto_backup, "deep_check", lambda *args, **kwargs: auto_backup.VerifyResult(
        "good", not_checked=("files/x",), pass_complete=True))
    launch_check.run(api, str(folder), config.SCHEMA_VERSION)
    assert launch_check.read_problem("unchecked", api._log) is None


def test_unreadable_missing_list_after_saved_repair_is_not_a_failure(backup, monkeypatch):
    folder, _conn, saved, api = backup
    payload = auto_backup._read_list(str(folder / config.BACKUPS_DIRNAME / auto_backup._list_name(saved.name)))
    (folder / config.BACKUPS_DIRNAME / payload["files"][0]["object"]).unlink()

    def unreadable(*_args):
        raise OSError("details unreadable")

    monkeypatch.setattr(launch_check, "_read_missing", unreadable)
    launch_check.run(api, str(folder), config.SCHEMA_VERSION)
    assert launch_check.read_problem("repair_failed", api._log) is None
    assert api.notified == 0
    assert any("missing-file list could not be read" in line for line in api.logs)


def test_repair_failure_records_and_notifies_outside_lock(backup, monkeypatch):
    folder, _conn, _saved, api = backup
    monkeypatch.setattr(auto_backup, "quick_check", lambda *args, **kwargs: auto_backup.VerifyResult("damaged"))
    monkeypatch.setattr(auto_backup, "create_backup", lambda *args, **kwargs: auto_backup.BackupResult(False, "failed", "no"))

    def notify():
        assert not auto_backup.BACKUP_LOCK._is_owned()
        api.notified += 1

    api.notify_backup_warning = notify
    launch_check.run(api, str(folder), config.SCHEMA_VERSION)
    assert launch_check.read_problem("repair_failed", api._log)["dismissed"] is False
    assert api.notified == 1


@pytest.mark.parametrize("status", ["unreachable", "other_key"])
def test_unchecked_and_other_key_do_not_repair(backup, monkeypatch, status):
    folder, _conn, _saved, api = backup
    monkeypatch.setattr(auto_backup, "quick_check", lambda *args, **kwargs: auto_backup.VerifyResult(status))
    monkeypatch.setattr(auto_backup, "create_backup", lambda *args, **kwargs: pytest.fail("must not repair"))
    launch_check.run(api, str(folder), config.SCHEMA_VERSION)
    assert (launch_check.read_problem("unchecked", api._log) is not None) is (status == "unreachable")


def test_newest_changed_to_good_is_not_repaired(backup, monkeypatch):
    folder, _conn, saved, api = backup
    calls = [saved.name, "newer.db"]
    monkeypatch.setattr(auto_backup, "newest_backup_name", lambda *_: calls.pop(0))
    monkeypatch.setattr(auto_backup, "quick_check", lambda *_args, **_kwargs: auto_backup.VerifyResult("damaged") if len(calls) else auto_backup.VerifyResult("good"))
    monkeypatch.setattr(auto_backup, "create_backup", lambda *args, **kwargs: pytest.fail("must not repair"))
    launch_check.run(api, str(folder), config.SCHEMA_VERSION)


def test_cancel_and_no_backup_leave_records_unchanged(backup, monkeypatch):
    folder, _conn, _saved, api = backup
    launch_check.record_problem("unchecked", api._log)
    cancel = threading.Event()
    cancel.set()
    launch_check.run(api, str(folder), config.SCHEMA_VERSION, cancel)
    assert launch_check.read_problem("unchecked", api._log) is not None
    monkeypatch.setattr(auto_backup, "newest_backup_name", lambda *_: None)
    launch_check.run(api, str(folder), config.SCHEMA_VERSION)
    assert launch_check.read_problem("unchecked", api._log) is not None


def test_cancel_during_deep_check_changes_no_records(backup, monkeypatch):
    folder, _conn, _saved, api = backup
    launch_check.record_problem("unchecked", api._log)
    cancel = threading.Event()

    def deep(*_args, **_kwargs):
        cancel.set()
        return auto_backup.VerifyResult("good", cancelled=True)

    monkeypatch.setattr(auto_backup, "deep_check", deep)
    launch_check.run(api, str(folder), config.SCHEMA_VERSION, cancel)
    assert launch_check.read_problem("unchecked", api._log) is not None
