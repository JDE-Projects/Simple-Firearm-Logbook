"""Tests for the cancellable automatic-backup launch check."""
import datetime
import threading
import time

import pytest

from sfl import config, db, paths, storage
from sfl.services import auto_backup, launch_check, settings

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


def test_deep_damage_passes_damaged_objects_to_repair(backup, monkeypatch):
    folder, _conn, saved, api = backup
    calls = []
    monkeypatch.setattr(auto_backup, "deep_check", lambda *args, **kwargs: auto_backup.VerifyResult(
        "damaged", damaged=("files/abc.jpg",)))
    monkeypatch.setattr(auto_backup, "create_backup", lambda *args, **kwargs: calls.append(kwargs) or auto_backup.BackupResult(
        True, "saved", "", name=saved.name))

    launch_check.run(api, str(folder), config.SCHEMA_VERSION)

    assert calls == [{"kind": "automatic", "force": True, "progress": None, "recheck": ("files/abc.jpg",)}]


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


def test_online_only_skips_logged_as_count_without_names(backup, monkeypatch):
    folder, _conn, _saved, api = backup
    monkeypatch.setattr(auto_backup, "deep_check", lambda *args, **kwargs: auto_backup.VerifyResult(
        "good", not_checked=("files/secret-one.jpg", "files/secret-two.jpg"), pass_complete=True))
    launch_check.run(api, str(folder), config.SCHEMA_VERSION)
    assert "Launch backup check skipped 2 online-only stored copies" in api.logs
    assert not any("secret" in line for line in api.logs)


def test_no_online_only_skips_logs_nothing_about_them(backup, monkeypatch):
    folder, _conn, _saved, api = backup
    monkeypatch.setattr(auto_backup, "deep_check", lambda *args, **kwargs: auto_backup.VerifyResult(
        "good", pass_complete=True))
    launch_check.run(api, str(folder), config.SCHEMA_VERSION)
    assert not any("online-only" in line for line in api.logs)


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


def test_newer_backup_with_recheck_object_is_replaced(backup, monkeypatch):
    folder, _conn, saved, api = backup
    recheck = "files/" + "a" * 64 + ".jpg"
    calls = []
    monkeypatch.setattr(auto_backup, "newest_backup_name", lambda *_: "newer.db")
    monkeypatch.setattr(auto_backup, "quick_check", lambda *_args, **_kwargs: auto_backup.VerifyResult("good"))
    monkeypatch.setattr(auto_backup, "_read_verified_list",
                        lambda *_args: {"files": [{"object": recheck}]})
    monkeypatch.setattr(launch_check, "_held_files", lambda *_args: set())
    monkeypatch.setattr(launch_check, "_read_missing", lambda *_args: [])
    monkeypatch.setattr(auto_backup, "create_backup", lambda *args, **kwargs: calls.append(kwargs) or auto_backup.BackupResult(
        True, "saved", "", name=saved.name))

    launch_check._repair(api, str(folder), config.SCHEMA_VERSION, saved.name, None, None, None, (recheck,))

    assert calls == [{"kind": "automatic", "force": True, "progress": None, "recheck": (recheck,)}]


def test_unreadable_backups_folder_records_unchecked(backup, monkeypatch):
    folder, _conn, _saved, api = backup
    backups_folder = str(folder / config.BACKUPS_DIRNAME)
    real_listdir = auto_backup.os.listdir

    def unreadable(path):
        if str(path) == backups_folder:
            raise OSError("blocked")
        return real_listdir(path)

    monkeypatch.setattr(auto_backup.os, "listdir", unreadable)

    launch_check.run(api, str(folder), config.SCHEMA_VERSION)

    assert launch_check.read_problem("unchecked", api._log) is not None


def test_missing_backups_folder_records_nothing(backup, monkeypatch):
    folder, _conn, _saved, api = backup
    backups_folder = str(folder / config.BACKUPS_DIRNAME)
    real_isdir = auto_backup.os.path.isdir
    monkeypatch.setattr(auto_backup.os.path, "isdir",
                        lambda path: False if str(path) == backups_folder else real_isdir(path))

    launch_check.run(api, str(folder), config.SCHEMA_VERSION)

    assert launch_check.problems(api._log) == {"repair_failed": None, "files_missing": None, "unchecked": None}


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


def test_run_cancelled_quick_check_records_nothing(backup, monkeypatch):
    folder, _conn, _saved, api = backup
    launch_check.record_problem("unchecked", api._log)
    before = launch_check.problems(api._log)
    cancel = threading.Event()
    original_hash = auto_backup._hash_path

    def cancel_hash(path, event=None):
        cancel.set()
        return original_hash(path, event)

    monkeypatch.setattr(auto_backup, "_hash_path", cancel_hash)
    monkeypatch.setattr(auto_backup, "create_backup", lambda *_args, **_kwargs: pytest.fail("must not repair"))
    launch_check.run(api, str(folder), config.SCHEMA_VERSION, cancel=cancel)
    assert launch_check.problems(api._log) == before


def test_repair_recheck_cancelled_does_not_repair(backup, monkeypatch):
    folder, _conn, saved, api = backup
    launch_check.record_problem("unchecked", api._log)
    before = launch_check.problems(api._log)
    cancel = threading.Event()

    def cancelled_check(*_args, **kwargs):
        assert kwargs["cancel"] is cancel
        cancel.set()
        return auto_backup.VerifyResult("good", cancelled=True)

    monkeypatch.setattr(auto_backup, "newest_backup_name", lambda *_: "newer.db")
    monkeypatch.setattr(auto_backup, "quick_check", cancelled_check)
    monkeypatch.setattr(auto_backup, "create_backup", lambda *_args, **_kwargs: pytest.fail("must not repair"))
    launch_check._repair(api, str(folder), config.SCHEMA_VERSION, saved.name, cancel, None, None)
    assert launch_check.problems(api._log) == before


def test_create_backup_records_slowing_message_then_clears(backup):
    folder, conn, _saved, api = backup
    now = time.strftime("%Y%m%d-%H%M%S")
    unreadable = f"SFL_Auto_{now}-abcd.db"
    list_path = folder / config.BACKUPS_DIRNAME / auto_backup._list_name(unreadable)
    list_path.write_text("not json", encoding="utf-8")

    result = auto_backup.create_backup(conn, str(folder), config.SCHEMA_VERSION, api._log, force=True)

    assert result.status == "saved"
    assert auto_backup.read_problem(api._log)["message"] == auto_backup.DAMAGED_LIST_CLEANUP_MESSAGE
    list_path.unlink()
    assert auto_backup.create_backup(conn, str(folder), config.SCHEMA_VERSION, api._log, force=True).status == "saved"
    assert auto_backup.read_problem(api._log) is None


def test_clean_backup_clears_files_missing(backup):
    folder, conn, _saved, api = backup
    launch_check.record_problem("files_missing", api._log)

    assert auto_backup.create_backup(conn, str(folder), config.SCHEMA_VERSION, api._log, force=True).status == "saved"

    assert launch_check.read_problem("files_missing", api._log) is None


def test_backup_with_missing_files_keeps_files_missing(backup):
    folder, conn, _saved, api = backup
    launch_check.record_problem("files_missing", api._log)
    (folder / "photos" / "one.jpg").unlink()

    assert auto_backup.create_backup(conn, str(folder), config.SCHEMA_VERSION, api._log, force=True).status == "saved"

    assert launch_check.read_problem("files_missing", api._log) is not None


def test_failed_backup_keeps_files_missing(backup, monkeypatch):
    folder, conn, _saved, api = backup
    launch_check.record_problem("files_missing", api._log)
    monkeypatch.setattr(storage.current(), "write_records_backup", lambda *_: (_ for _ in ()).throw(OSError("blocked")))

    assert auto_backup.create_backup(conn, str(folder), config.SCHEMA_VERSION, api._log, force=True).status == "failed"

    assert launch_check.read_problem("files_missing", api._log) is not None


@pytest.fixture
def prefs_only(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "_pref_path", lambda: str(tmp_path / "prefs.json"))
    return tmp_path


def _days_ago(days):
    return (launch_check._now() - datetime.timedelta(days=days)).isoformat(timespec="seconds")


def test_repeat_failure_keeps_dismissal_and_its_date(prefs_only):
    launch_check.record_problem("repair_failed", QUIET)
    assert launch_check.dismiss_problem(QUIET) is True
    dismissed_at = launch_check.read_problem("repair_failed", QUIET)["dismissed_at"]

    launch_check.record_problem("repair_failed", QUIET)

    record = launch_check.read_problem("repair_failed", QUIET)
    assert record["dismissed"] is True and record["dismissed_at"] == dismissed_at
    assert launch_check.warning_due(record) is False


@pytest.mark.parametrize(("days", "due"), [(6, False), (7, True), (30, True)])
def test_dismissed_warning_returns_after_reminder_days(days, due):
    record = {"at": _days_ago(0), "dismissed": True, "dismissed_at": _days_ago(days)}
    assert launch_check.warning_due(record) is due


@pytest.mark.parametrize("record", [
    {"at": "x", "dismissed": False},
    {"at": "x", "dismissed": True},
    {"at": "x", "dismissed": True, "dismissed_at": "not a date"},
    {"at": "x", "dismissed": True, "dismissed_at": "2026-12-01T10:00:00"},
])
def test_warning_due_when_not_dismissed_or_date_unusable(record):
    assert launch_check.warning_due(record) is True


def test_warning_due_false_without_record():
    assert launch_check.warning_due(None) is False


def test_failed_save_still_shows_repair_failure(prefs_only, monkeypatch):
    monkeypatch.setattr(launch_check.prefs, "save_prefs", lambda *_args, **_kwargs: False)
    logs = []

    launch_check.record_problem("repair_failed", logs.append)

    record = launch_check.read_problem("repair_failed", QUIET)
    assert record is not None and record["dismissed"] is False
    assert launch_check.warning_due(record) is True
    assert any("could not be saved" in line for line in logs)


def test_failed_save_record_can_be_dismissed_for_this_run(prefs_only, monkeypatch):
    monkeypatch.setattr(launch_check.prefs, "save_prefs", lambda *_args, **_kwargs: False)
    launch_check.record_problem("repair_failed", QUIET)

    assert launch_check.dismiss_problem(QUIET) is True

    assert launch_check.warning_due(launch_check.read_problem("repair_failed", QUIET)) is False


def test_clear_removes_failed_save_record(prefs_only, monkeypatch):
    monkeypatch.setattr(launch_check.prefs, "save_prefs", lambda *_args, **_kwargs: False)
    launch_check.record_problem("files_missing", QUIET)

    launch_check.clear_problem("files_missing", QUIET)

    assert launch_check.read_problem("files_missing", QUIET) is None


def test_later_good_save_drops_memory_copy(prefs_only, monkeypatch):
    real_save = launch_check.prefs.save_prefs
    monkeypatch.setattr(launch_check.prefs, "save_prefs", lambda *_args, **_kwargs: False)
    launch_check.record_problem("unchecked", QUIET)
    monkeypatch.setattr(launch_check.prefs, "save_prefs", real_save)

    launch_check.record_problem("unchecked", QUIET)

    assert "unchecked" not in launch_check._unsaved
    assert launch_check.read_problem("unchecked", QUIET) is not None


def test_record_problem_concurrent_with_theme_save_keeps_both(prefs_only, monkeypatch):
    second_waiting = threading.Event()
    first_updating = threading.Event()
    theme_result = {}

    class WaitingLock:
        def __init__(self, lock):
            self._lock = lock
            self._first_thread = None

        def __enter__(self):
            current = threading.get_ident()
            if self._first_thread is None:
                self._first_thread = current
            elif current != self._first_thread:
                second_waiting.set()
            return self._lock.__enter__()

        def __exit__(self, *args):
            return self._lock.__exit__(*args)

    monkeypatch.setattr(launch_check.prefs, "_LOCK", WaitingLock(launch_check.prefs._LOCK))

    real_update = launch_check.prefs.update_prefs

    def waiting_update(mutate, log):
        def wait_for_theme(data):
            result = mutate(data)
            first_updating.set()
            assert second_waiting.wait(timeout=2)
            return result

        return real_update(wait_for_theme, log)

    def save_theme():
        theme_result.update(settings.save_theme(QUIET, "light"))

    monkeypatch.setattr(launch_check.prefs, "update_prefs", waiting_update)
    problem_thread = threading.Thread(target=launch_check.record_problem, args=("unchecked", QUIET))
    problem_thread.start()
    assert first_updating.wait(timeout=2)
    theme_thread = threading.Thread(target=save_theme)
    theme_thread.start()
    problem_thread.join(timeout=2)
    theme_thread.join(timeout=2)

    assert not problem_thread.is_alive() and not theme_thread.is_alive()
    assert theme_result == {"ok": True}
    saved = launch_check.prefs.load_prefs()
    assert saved["theme"] == "light"
    assert "unchecked" in saved["backup_check"]


def test_failed_repair_with_unwritable_settings_shows_bar(backup, monkeypatch):
    folder, _conn, _saved, api = backup
    monkeypatch.setattr(launch_check.prefs, "save_prefs", lambda *_args, **_kwargs: False)
    monkeypatch.setattr(auto_backup, "create_backup",
                        lambda *_args, **_kwargs: auto_backup.BackupResult(False, "failed", "blocked"))
    name = auto_backup.newest_backup_name(str(folder), QUIET)

    launch_check._repair(api, str(folder), config.SCHEMA_VERSION, name, None, None, None)

    assert api.notified == 1
    assert launch_check.warning_due(launch_check.read_problem("repair_failed", QUIET)) is True
