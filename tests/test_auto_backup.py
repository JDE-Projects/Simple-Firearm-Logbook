"""Tests for the standalone automatic full-backup engine."""
import datetime
import errno
import json
import os
import sqlite3

import pytest

from sfl import config, db, storage
from sfl.services import auto_backup


@pytest.fixture(autouse=True)
def _reset_extensions_and_storage():
    storage.install(None)
    auto_backup.set_extension_data_provider(None)
    yield
    storage.install(None)
    auto_backup.set_extension_data_provider(None)


def _setup(tmp_path):
    conn = db.open_db(str(tmp_path / config.DB_FILENAME))
    conn.execute("INSERT INTO firearms (log_number, make, model, created_at, updated_at) VALUES ('1', 'A', 'B', '', '')")
    firearm_id = conn.execute("SELECT id FROM firearms").fetchone()[0]
    photo = "photos/one.jpg"
    attachment = "attachments/one.pdf"
    (tmp_path / "photos").mkdir()
    (tmp_path / "attachments").mkdir()
    (tmp_path / photo).write_bytes(b"photo-one")
    (tmp_path / attachment).write_bytes(b"attachment-one")
    conn.execute("INSERT INTO photos (firearm_id, filename, seq, is_primary) VALUES (?, ?, 1, 1)", (firearm_id, photo))
    conn.execute("INSERT INTO attachments (firearm_id, filename, label, seq, size_bytes) VALUES (?, ?, 'a', 1, 14)", (firearm_id, attachment))
    conn.commit()
    return conn, photo, attachment


def _lists(folder):
    return sorted(folder.glob("SFL_Auto_*.json"))


def _payload(path):
    return json.loads(path.read_text(encoding="utf-8"))


def _save(conn, tmp_path, **kwargs):
    return auto_backup.create_backup(conn, str(tmp_path), config.SCHEMA_VERSION, lambda _: None, **kwargs)


def _photo_object(folder):
    return _payload(_lists(folder)[-1])["files"][0]["object"]


def _name(number):
    return f"SFL_Auto_20260101-0000{number:02d}-a{number:03x}.db"


def _write_list(folder, name, created_at, files=None):
    payload = {"format_version": 1, "created_at": created_at, "kind": "automatic", "app_version": "x",
               "schema_version": 1, "records": {"name": name, "snapshot_sha256": "0" * 64, "file_sha256": "0" * 64}, "files": files or [],
               "details": {"name": name.replace(".db", ".details"), "size": 2}, "key_marker": ""}
    (folder / payload["details"]["name"]).write_bytes(b"{}")
    (folder / name.replace(".db", ".json")).write_text(json.dumps(payload), encoding="utf-8")
    return payload


def test_1_first_backup_copies_every_referenced_file_and_checks(tmp_path):
    conn, _, _ = _setup(tmp_path)
    try:
        result = _save(conn, tmp_path)
        folder = tmp_path / config.BACKUPS_DIRNAME
        assert result.ok and len(list((folder / "files").iterdir())) == 2
        assert auto_backup.check_backup_set(str(tmp_path), _lists(folder)[0].with_suffix(".db").name, config.SCHEMA_VERSION).ok
    finally:
        conn.close()


def test_2_unchanged_skips_and_force_saves(tmp_path):
    conn, _, _ = _setup(tmp_path)
    try:
        assert _save(conn, tmp_path).status == "saved"
        assert _save(conn, tmp_path).status == "skipped_unchanged"
        assert _save(conn, tmp_path, force=True).status == "saved"
    finally:
        conn.close()


def test_3_record_change_does_not_recopy_files(tmp_path):
    conn, _, _ = _setup(tmp_path)
    try:
        _save(conn, tmp_path)
        objects = {item.name: item.stat().st_mtime_ns for item in (tmp_path / "backups" / "files").iterdir()}
        conn.execute("UPDATE firearms SET make='Changed'")
        conn.commit()
        assert _save(conn, tmp_path).ok
        assert {item.name: item.stat().st_mtime_ns for item in (tmp_path / "backups" / "files").iterdir()} == objects
    finally:
        conn.close()


def test_4_replaced_photo_keeps_both_objects_and_old_set(tmp_path):
    conn, photo, _ = _setup(tmp_path)
    try:
        _save(conn, tmp_path)
        old_name = _lists(tmp_path / "backups")[0].with_suffix(".db").name
        (tmp_path / photo).write_bytes(b"replacement-photo")
        assert _save(conn, tmp_path).ok
        assert len(list((tmp_path / "backups" / "files").iterdir())) == 3
        assert auto_backup.check_backup_set(str(tmp_path), old_name, config.SCHEMA_VERSION).ok
    finally:
        conn.close()


def test_5_missing_referenced_file_is_recorded(tmp_path):
    conn, photo, _ = _setup(tmp_path)
    try:
        (tmp_path / photo).unlink()
        assert _save(conn, tmp_path).ok
        details = json.loads((tmp_path / "backups" / _payload(_lists(tmp_path / "backups")[0])["details"]["name"]).read_text())
        assert details["missing"] == [photo]
    finally:
        conn.close()


def test_6_crash_after_files_leaves_no_committed_backup_and_next_run_recovers(tmp_path, monkeypatch):
    conn, _, _ = _setup(tmp_path)
    try:
        monkeypatch.setattr(storage.current(), "write_records_backup", lambda *_: (_ for _ in ()).throw(OSError("stop")))
        assert not _save(conn, tmp_path).ok
        assert not _lists(tmp_path / "backups")
        monkeypatch.setattr(storage, "_installed", None)
        assert _save(conn, tmp_path).ok
    finally:
        conn.close()


def test_7_orphan_records_copy_is_cleared_on_next_run(tmp_path, monkeypatch):
    conn, _, _ = _setup(tmp_path)
    try:
        monkeypatch.setattr(auto_backup, "_write_list", lambda *_: (_ for _ in ()).throw(OSError("stop")))
        assert not _save(conn, tmp_path).ok
        assert list((tmp_path / "backups").glob("SFL_Auto_*.db"))
        monkeypatch.undo()
        assert _save(conn, tmp_path).ok
        assert len(list((tmp_path / "backups").glob("SFL_Auto_*.db"))) == 1
    finally:
        conn.close()


def test_reused_copy_same_size_damage_is_repaired(tmp_path):
    conn, _, _ = _setup(tmp_path)
    try:
        assert _save(conn, tmp_path).ok
        folder = tmp_path / "backups"
        first_object = _photo_object(folder)
        object_path = folder / first_object
        object_path.write_bytes(b"wrong-one")

        assert _save(conn, tmp_path, force=True, recheck=[first_object]).ok

        assert auto_backup._hash_path(object_path) == object_path.name.split(".", 1)[0]
        assert _payload(_lists(folder)[0])["files"][0]["object"] == first_object
    finally:
        conn.close()


def test_changed_listed_file_repairs_damaged_existing_copy(tmp_path):
    conn, photo, _ = _setup(tmp_path)
    try:
        assert _save(conn, tmp_path).ok
        folder = tmp_path / "backups"
        object_path = folder / _photo_object(folder)
        object_path.write_bytes(b"wrong-one")
        stat = (tmp_path / photo).stat()
        os.utime(tmp_path / photo, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000_000))

        assert _save(conn, tmp_path).ok
        assert auto_backup._hash_path(object_path) == object_path.name.split(".", 1)[0]
    finally:
        conn.close()


def test_new_file_matching_damaged_copy_repairs(tmp_path):
    files = tmp_path / "backups" / "files"
    files.mkdir(parents=True)
    source = tmp_path / "photo.jpg"
    source.write_bytes(b"good-photo")
    digest = auto_backup._hash_path(source)
    object_path = files / f"{digest}.jpg"
    object_path.write_bytes(b"bad--photo")

    assert auto_backup._store_new_object(str(source), str(files), ".jpg", source.stat().st_size,
                                         source.stat().st_mtime_ns) == object_path.name
    assert auto_backup._hash_path(object_path) == digest
    assert not list(files.glob("*.tmp"))


def test_live_change_with_same_size_and_time_keeps_old_copy(tmp_path):
    conn, photo, _ = _setup(tmp_path)
    try:
        assert _save(conn, tmp_path).ok
        folder = tmp_path / "backups"
        old_object = _photo_object(folder)
        old_path = folder / old_object
        old_path.write_bytes(b"wrong-one")
        live = tmp_path / photo
        original = live.stat()
        live.write_bytes(b"photo-two")
        os.utime(live, ns=(original.st_atime_ns, original.st_mtime_ns))

        saved = _save(conn, tmp_path, force=True, recheck=[old_object])
        assert saved.ok

        new_payload = _payload(folder / auto_backup._list_name(saved.name))
        new_object = next(item["object"] for item in new_payload["files"] if item["table"] == "photos")
        assert new_object != old_object
        assert old_path.read_bytes() == b"wrong-one"
        assert auto_backup._hash_path(folder / new_object) == new_object.split("/", 1)[1].split(".", 1)[0]
    finally:
        conn.close()


def test_unrepairable_copy_fails_backup_and_skips_pruning(tmp_path, monkeypatch):
    conn, _, _ = _setup(tmp_path)
    try:
        assert _save(conn, tmp_path).ok
        folder = tmp_path / "backups"
        object_path = folder / _photo_object(folder)
        object_path.write_bytes(b"wrong-one")
        calls, logs = [], []
        monkeypatch.setattr(auto_backup, "_copy_object", lambda *_: (_ for _ in ()).throw(OSError("blocked")))
        monkeypatch.setattr(auto_backup, "cleanup", lambda *args: calls.append(args))

        result = auto_backup.create_backup(conn, str(tmp_path), config.SCHEMA_VERSION, logs.append, force=True,
                                           recheck=[f"files/{object_path.name}"])

        assert not result.ok
        assert calls == []
        assert auto_backup.read_problem(logs.append)["message"] == auto_backup.FAILED_BACKUP_MESSAGE
        assert any(f"({object_path.name})" in line for line in logs)
    finally:
        conn.close()


def test_failed_records_check_skips_pruning(tmp_path, monkeypatch):
    conn, _, _ = _setup(tmp_path)
    try:
        calls = []
        monkeypatch.setattr(auto_backup.launch_backup, "check_backup_connection",
                            lambda *args: auto_backup.BackupResult(False, "failed", "bad records"))
        monkeypatch.setattr(auto_backup, "cleanup", lambda *args: calls.append(args))

        assert not _save(conn, tmp_path).ok
        assert calls == []
    finally:
        conn.close()


def test_8_cleanup_keeps_referenced_object_and_deletes_unreferenced_one(tmp_path):
    folder = tmp_path / "backups"
    files = folder / "files"
    files.mkdir(parents=True)
    kept, unused = "a" * 64 + ".jpg", "b" * 64 + ".jpg"
    (files / kept).write_bytes(b"yes")
    (files / unused).write_bytes(b"no")
    name = _name(1)
    _write_list(folder, name, "2026-01-01T00:00:00+00:00", [{"stored_filename": "photos/a.jpg", "object": f"files/{kept}", "size": 3, "mtime_ns": 1}])
    assert auto_backup.cleanup(str(tmp_path), lambda _: None).ok
    assert (files / kept).exists() and not (files / unused).exists()


def _retention_name(created, suffix):
    return f"SFL_Auto_{created.strftime('%Y%m%d-%H%M%S')}-{suffix:04x}.db"


def _write_backup_set(folder, name, created_at):
    _write_list(folder, name, created_at.isoformat())
    (folder / name).write_bytes(b"records")


def test_cleanup_skips_unreadable_list_and_prunes_others(tmp_path):
    folder = tmp_path / "backups"
    folder.mkdir()
    now = datetime.datetime.now().astimezone()
    old = _retention_name(now - datetime.timedelta(days=40), 1)
    _write_backup_set(folder, old, now - datetime.timedelta(days=40))
    for number in range(11):
        created = now - datetime.timedelta(hours=number)
        _write_backup_set(folder, _retention_name(created, number + 2), created)
    unreadable = _retention_name(now - datetime.timedelta(hours=12), 99)
    (folder / auto_backup._list_name(unreadable)).write_text("not json", encoding="utf-8")
    (folder / unreadable).write_bytes(b"records")
    (folder / auto_backup._details_name(unreadable)).write_bytes(b"details")

    result = auto_backup.cleanup(str(tmp_path), lambda _: None)

    assert not (folder / auto_backup._list_name(old)).exists()
    assert not (folder / old).exists()
    assert not (folder / auto_backup._details_name(old)).exists()
    assert (folder / auto_backup._list_name(unreadable)).exists()
    assert result.failure_kind == "damaged_list"


def test_cleanup_keeps_objects_while_unreadable_list_kept(tmp_path):
    folder = tmp_path / "backups"
    files = folder / "files"
    files.mkdir(parents=True)
    object_name = "a" * 64 + ".jpg"
    (files / object_name).write_bytes(b"yes")
    now = datetime.datetime.now().astimezone()
    unreadable = _retention_name(now, 1)
    (folder / auto_backup._list_name(unreadable)).write_text("not json", encoding="utf-8")
    result = auto_backup.cleanup(str(tmp_path), lambda _: None)
    assert result.failure_kind == "damaged_list" and (files / object_name).exists()


def test_cleanup_removes_aged_out_unreadable_backup(tmp_path):
    folder = tmp_path / "backups"
    files = folder / "files"
    files.mkdir(parents=True)
    now = datetime.datetime.now().astimezone()
    unreadable = _retention_name(now - datetime.timedelta(days=40), 1)
    (folder / auto_backup._list_name(unreadable)).write_text("not json", encoding="utf-8")
    (folder / unreadable).write_bytes(b"records")
    (folder / auto_backup._details_name(unreadable)).write_bytes(b"details")
    object_name = "a" * 64 + ".jpg"
    (files / object_name).write_bytes(b"orphan")
    for number in range(11):
        created = now - datetime.timedelta(hours=number)
        _write_backup_set(folder, _retention_name(created, number + 2), created)

    result = auto_backup.cleanup(str(tmp_path), lambda _: None)

    assert result.status == "cleaned" and result.failure_kind == ""
    assert not (folder / auto_backup._list_name(unreadable)).exists()
    assert not (folder / unreadable).exists()
    assert not (folder / auto_backup._details_name(unreadable)).exists()
    assert not (files / object_name).exists()


@pytest.mark.parametrize("unreadable", ["SFL_Auto_20261301-000000-abcd.db", "SFL_Auto_99991231-235959-abcd.db"])
def test_cleanup_keeps_unreadable_backup_with_invalid_name_date(tmp_path, unreadable):
    folder = tmp_path / "backups"
    files = folder / "files"
    files.mkdir(parents=True)
    object_name = "a" * 64 + ".jpg"
    (files / object_name).write_bytes(b"yes")
    (folder / auto_backup._list_name(unreadable)).write_text("not json", encoding="utf-8")

    result = auto_backup.cleanup(str(tmp_path), lambda _: None)

    assert (folder / auto_backup._list_name(unreadable)).exists()
    assert (files / object_name).exists()
    assert result.failure_kind == "damaged_list"


def test_10_tmp_list_does_not_block_cleanup(tmp_path):
    folder = tmp_path / "backups"
    folder.mkdir()
    (folder / "SFL_Auto_20260101-000001-abcd.json.tmp").write_text("not json", encoding="utf-8")
    assert auto_backup.cleanup(str(tmp_path), lambda _: None).status == "cleaned"


def test_11_cleanup_leaves_unmatched_files(tmp_path):
    folder = tmp_path / "backups"
    files = folder / "files"
    files.mkdir(parents=True)
    survivors = [folder / "manual.zip", folder / "simple_firearm_logbook-20260101-000000-000000.db", folder / "unrelated.txt"]
    for path in survivors:
        path.write_bytes(b"keep")
    auto_backup.cleanup(str(tmp_path), lambda _: None)
    assert all(path.exists() for path in survivors)


def test_12_select_kept_keeps_all_last_seven_days():
    """Today and the six days before it keep every backup; the eighth day
    back keeps only its newest."""
    now = datetime.datetime(2026, 2, 1, 12, tzinfo=datetime.timezone.utc)
    pairs = []
    for day in range(8):
        pairs.append((f"early{day}", (now - datetime.timedelta(days=day, hours=2)).isoformat()))
        pairs.append((f"late{day}", (now - datetime.timedelta(days=day, hours=1)).isoformat()))
    kept = auto_backup.select_kept(pairs, now)
    assert {f"early{day}" for day in range(7)} | {f"late{day}" for day in range(7)} <= kept
    assert "late7" in kept and "early7" not in kept


def test_12b_select_kept_drops_day_thirty_once_ten_remain():
    """Days 8 to 30 back are ages 7 to 29; age 30 goes when the floor of 10
    is already met."""
    now = datetime.datetime(2026, 2, 1, 12, tzinfo=datetime.timezone.utc)
    pairs = [(f"d{age}", (now - datetime.timedelta(days=age)).isoformat()) for age in range(31)]
    kept = auto_backup.select_kept(pairs, now)
    assert "d29" in kept and "d30" not in kept


def test_12c_reused_object_missing_from_store_is_copied_again(tmp_path):
    conn, _, _ = _setup(tmp_path)
    try:
        _save(conn, tmp_path)
        for item in (tmp_path / "backups" / "files").iterdir():
            item.unlink()
        conn.execute("UPDATE firearms SET make='Changed'")
        conn.commit()
        assert _save(conn, tmp_path).ok
        newest = _lists(tmp_path / "backups")[-1].with_suffix(".db").name
        assert auto_backup.check_backup_set(str(tmp_path), newest, config.SCHEMA_VERSION).ok
    finally:
        conn.close()


def test_12d_cleanup_waits_for_a_running_backup(tmp_path):
    import threading

    (tmp_path / "backups").mkdir()
    finished = threading.Event()
    auto_backup.BACKUP_LOCK.acquire()
    try:
        worker = threading.Thread(target=lambda: (auto_backup.cleanup(str(tmp_path), lambda _: None), finished.set()))
        worker.start()
        assert not finished.wait(0.3)
    finally:
        auto_backup.BACKUP_LOCK.release()
    worker.join(5)
    assert finished.is_set()


def test_13_select_kept_uses_newest_per_day_days_eight_to_thirty():
    now = datetime.datetime(2026, 2, 1, tzinfo=datetime.timezone.utc)
    pairs = [("old", (now - datetime.timedelta(days=8)).isoformat()), ("new", (now - datetime.timedelta(days=8, hours=-1)).isoformat())]
    pairs += [(f"recent{item}", (now - datetime.timedelta(days=item)).isoformat()) for item in range(8)]
    pairs.append(("recent-late", (now - datetime.timedelta(days=7, hours=-2)).isoformat()))
    assert "old" not in auto_backup.select_kept(pairs, now) and "new" in auto_backup.select_kept(pairs, now)


def test_14_select_kept_keeps_old_backups_to_reach_ten():
    now = datetime.datetime(2026, 2, 1, tzinfo=datetime.timezone.utc)
    pairs = [(str(day), (now - datetime.timedelta(days=40 + day)).isoformat()) for day in range(10)]
    assert auto_backup.select_kept(pairs, now) == {name for name, _ in pairs}


def test_15_select_kept_caps_recent_set_without_cutting_daily_backups():
    now = datetime.datetime(2026, 2, 1, tzinfo=datetime.timezone.utc)
    recent = [(f"r{item}", (now - datetime.timedelta(hours=item)).isoformat()) for item in range(150)]
    daily = [(f"d{day}", (now - datetime.timedelta(days=8 + day)).isoformat()) for day in range(20)]
    kept = auto_backup.select_kept(recent + daily, now)
    assert len(kept) == 100 and {name for name, _ in daily} <= kept and "r149" not in kept


def test_16_select_kept_preserves_protected_name():
    now = datetime.datetime(2026, 2, 1, tzinfo=datetime.timezone.utc)
    assert "old" in auto_backup.select_kept([("old", (now - datetime.timedelta(days=60)).isoformat())], now, ("old",))


def test_17_check_rejects_path_outside_files(tmp_path):
    conn, _, _ = _setup(tmp_path)
    try:
        _save(conn, tmp_path)
        path = _lists(tmp_path / "backups")[0]
        payload = _payload(path)
        payload["files"][0]["object"] = "../x"
        path.write_text(json.dumps(payload), encoding="utf-8")
        assert not auto_backup.check_backup_set(str(tmp_path), path.with_suffix(".db").name, config.SCHEMA_VERSION).ok
    finally:
        conn.close()


def test_18_check_allows_missing_or_wrong_size_object_for_staging_warning(tmp_path):
    conn, _, _ = _setup(tmp_path)
    try:
        _save(conn, tmp_path)
        path = _lists(tmp_path / "backups")[0]
        payload = _payload(path)
        object_path = tmp_path / "backups" / payload["files"][0]["object"]
        object_path.write_bytes(b"wrong size")
        assert auto_backup.check_backup_set(str(tmp_path), path.with_suffix(".db").name, config.SCHEMA_VERSION).ok
        object_path.unlink()
        assert auto_backup.check_backup_set(str(tmp_path), path.with_suffix(".db").name, config.SCHEMA_VERSION).ok
    finally:
        conn.close()


def test_19_extension_data_round_trips_and_provider_failure_fails(tmp_path):
    conn, _, _ = _setup(tmp_path)
    try:
        auto_backup.set_extension_data_provider(lambda: b"extension")
        assert _save(conn, tmp_path).ok
        details = json.loads((tmp_path / "backups" / _payload(_lists(tmp_path / "backups")[0])["details"]["name"]).read_text())
        assert details["extension_data"] == "ZXh0ZW5zaW9u"
        auto_backup.set_extension_data_provider(lambda: (_ for _ in ()).throw(RuntimeError("no")))
        conn.execute("UPDATE firearms SET make='changed'")
        conn.commit()
        assert not _save(conn, tmp_path).ok
    finally:
        conn.close()


def test_20_storage_record_hooks_are_used(tmp_path):
    class Hooks(storage.PlainFileStorage):
        def __init__(self): self.calls = []
        def write_records_backup(self, conn, path):
            self.calls.append("write")
            super().write_records_backup(conn, path)

        def open_records_backup(self, path, key_marker=None):
            self.calls.append("open")
            return super().open_records_backup(path, key_marker)
    conn, _, _ = _setup(tmp_path)
    try:
        hooked = Hooks()
        storage.install(hooked)
        assert _save(conn, tmp_path).ok and hooked.calls == ["write", "open"]
    finally:
        conn.close()


def test_21_names_made_in_same_second_differ(tmp_path, monkeypatch):
    folder = tmp_path / "backups"
    folder.mkdir()
    fixed = datetime.datetime(2026, 1, 1, 12, 0, 0, tzinfo=datetime.timezone.utc)
    monkeypatch.setattr(auto_backup.datetime, "datetime", type("Fixed", (), {"now": staticmethod(lambda *_: fixed)}))
    assert auto_backup._new_name(folder) != auto_backup._new_name(folder)


def test_1c_5_list_entries_record_their_source_table(tmp_path):
    conn, _, _ = _setup(tmp_path)
    try:
        assert _save(conn, tmp_path).ok
        payload = _payload(_lists(tmp_path / "backups")[0])
        assert {entry["table"] for entry in payload["files"]} == {"photos", "attachments"}
        payload["files"][0]["table"] = "other"
        path = _lists(tmp_path / "backups")[0]
        path.write_text(json.dumps(payload), encoding="utf-8")
        assert not auto_backup.check_backup_set(str(tmp_path), path.with_suffix(".db").name, config.SCHEMA_VERSION).ok
    finally:
        conn.close()


def test_1c_6_check_rejects_a_details_name_that_does_not_match_the_backup(tmp_path):
    conn, _, _ = _setup(tmp_path)
    try:
        assert _save(conn, tmp_path).ok
        path = _lists(tmp_path / "backups")[0]
        payload = _payload(path)
        payload["details"]["name"] = "other.details"
        path.write_text(json.dumps(payload), encoding="utf-8")
        assert not auto_backup.check_backup_set(str(tmp_path), path.with_suffix(".db").name, config.SCHEMA_VERSION).ok
    finally:
        conn.close()


def test_1c_7_list_marks_only_a_different_key_marker_as_earlier_password(tmp_path):
    conn, _, _ = _setup(tmp_path)
    try:
        assert _save(conn, tmp_path).ok
        folder = tmp_path / "backups"
        payload = _payload(_lists(folder)[0])
        (folder / payload["details"]["name"]).write_bytes(b"not json")
        assert auto_backup.list_backups(str(tmp_path))[0]["unreadable"] is True
        payload["key_marker"] = "old-password"
        _lists(folder)[0].write_text(json.dumps(payload), encoding="utf-8")
        assert auto_backup.list_backups(str(tmp_path))[0]["earlier_password"] is True
    finally:
        conn.close()


def test_1c_8_cleanup_skips_when_a_restore_record_cannot_be_read(tmp_path):
    folder = tmp_path / "backups"
    files = folder / "files"
    files.mkdir(parents=True)
    object_path = files / ("a" * 64 + ".jpg")
    object_path.write_bytes(b"keep")
    from sfl.services import zip_restore_recovery

    (tmp_path / zip_restore_recovery.RECORD_FILENAME).write_text("not json", encoding="utf-8")
    logged = []
    result = auto_backup.cleanup(str(tmp_path), logged.append)
    assert result.status == "cleanup_skipped"
    assert object_path.exists()
    assert logged


def test_1c_1_list_split_keeps_locked_details_out_of_json(tmp_path):
    conn, _, _ = _setup(tmp_path)
    try:
        auto_backup.set_extension_data_provider(lambda: b"extension")
        saved = _save(conn, tmp_path)
        folder = tmp_path / "backups"
        payload = _payload(folder / auto_backup._list_name(saved.name))
        assert (folder / saved.name).is_file()
        assert (folder / auto_backup._details_name(saved.name)).is_file()
        assert set(payload).isdisjoint({"counts", "missing", "extension_data"})
    finally:
        conn.close()


def test_1c_2_locked_details_show_earlier_password_and_cleanup_prunes(tmp_path, monkeypatch):
    class LockedDetails(storage.PlainFileStorage):
        def backup_key_marker(self):
            return "current"

        def read_backup_details(self, path, key_marker):
            if key_marker != "current":
                raise ValueError("wrong key")
            return super().read_backup_details(path, key_marker)

    conn, _, _ = _setup(tmp_path)
    try:
        storage.install(LockedDetails())
        saved = _save(conn, tmp_path)
        folder = tmp_path / "backups"
        path = folder / auto_backup._list_name(saved.name)
        payload = _payload(path)
        payload["key_marker"] = "old"
        path.write_text(json.dumps(payload), encoding="utf-8")
        assert auto_backup.list_backups(str(tmp_path)) == [{"name": saved.name, "created_at": payload["created_at"], "kind": "automatic", "earlier_password": True}]
        monkeypatch.setattr(auto_backup, "select_kept", lambda *args: set())
        assert auto_backup.cleanup(str(tmp_path), lambda _: None).ok
        assert not path.exists()
    finally:
        conn.close()


def test_1c_3_cleanup_removes_details_and_details_tmp(tmp_path, monkeypatch):
    folder = tmp_path / "backups"
    folder.mkdir()
    name = _name(1)
    _write_list(folder, name, "2020-01-01T00:00:00+00:00")
    (folder / (auto_backup._details_name(name) + ".tmp")).write_bytes(b"leftover")
    monkeypatch.setattr(auto_backup, "select_kept", lambda *args: set())
    assert auto_backup.cleanup(str(tmp_path), lambda _: None).ok
    assert not (folder / auto_backup._details_name(name)).exists()
    assert not (folder / (auto_backup._details_name(name) + ".tmp")).exists()


def test_1c_4_create_backup_preserves_protected_name(tmp_path, monkeypatch):
    conn, _, _ = _setup(tmp_path)
    try:
        folder = tmp_path / "backups"
        folder.mkdir()
        protected = _name(1)
        _write_list(folder, protected, "2020-01-01T00:00:00+00:00")
        for number in range(2, 13):
            _write_list(folder, _name(number), f"2020-01-{number:02d}T00:00:00+00:00")
        monkeypatch.setattr(auto_backup, "_new_name", lambda _: _name(13))
        assert _save(conn, tmp_path, force=True, protected={protected}).ok
        assert (folder / auto_backup._list_name(protected)).exists()
    finally:
        conn.close()


def test_1c_5_backup_result_reports_created_name(tmp_path):
    conn, _, _ = _setup(tmp_path)
    try:
        saved = _save(conn, tmp_path)
        assert saved.name and (tmp_path / "backups" / saved.name).is_file()
    finally:
        conn.close()


def test_backup_without_attachments_saves_photo_and_zero_attachment_count(tmp_path, v132_layout):
    path, photo = v132_layout(tmp_path)
    conn = sqlite3.connect(path)
    try:
        result = _save(conn, tmp_path, kind="automatic", force=True)
        details = json.loads(
            (tmp_path / "backups" / _payload(_lists(tmp_path / "backups")[0])["details"]["name"]).read_text()
        )
        assert result.ok
        assert details["counts"] == {"firearms": 1, "photos": 1, "attachments": 0}
        assert _payload(_lists(tmp_path / "backups")[0])["files"][0]["stored_filename"] == "photos/old.jpg"
        assert photo.read_bytes() == b"v132-photo-bytes"
    finally:
        conn.close()


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (PermissionError(), "storage"),
        (OSError(errno.ENOSPC, "full"), "storage"),
        (OSError(0, "full", None, 112), "storage"),
        (sqlite3.OperationalError("full"), "storage"),
        (sqlite3.OperationalError("readonly"), "storage"),
        (sqlite3.OperationalError("error"), "other"),
        (sqlite3.OperationalError("cantopen"), "other"),
        (ValueError("other"), "other"),
    ],
)
def test_backup_failure_kind_classification(error, expected):
    if isinstance(error, sqlite3.Error):
        error.sqlite_errorcode = {
            "full": sqlite3.SQLITE_FULL,
            "readonly": sqlite3.SQLITE_READONLY | (1 << 8),
            "error": sqlite3.SQLITE_ERROR,
            "cantopen": sqlite3.SQLITE_CANTOPEN,
        }[str(error)]

    kind, _ = auto_backup._backup_failure_info(error)

    assert kind == expected


def test_backup_screen_detail_is_not_logged(tmp_path, monkeypatch):
    conn, _, _ = _setup(tmp_path)
    marker = "PRIVACY_MARKER_7f3a"
    messages = []
    try:
        monkeypatch.setattr(
            auto_backup, "_referenced_files",
            lambda *_args: (_ for _ in ()).throw(sqlite3.OperationalError(marker)),
        )
        result = auto_backup.create_backup(conn, str(tmp_path), config.SCHEMA_VERSION, messages.append)
    finally:
        conn.close()

    assert marker in result.screen_detail
    assert marker not in result.detail
    assert all(marker not in message for message in messages)


# The fast per-file check in _referenced_files: a plain file is accepted with
# one lookup; anything else takes the full folder-escape check.

def _references(conn, tmp_path):
    return auto_backup._referenced_files(conn, str(tmp_path), lambda _: None)


def _count_full_checks(monkeypatch):
    calls = []
    real = auto_backup.paths._safe_resolve_path

    def counting(base, relative):
        calls.append(relative)
        return real(base, relative)

    monkeypatch.setattr(auto_backup.paths, "_safe_resolve_path", counting)
    return calls


def test_fast_check_accepts_plain_files_with_the_same_details(tmp_path, monkeypatch):
    import os

    conn, photo, attachment = _setup(tmp_path)
    calls = _count_full_checks(monkeypatch)

    refs = _references(conn, tmp_path)

    assert calls == []
    by_name = {stored: (full, size, mtime) for _table, stored, full, size, mtime in refs}
    for stored in (photo, attachment):
        full, size, mtime = by_name[stored]
        real = os.stat(tmp_path / stored)
        assert os.path.samefile(full, tmp_path / stored)
        assert (size, mtime) == (real.st_size, real.st_mtime_ns)


def test_fast_check_sends_a_reparse_point_to_the_full_check(tmp_path, monkeypatch):
    import os

    conn, _photo, _attachment = _setup(tmp_path)
    calls = _count_full_checks(monkeypatch)
    real_lstat = os.lstat

    class _Linked:
        def __init__(self, details):
            self.st_mode, self.st_size, self.st_mtime_ns = details.st_mode, details.st_size, details.st_mtime_ns
            self.st_file_attributes = auto_backup._REPARSE_POINT

    monkeypatch.setattr(auto_backup.os, "lstat", lambda path: _Linked(real_lstat(path)))

    _references(conn, tmp_path)

    assert sorted(calls) == ["one.jpg", "one.pdf"]


def test_fast_check_link_pointing_outside_is_missing(tmp_path):
    import os

    conn, photo, _attachment = _setup(tmp_path)
    outside = tmp_path / "outside.jpg"
    outside.write_bytes(b"secret")
    (tmp_path / photo).unlink()
    try:
        os.symlink(outside, tmp_path / photo)
    except OSError:
        pytest.skip("creating file links needs Windows developer mode")

    refs = {stored: full for _table, stored, full, _size, _mtime in _references(conn, tmp_path)}

    assert refs[photo] is None


@pytest.mark.parametrize("stored", [
    "photos/../outside.jpg", "photos/sub/one.jpg", "photos/one.jpg.", "photos/ one.jpg", "photos/one.jpg:extra", "photos/..",
])
def test_fast_check_sends_unusual_names_to_the_full_check(tmp_path, monkeypatch, stored):
    conn, _photo, _attachment = _setup(tmp_path)
    (tmp_path / "outside.jpg").write_bytes(b"secret")
    (tmp_path / "photos" / "sub").mkdir()
    (tmp_path / "photos" / "sub" / "one.jpg").write_bytes(b"nested")
    conn.execute("UPDATE photos SET filename = ?", (stored,))
    conn.commit()
    calls = _count_full_checks(monkeypatch)

    refs = {s: full for _table, s, full, _size, _mtime in _references(conn, tmp_path)}

    assert stored.removeprefix("photos/") in calls
    if stored == "photos/../outside.jpg":
        assert refs[stored] is None


def test_fast_check_missing_plain_file_is_missing(tmp_path):
    conn, photo, _attachment = _setup(tmp_path)
    (tmp_path / photo).unlink()

    refs = {stored: full for _table, stored, full, _size, _mtime in _references(conn, tmp_path)}

    assert refs[photo] is None

def _stored_files(tmp_path):
    return sorted((tmp_path / "backups" / "files").iterdir())


def test_new_files_are_read_once_and_stored_by_fingerprint(tmp_path, monkeypatch):
    import hashlib
    conn, photo, attachment = _setup(tmp_path)
    hashed = []
    original_hash = auto_backup._hash_path
    monkeypatch.setattr(auto_backup, "_hash_path", lambda path: hashed.append(str(path)) or original_hash(path))
    try:
        assert _save(conn, tmp_path).ok
        names = {item.name: item.read_bytes() for item in _stored_files(tmp_path)}
        assert names == {hashlib.sha256(b"photo-one").hexdigest() + ".jpg": b"photo-one",
                         hashlib.sha256(b"attachment-one").hexdigest() + ".pdf": b"attachment-one"}
        live = {str(tmp_path / photo), str(tmp_path / attachment)}
        assert not [path for path in hashed if path in live]
    finally:
        conn.close()


def test_reused_copy_is_not_read_on_save(tmp_path, monkeypatch):
    conn, photo, attachment = _setup(tmp_path)
    try:
        assert _save(conn, tmp_path).ok
        hashed = []
        original_hash = auto_backup._hash_path
        monkeypatch.setattr(auto_backup, "_hash_path", lambda path: hashed.append(str(path)) or original_hash(path))

        assert _save(conn, tmp_path, force=True).ok

        excluded = {str(item) for item in _stored_files(tmp_path)} | {str(tmp_path / photo), str(tmp_path / attachment)}
        assert not excluded & set(hashed)
    finally:
        conn.close()


def test_unflagged_same_size_damage_is_left_for_deep_check(tmp_path):
    conn, _, _ = _setup(tmp_path)
    try:
        assert _save(conn, tmp_path).ok
        folder = tmp_path / "backups"
        object_name = _photo_object(folder)
        object_path = folder / object_name
        object_path.write_bytes(b"wrong-one")

        saved = _save(conn, tmp_path, force=True)

        assert saved.ok
        assert object_path.read_bytes() == b"wrong-one"
        checked = auto_backup.deep_check(str(tmp_path), saved.name, lambda _: None,
                                         time_limit=60, byte_limit=10**9)
        assert object_name in checked.damaged
    finally:
        conn.close()


def test_reused_copy_wrong_size_is_copied_again(tmp_path):
    conn, _, _ = _setup(tmp_path)
    try:
        assert _save(conn, tmp_path).ok
        folder = tmp_path / "backups"
        object_path = folder / _photo_object(folder)
        object_path.write_bytes(b"wrong")
        conn.execute("UPDATE firearms SET make = 'Changed'")
        conn.commit()

        assert _save(conn, tmp_path).ok

        assert object_path.read_bytes() == b"photo-one"
        assert auto_backup._hash_path(object_path) == object_path.name.split(".", 1)[0]
    finally:
        conn.close()


def test_listed_file_with_new_date_is_not_copied_again(tmp_path, monkeypatch):
    import os
    conn, photo, _ = _setup(tmp_path)
    try:
        _save(conn, tmp_path)
        before = {item.name: item.stat().st_mtime_ns for item in _stored_files(tmp_path)}
        os.utime(tmp_path / photo, (1_000_000, 1_000_000))
        copies = []
        monkeypatch.setattr(auto_backup, "_copy_object", lambda *a: copies.append(a))
        monkeypatch.setattr(auto_backup, "_store_new_object", lambda *a: copies.append(a))
        assert _save(conn, tmp_path).status == "saved"
        assert copies == []
        assert {item.name: item.stat().st_mtime_ns for item in _stored_files(tmp_path)} == before
    finally:
        conn.close()


def test_new_files_with_the_same_contents_share_one_stored_file(tmp_path):
    conn, photo, _ = _setup(tmp_path)
    try:
        (tmp_path / "photos" / "two.jpg").write_bytes(b"photo-one")
        firearm_id = conn.execute("SELECT id FROM firearms").fetchone()[0]
        conn.execute("INSERT INTO photos (firearm_id, filename, seq, is_primary) VALUES (?, 'photos/two.jpg', 2, 0)", (firearm_id,))
        conn.commit()
        assert _save(conn, tmp_path).ok
        assert len(_stored_files(tmp_path)) == 2
        assert not [item for item in _stored_files(tmp_path) if item.name.endswith(".tmp")]
        newest = _lists(tmp_path / "backups")[-1].with_suffix(".db").name
        assert auto_backup.check_backup_set(str(tmp_path), newest, config.SCHEMA_VERSION).ok
    finally:
        conn.close()


@pytest.mark.parametrize("change", ["size", "mtime"])
def test_store_new_object_rejects_a_source_that_changed(tmp_path, change):
    source = tmp_path / "one.jpg"
    source.write_bytes(b"photo-one")
    details = source.stat()
    files = tmp_path / "files"
    files.mkdir()
    size = details.st_size + (1 if change == "size" else 0)
    mtime = details.st_mtime_ns + (1 if change == "mtime" else 0)
    with pytest.raises(ValueError, match="changed"):
        auto_backup._store_new_object(str(source), str(files), ".jpg", size, mtime)
    assert list(files.iterdir()) == []


def test_file_changed_during_backup_fails_and_leaves_nothing(tmp_path, monkeypatch):
    conn, photo, _ = _setup(tmp_path)
    original_references = auto_backup._referenced_files

    def references_then_edit(*args):
        found = original_references(*args)
        (tmp_path / photo).write_bytes(b"photo-one-edited-during-backup")
        return found

    monkeypatch.setattr(auto_backup, "_referenced_files", references_then_edit)
    try:
        result = _save(conn, tmp_path)
        assert not result.ok
        assert _lists(tmp_path / "backups") == []
        assert not [item for item in _stored_files(tmp_path) if item.name.endswith(".tmp")]
    finally:
        conn.close()


def test_store_new_object_temporary_name_is_cleared_as_a_leftover():
    import secrets
    assert auto_backup.TMP_FILENAME_RE.fullmatch(secrets.token_hex(32) + ".jpg.tmp")


@pytest.mark.parametrize("undatable", ["SFL_Auto_20261301-000000-abcd.db", "SFL_Auto_99991231-235959-abcd.db"])
def test_newest_backup_name_skips_unreadable_list_with_undatable_name(tmp_path, undatable):
    folder = tmp_path / "backups"
    folder.mkdir()
    (folder / auto_backup._list_name(undatable)).write_text("not json", encoding="utf-8")
    datable = "SFL_Auto_20261201-000000-abcd.db"
    (folder / auto_backup._list_name(datable)).write_text("not json", encoding="utf-8")

    assert auto_backup.newest_backup_name(str(tmp_path), lambda _: None) == datable


def test_backup_saves_when_its_moves_are_briefly_blocked(tmp_path, monkeypatch):
    conn, _, _ = _setup(tmp_path)
    original_replace = os.replace
    original_retry = auto_backup.replace_with_retry
    blocked = []

    def held_once(source, destination):
        attempts = []

        def replace(src, dst):
            attempts.append(src)
            if len(attempts) == 1:
                blocked.append(os.path.basename(dst))
                raise PermissionError(13, "file is held open", None, 5)
            return original_replace(src, dst)

        with monkeypatch.context() as held:
            held.setattr(auto_backup.os, "replace", replace)
            return original_retry(source, destination, sleep=lambda _: None)

    monkeypatch.setattr(auto_backup, "replace_with_retry", held_once)
    try:
        result = _save(conn, tmp_path)
        assert result.ok
        assert auto_backup.check_backup_set(str(tmp_path), result.name, config.SCHEMA_VERSION).ok
        # Photo, document, records copy, and the backup's list.
        assert len(blocked) == 4
        assert {result.name, auto_backup._list_name(result.name)} <= set(blocked)
    finally:
        conn.close()


def test_backup_saves_when_its_details_file_is_briefly_blocked(tmp_path, monkeypatch):
    conn, _, _ = _setup(tmp_path)
    original_replace = os.replace
    attempts = []

    def held_once(source, destination):
        if str(destination).endswith(".details"):
            attempts.append(source)
            if len(attempts) == 1:
                raise PermissionError(13, "file is held open", None, 5)
        return original_replace(source, destination)

    monkeypatch.setattr(os, "replace", held_once)
    try:
        result = _save(conn, tmp_path)
        assert result.ok
        assert len(attempts) == 2
        assert auto_backup.check_backup_set(str(tmp_path), result.name, config.SCHEMA_VERSION).ok
    finally:
        conn.close()


def test_new_file_repairs_damaged_copy_when_the_move_is_briefly_blocked(tmp_path, monkeypatch):
    conn, photo, _ = _setup(tmp_path)
    files = tmp_path / "backups" / "files"
    files.mkdir(parents=True)
    digest = auto_backup._hash_path(tmp_path / photo)
    damaged = files / (digest + os.path.splitext(photo)[1].lower())
    damaged.write_bytes(b"damaged")
    original_replace = os.replace
    attempts = []

    def held_once(source, destination):
        if os.path.basename(destination) == damaged.name:
            attempts.append(source)
            if len(attempts) == 1:
                raise PermissionError(13, "file is held open", None, 5)
        return original_replace(source, destination)

    monkeypatch.setattr(os, "replace", held_once)
    try:
        result = _save(conn, tmp_path)
        assert result.ok
        assert len(attempts) == 2
        assert auto_backup._hash_path(damaged) == digest
        assert auto_backup.check_backup_set(str(tmp_path), result.name, config.SCHEMA_VERSION).ok
        assert not list(files.glob("*.tmp"))
    finally:
        conn.close()
