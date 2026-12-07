"""Tests for automatic-backup quick and deep verification."""
import datetime
import json
import os
import sqlite3
import threading

import pytest

from sfl import config, storage
from sfl.services import auto_backup
from tests.test_auto_backup import _payload, _save, _setup, _write_list


@pytest.fixture(autouse=True)
def reset_storage():
    storage.install(None)
    yield
    storage.install(None)


def backup(tmp_path):
    conn, _, _ = _setup(tmp_path)
    try:
        result = _save(conn, tmp_path)
        assert result.ok
        return result.name, tmp_path / "backups"
    finally:
        conn.close()


def _object_paths(tmp_path, name):
    folder = tmp_path / "backups"
    payload = _payload(folder / auto_backup._list_name(name))
    return sorted({folder / entry["object"] for entry in payload["files"]})


def test_1_newest_backup_name_uses_created_at(tmp_path):
    folder = tmp_path / "backups"
    folder.mkdir()
    old, new = "SFL_Auto_20260101-000000-aaaa.db", "SFL_Auto_20260101-000001-bbbb.db"
    _write_list(folder, old, "2026-01-02T00:00:00+00:00")
    _write_list(folder, new, "2026-01-01T00:00:00+00:00")
    assert auto_backup.newest_backup_name(tmp_path, lambda _: None) == old


def test_2_newest_backup_name_keeps_unreadable_newest_stamp(tmp_path):
    folder = tmp_path / "backups"
    folder.mkdir()
    old, new = "SFL_Auto_20260101-000000-aaaa.db", "SFL_Auto_20260104-000000-bbbb.db"
    _write_list(folder, old, "2026-01-03T00:00:00+00:00")
    (folder / auto_backup._list_name(new)).write_text("not json", encoding="utf-8")
    assert auto_backup.newest_backup_name(tmp_path, lambda _: None) == new


def test_3_newest_backup_name_without_backups(tmp_path):
    assert auto_backup.newest_backup_name(tmp_path, lambda _: None) is None


def test_4_quick_check_fresh_backup_is_good(tmp_path):
    name, _ = backup(tmp_path)
    result = auto_backup.quick_check(tmp_path, name, config.SCHEMA_VERSION, lambda _: None)
    assert result.status == "good" and not result.damaged and not result.unreachable and not result.not_checked


def test_5_quick_check_deleted_object_is_damaged(tmp_path):
    name, folder = backup(tmp_path)
    object_name = _payload(folder / auto_backup._list_name(name))["files"][0]["object"]
    (folder / object_name).unlink()
    assert object_name in auto_backup.quick_check(tmp_path, name, config.SCHEMA_VERSION, lambda _: None).damaged


def test_6_quick_check_truncated_object_is_damaged(tmp_path):
    name, folder = backup(tmp_path)
    object_path = folder / _payload(folder / auto_backup._list_name(name))["files"][0]["object"]
    object_path.write_bytes(b"x")
    assert object_path.relative_to(folder).as_posix() in auto_backup.quick_check(tmp_path, name, config.SCHEMA_VERSION, lambda _: None).damaged


@pytest.mark.parametrize("change", ["missing", "wrong_size"])
def test_7_quick_check_bad_details_is_damaged(tmp_path, change):
    name, folder = backup(tmp_path)
    path = folder / auto_backup._details_name(name)
    if change == "missing":
        path.unlink()
    else:
        path.write_bytes(b"x")
    assert auto_backup.quick_check(tmp_path, name, config.SCHEMA_VERSION, lambda _: None).damaged == ("details",)


def test_8_quick_check_changed_records_is_damaged(tmp_path):
    name, folder = backup(tmp_path)
    path = folder / name
    data = bytearray(path.read_bytes())
    data[100] ^= 1
    path.write_bytes(data)
    assert auto_backup.quick_check(tmp_path, name, config.SCHEMA_VERSION, lambda _: None).damaged == ("records",)


def test_9_quick_check_invalid_list_is_damaged(tmp_path):
    name, folder = backup(tmp_path)
    (folder / auto_backup._list_name(name)).write_text("not json", encoding="utf-8")
    assert auto_backup.quick_check(tmp_path, name, config.SCHEMA_VERSION, lambda _: None).damaged == ("list",)


def test_10_quick_check_other_key(tmp_path):
    class OtherKey(storage.PlainFileStorage):
        def backup_key_marker(self):
            return "current"
    name, folder = backup(tmp_path)
    payload = _payload(folder / auto_backup._list_name(name))
    payload["key_marker"] = "old"
    (folder / auto_backup._list_name(name)).write_text(json.dumps(payload), encoding="utf-8")
    storage.install(OtherKey())
    assert auto_backup.quick_check(tmp_path, name, config.SCHEMA_VERSION, lambda _: None).status == "other_key"


def test_11_quick_check_stat_permission_is_unreachable(tmp_path, monkeypatch):
    name, folder = backup(tmp_path)
    object_path = folder / _payload(folder / auto_backup._list_name(name))["files"][0]["object"]
    original = auto_backup.os.stat
    monkeypatch.setattr(auto_backup.os, "stat", lambda path: (_ for _ in ()).throw(PermissionError()) if str(path) == str(object_path) else original(path))
    assert str(object_path.relative_to(folder)).replace("\\", "/") in auto_backup.quick_check(tmp_path, name, config.SCHEMA_VERSION, lambda _: None).unreachable


def test_quick_check_cancel_during_hash(tmp_path, monkeypatch):
    name, folder = backup(tmp_path)
    records_path = folder / name
    records_path.write_bytes(records_path.read_bytes() + b"x" * (2 * 1024 * 1024))
    cancel = threading.Event()
    original_open = open

    class Reader:
        def __init__(self, source):
            self.source = source
            self.reads = 0

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return self.source.__exit__(*args)

        def read(self, *args):
            chunk = self.source.read(*args)
            self.reads += 1
            if self.reads == 1:
                cancel.set()
            return chunk

    def open_records(path, mode="r", *args, **kwargs):
        source = original_open(path, mode, *args, **kwargs)
        return Reader(source) if str(path) == str(records_path) and mode == "rb" else source

    monkeypatch.setattr(auto_backup, "open", open_records, raising=False)
    result = auto_backup.quick_check(tmp_path, name, config.SCHEMA_VERSION, lambda _: None, cancel=cancel)
    assert result.cancelled is True and result.damaged == () and result.unreachable == ()


def test_quick_check_cancel_during_sqlite_check(tmp_path, monkeypatch):
    name, _ = backup(tmp_path)
    cancel = threading.Event()
    real_check = auto_backup.launch_backup.check_backup_connection
    interrupted = []

    def checking(conn, schema_version):
        cancel.set()
        try:
            return real_check(conn, schema_version)
        except sqlite3.OperationalError as error:
            interrupted.append(error.sqlite_errorcode == sqlite3.SQLITE_INTERRUPT)
            raise

    # The test database finishes its check in a few hundred SQLite steps, so
    # test the cancel signal on every step to make the interruption certain.
    monkeypatch.setattr(auto_backup, "_SQLITE_CANCEL_STEPS", 1)
    monkeypatch.setattr(auto_backup.launch_backup, "check_backup_connection", checking)
    result = auto_backup.quick_check(tmp_path, name, config.SCHEMA_VERSION, lambda _: None, cancel=cancel)
    assert result.cancelled is True and result.damaged == () and result.unreachable == ()
    assert interrupted == [True]


def test_quick_check_failed_result_after_cancel_is_not_damage(tmp_path, monkeypatch):
    name, _ = backup(tmp_path)
    cancel = threading.Event()
    real_check = auto_backup.launch_backup.check_backup_connection
    finished = []

    # The real check runs to completion, then a stop arrives and the check
    # reports failure: the stop must win, so no repair is triggered.
    def checking(conn, schema_version):
        finished.append(real_check(conn, schema_version).ok)
        cancel.set()
        return auto_backup.launch_backup.BackupCheck(False, False, "integrity check failed")

    monkeypatch.setattr(auto_backup.launch_backup, "check_backup_connection", checking)
    result = auto_backup.quick_check(tmp_path, name, config.SCHEMA_VERSION, lambda _: None, cancel=cancel)
    assert finished == [True]
    assert result.cancelled is True and result.damaged == () and result.unreachable == ()


def test_quick_check_cancel_during_file_loop(tmp_path, monkeypatch):
    name, folder = backup(tmp_path)
    object_path = folder / _payload(folder / auto_backup._list_name(name))["files"][0]["object"]
    cancel = threading.Event()
    original_stat = auto_backup.os.stat

    def stat(path):
        result = original_stat(path)
        if str(path) == str(object_path):
            cancel.set()
        return result

    monkeypatch.setattr(auto_backup.os, "stat", stat)
    result = auto_backup.quick_check(tmp_path, name, config.SCHEMA_VERSION, lambda _: None,
                                     check_records=False, cancel=cancel)
    assert result.cancelled is True and result.damaged == () and result.unreachable == ()


def test_quick_check_without_cancel_unchanged(tmp_path):
    name, _ = backup(tmp_path)
    for cancel in (None, threading.Event()):
        result = auto_backup.quick_check(tmp_path, name, config.SCHEMA_VERSION, lambda _: None, cancel=cancel)
        assert result.status == "good" and result.cancelled is False


def test_12_deep_check_good_hashes_every_object_once(tmp_path, monkeypatch):
    name, folder = backup(tmp_path)
    calls, original = [], auto_backup._deep_hash
    monkeypatch.setattr(auto_backup, "_deep_hash", lambda path, cancel: calls.append(str(path)) or original(path, cancel))
    result = auto_backup.deep_check(tmp_path, name, lambda _: None)
    assert result.status == "good" and result.pass_complete
    assert len(calls) == len({entry["object"] for entry in _payload(folder / auto_backup._list_name(name))["files"]})


def test_13_deep_check_same_size_damage_is_damaged(tmp_path):
    name, folder = backup(tmp_path)
    path = folder / _payload(folder / auto_backup._list_name(name))["files"][0]["object"]
    before = path.stat()
    data = bytearray(path.read_bytes())
    data[0] ^= 1
    path.write_bytes(data)
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert path.relative_to(folder).as_posix() in auto_backup.deep_check(tmp_path, name, lambda _: None).damaged


def test_14_deep_check_retries_hash_mismatch(tmp_path, monkeypatch):
    name, _ = backup(tmp_path)
    original, calls = auto_backup._deep_hash, []
    def hashes(path, cancel):
        digest, read, cancelled = original(path, cancel)
        calls.append(path)
        return ("0" * 64 if len(calls) == 1 else digest), read, cancelled
    monkeypatch.setattr(auto_backup, "_deep_hash", hashes)
    result = auto_backup.deep_check(tmp_path, name, lambda _: None)
    assert result.status == "good" and not result.damaged and len(calls) >= 2


def test_15_deep_check_byte_budget_resumes_once_each(tmp_path, monkeypatch):
    name, _ = backup(tmp_path)
    calls, original = [], auto_backup._deep_hash
    monkeypatch.setattr(auto_backup, "_deep_hash", lambda path, cancel: calls.append(path) or original(path, cancel))
    objects = {str(folder_path) for folder_path in _object_paths(tmp_path, name)}
    first = auto_backup.deep_check(tmp_path, name, lambda _: None, byte_limit=1)
    assert len(calls) == 1 and not first.pass_complete
    for _ in range(len(objects)):
        if auto_backup.deep_check(tmp_path, name, lambda _: None, byte_limit=1).pass_complete:
            break
    assert len(calls) == len(set(calls)) and set(calls) == objects


def test_16_deep_check_time_budget_stops_between_files(tmp_path):
    name, _ = backup(tmp_path)
    ticks = iter((0, 0, 1))
    result = auto_backup.deep_check(tmp_path, name, lambda _: None, time_limit=1, clock=lambda: next(ticks))
    assert not result.pass_complete


def test_17_deep_check_cancellation_keeps_front(tmp_path):
    name, folder = backup(tmp_path)
    payload = _payload(folder / auto_backup._list_name(name))
    queued = min(entry["object"] for entry in payload["files"])
    entry = next(item for item in payload["files"] if item["object"] == queued)
    path = folder / queued
    path.write_bytes(path.read_bytes() + b"x" * (2 * 1024 * 1024))
    entry["size"] = path.stat().st_size
    (folder / auto_backup._list_name(name)).write_text(json.dumps(payload), encoding="utf-8")
    event = threading.Event()
    original = auto_backup._deep_hash
    def cancel_after_first(path, cancel):
        event.set()
        return original(path, cancel)
    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(auto_backup, "_deep_hash", cancel_after_first)
    result = auto_backup.deep_check(tmp_path, name, lambda _: None, cancel=event)
    monkeypatch.undo()
    progress = json.loads((folder / auto_backup.DEEP_CHECK_PROGRESS_NAME).read_text())
    assert result.cancelled and progress["queue"][0] == queued


def test_18_deep_check_reconciles_progress(tmp_path):
    name, folder = backup(tmp_path)
    objects = [entry["object"] for entry in _payload(folder / auto_backup._list_name(name))["files"]]
    (folder / auto_backup.DEEP_CHECK_PROGRESS_NAME).write_text(json.dumps({"format": 1, "queue": [objects[1], "files/" + "0" * 64], "visited": []}))
    auto_backup.deep_check(tmp_path, name, lambda _: None, byte_limit=0)
    progress = json.loads((folder / auto_backup.DEEP_CHECK_PROGRESS_NAME).read_text())
    assert progress["queue"] == [objects[1], objects[0]]


def test_19_deep_check_corrupt_progress_starts_fresh(tmp_path):
    name, folder = backup(tmp_path)
    (folder / auto_backup.DEEP_CHECK_PROGRESS_NAME).write_text("bad", encoding="utf-8")
    assert auto_backup.deep_check(tmp_path, name, lambda _: None).pass_complete


def test_20_deep_check_open_permission_moves_to_back(tmp_path, monkeypatch):
    name, folder = backup(tmp_path)
    blocked = str(folder / _payload(folder / auto_backup._list_name(name))["files"][0]["object"])
    original = auto_backup._deep_hash
    monkeypatch.setattr(auto_backup, "_deep_hash", lambda path, cancel: (_ for _ in ()).throw(PermissionError()) if str(path) == blocked else original(path, cancel))
    result = auto_backup.deep_check(tmp_path, name, lambda _: None)
    assert blocked.replace(str(folder) + os.sep, "").replace("\\", "/") in result.unreachable


def test_21_deep_check_online_only_is_not_opened(tmp_path, monkeypatch):
    name, folder = backup(tmp_path)
    object_name = _payload(folder / auto_backup._list_name(name))["files"][0]["object"]
    monkeypatch.setattr(auto_backup, "_online_only", lambda _: True)
    monkeypatch.setattr(auto_backup, "_deep_hash", lambda *_: pytest.fail("online object was opened"))
    result = auto_backup.deep_check(tmp_path, name, lambda _: None)
    assert object_name in result.not_checked and result.status == "good" and not result.damaged


def test_22_deep_check_changed_and_removed_objects_are_reconciled(tmp_path, monkeypatch):
    name, folder = backup(tmp_path)
    list_path = folder / auto_backup._list_name(name)
    payload = _payload(list_path)
    changed, removed = payload["files"][:2]
    original = auto_backup._deep_hash
    done = False
    def mutate(path_arg, cancel):
        nonlocal done
        result = original(path_arg, cancel)
        if not done:
            done = True
            replacement = b"new content with a new object name"
            import hashlib
            new_object = "files/" + hashlib.sha256(replacement).hexdigest() + ".jpg"
            (folder / new_object).write_bytes(replacement)
            changed["object"] = new_object
            changed["size"] = len(replacement)
            payload["files"].remove(removed)
            list_path.write_text(json.dumps(payload), encoding="utf-8")
        return result
    monkeypatch.setattr(auto_backup, "_deep_hash", mutate)
    result = auto_backup.deep_check(tmp_path, name, lambda _: None)
    assert changed["object"] not in result.damaged and removed["object"] not in result.damaged


def test_23_deep_check_releases_lock_while_reading(tmp_path, monkeypatch):
    name, _ = backup(tmp_path)
    original = auto_backup._deep_hash
    acquired = []
    def checking(path, cancel):
        def acquire_and_release():
            acquired.append(auto_backup.BACKUP_LOCK.acquire(timeout=1))
            if acquired[-1]:
                auto_backup.BACKUP_LOCK.release()
        thread = threading.Thread(target=acquire_and_release)
        thread.start()
        thread.join()
        return original(path, cancel)
    monkeypatch.setattr(auto_backup, "_deep_hash", checking)
    auto_backup.deep_check(tmp_path, name, lambda _: None)
    assert acquired == [True, True]


def test_24_create_backup_verification_failure_skips_cleanup(tmp_path, monkeypatch):
    conn, _, _ = _setup(tmp_path)
    try:
        monkeypatch.setattr(auto_backup, "quick_check", lambda *a, **k: auto_backup.VerifyResult("damaged", detail="bad"))
        monkeypatch.setattr(auto_backup, "cleanup", lambda *_: pytest.fail("cleanup called"))
        problems = []
        monkeypatch.setattr(auto_backup, "record_problem", lambda message, log: problems.append(message))
        result = _save(conn, tmp_path)
        assert not result.ok and result.failure_kind == "verify" and problems
    finally:
        conn.close()


def test_25_cleanup_unreadable_list_reports_damage_while_kept(tmp_path):
    folder = tmp_path / "backups"
    folder.mkdir()
    stamp = datetime.datetime.now().astimezone().strftime("%Y%m%d-%H%M%S")
    (folder / f"SFL_Auto_{stamp}-aaaa.json").write_text("bad", encoding="utf-8")
    result = auto_backup.cleanup(tmp_path, lambda _: None)
    assert result.status == "cleaned" and result.failure_kind == "damaged_list" and result.warnings


def test_26_delete_all_removes_progress_files(tmp_path):
    folder = tmp_path / "backups"
    folder.mkdir()
    for name in (auto_backup.DEEP_CHECK_PROGRESS_NAME, auto_backup.DEEP_CHECK_PROGRESS_NAME + ".tmp"):
        (folder / name).write_text("{}", encoding="utf-8")
    assert auto_backup.delete_all(tmp_path, lambda _: None)["ok"]
    assert not list(folder.iterdir())


def test_27_clear_leftovers_only_removes_progress_temp(tmp_path):
    folder = tmp_path / "backups"
    folder.mkdir()
    (folder / auto_backup.DEEP_CHECK_PROGRESS_NAME).write_text("{}", encoding="utf-8")
    (folder / (auto_backup.DEEP_CHECK_PROGRESS_NAME + ".tmp")).write_text("{}", encoding="utf-8")
    auto_backup._clear_leftovers(folder, lambda _: None)
    assert (folder / auto_backup.DEEP_CHECK_PROGRESS_NAME).exists()
    assert not (folder / (auto_backup.DEEP_CHECK_PROGRESS_NAME + ".tmp")).exists()


def test_28_quick_check_can_skip_records(tmp_path):
    name, folder = backup(tmp_path)
    path = folder / name
    data = bytearray(path.read_bytes())
    data[100] ^= 1
    path.write_bytes(data)
    assert auto_backup.quick_check(tmp_path, name, config.SCHEMA_VERSION, lambda _: None, check_records=False).status == "good"
    assert auto_backup.quick_check(tmp_path, name, config.SCHEMA_VERSION, lambda _: None).damaged == ("records",)


def test_29_deep_check_backup_deleted_mid_check_is_not_damage(tmp_path, monkeypatch):
    name, folder = backup(tmp_path)
    original = auto_backup._deep_hash
    def delete_backup(path, cancel):
        result = original(path, cancel)
        (folder / auto_backup._list_name(name)).unlink(missing_ok=True)
        return result
    monkeypatch.setattr(auto_backup, "_deep_hash", delete_backup)
    result = auto_backup.deep_check(tmp_path, name, lambda _: None)
    assert result.status == "good" and not result.damaged and not result.pass_complete
    assert not (folder / auto_backup.DEEP_CHECK_PROGRESS_NAME).exists()


def test_30_deep_check_object_vanishing_after_read_is_damage(tmp_path, monkeypatch):
    name, _ = backup(tmp_path)
    target = _object_paths(tmp_path, name)[0]
    original = auto_backup._deep_hash
    def vanish(path, cancel):
        result = original(path, cancel)
        if os.path.normcase(str(path)) == os.path.normcase(str(target)):
            os.remove(path)
        return result
    monkeypatch.setattr(auto_backup, "_deep_hash", vanish)
    result = auto_backup.deep_check(tmp_path, name, lambda _: None)
    assert result.status == "damaged"
    assert "files/" + target.name in result.damaged


def test_31_deep_check_unexpected_error_does_not_raise(tmp_path, monkeypatch):
    name, _ = backup(tmp_path)
    monkeypatch.setattr(auto_backup, "_online_only", lambda _: (_ for _ in ()).throw(RuntimeError("boom")))
    messages = []
    result = auto_backup.deep_check(tmp_path, name, messages.append)
    assert result.status == "good" and not result.pass_complete
    assert any("deep check stopped" in message for message in messages)


def test_32_deep_check_progress_save_failure_is_not_unreachable(tmp_path, monkeypatch):
    name, _ = backup(tmp_path)
    monkeypatch.setattr(auto_backup, "_save_deep_progress", lambda *_: (_ for _ in ()).throw(PermissionError()))
    messages = []
    result = auto_backup.deep_check(tmp_path, name, messages.append)
    assert result.status == "good" and not result.unreachable
    assert any("progress could not be saved" in message for message in messages)


def test_33_newest_backup_name_skips_unreadable_list_with_bad_stamp(tmp_path):
    folder = tmp_path / "backups"
    folder.mkdir()
    good, bad = "SFL_Auto_20260101-000000-aaaa.db", "SFL_Auto_20261399-000000-bbbb.db"
    _write_list(folder, good, "2026-01-01T00:00:00+00:00")
    (folder / auto_backup._list_name(bad)).write_text("not json", encoding="utf-8")
    assert auto_backup.newest_backup_name(tmp_path, lambda _: None) == good
