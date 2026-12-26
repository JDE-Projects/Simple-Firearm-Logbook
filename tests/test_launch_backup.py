"""Tests for checked, launch-time SQLite backups."""
import sqlite3

import pytest

from sfl import config, db, startup
from sfl.services import auto_backup, launch_backup


class FakeApi:
    def __init__(self):
        self.messages = []

    def _log(self, message):
        self.messages.append(message)


def _prepared(path):
    """A logbook holding one firearm, so launch takes a backup of it."""
    conn = db.open_db(str(path))
    conn.execute(
        "INSERT OR IGNORE INTO firearms (log_number, make, model, created_at, updated_at) "
        "VALUES ('0001', 'Make', 'Model', 'now', 'now')"
    )
    conn.execute("UPDATE counters SET next_log_number=2 WHERE id=1")
    conn.commit()
    conn.close()


def _backup_names(path):
    folder = path.parent / config.BACKUPS_DIRNAME
    return sorted(item.name for item in folder.glob("*.db")) if folder.exists() else []


def _commit_first_backup(path):
    conn = sqlite3.connect(path)
    try:
        assert auto_backup.create_backup(conn, str(path.parent), config.SCHEMA_VERSION, lambda _: None).ok
    finally:
        conn.close()


def test_check_backup_accepts_good_database(tmp_path):
    path = tmp_path / "good.db"
    _prepared(path)

    checked = launch_backup.check_backup(str(path), config.SCHEMA_VERSION)

    assert checked.ok is True
    assert checked.newer is False


def test_check_backup_rejects_damaged_database(tmp_path):
    path = tmp_path / "damaged.db"
    path.write_bytes(b"not SQLite")

    checked = launch_backup.check_backup(str(path), config.SCHEMA_VERSION)

    assert checked.ok is False


def test_check_backup_rejects_missing_table(tmp_path):
    path = tmp_path / "incomplete.db"
    sqlite3.connect(path).close()

    checked = launch_backup.check_backup(str(path), config.SCHEMA_VERSION)

    assert checked.ok is False
    assert "missing table" in checked.detail


def test_check_backup_accepts_v132_layout(tmp_path, v132_layout):
    path, _ = v132_layout(tmp_path)

    assert launch_backup.check_backup(str(path), config.SCHEMA_VERSION).ok


@pytest.mark.parametrize("missing", ["firearms", "photos", "counters"])
def test_check_backup_names_each_required_missing_table(tmp_path, v132_layout, missing):
    path, _ = v132_layout(tmp_path)
    conn = sqlite3.connect(path)
    conn.execute(f"DROP TABLE {missing}")
    conn.commit()
    conn.close()

    checked = launch_backup.check_backup(str(path), config.SCHEMA_VERSION)

    assert not checked.ok
    assert checked.detail == f"missing table {missing}"


def test_check_backup_rejects_broken_record_link(tmp_path):
    path = tmp_path / "broken-link.db"
    _prepared(path)
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA foreign_keys = OFF")
    conn.execute("INSERT INTO photos (firearm_id, filename, seq, is_primary) VALUES (99, 'x.jpg', 1, 0)")
    conn.commit()
    conn.close()

    checked = launch_backup.check_backup(str(path), config.SCHEMA_VERSION)

    assert checked.ok is False
    assert "foreign key" in checked.detail


def test_check_backup_accepts_newer_database_on_integrity_alone(tmp_path):
    path = tmp_path / "newer.db"
    sqlite3.connect(path).execute(f"PRAGMA user_version = {config.SCHEMA_VERSION + 1}").close()

    checked = launch_backup.check_backup(str(path), config.SCHEMA_VERSION)

    assert checked.ok is True
    assert checked.newer is True


def test_normal_launch_defers_first_checked_backup(tmp_path):
    path = tmp_path / config.DB_FILENAME
    _prepared(path)

    result = startup.prepare_database(FakeApi(), str(path), config.SCHEMA_VERSION)

    assert result.outcome == "ready"
    result.conn.close()
    assert result.first_backup_pending is True
    assert _backup_names(path) == []


def test_six_launches_without_the_deferred_worker_keep_no_automatic_backup(tmp_path):
    path = tmp_path / config.DB_FILENAME
    _prepared(path)
    for _ in range(6):
        result = startup.prepare_database(FakeApi(), str(path), config.SCHEMA_VERSION)
        result.conn.close()
    assert _backup_names(path) == []


def test_rejected_backup_never_prunes_existing_set(tmp_path, monkeypatch):
    path = tmp_path / config.DB_FILENAME
    _prepared(path)
    folder = tmp_path / config.BACKUPS_DIRNAME
    folder.mkdir()
    existing = folder / "simple_firearm_logbook-20260101-000000-000000.db"
    existing.write_bytes(b"existing")
    calls = []
    monkeypatch.setattr(launch_backup, "check_backup", lambda *_: launch_backup.BackupCheck(False, False, "rejected"))
    monkeypatch.setattr(launch_backup, "_prune", lambda folder: calls.append(folder))
    conn = sqlite3.connect(path)

    result = launch_backup.create_launch_backup(conn, str(path), config.SCHEMA_VERSION)

    conn.close()
    assert result.ok is False
    assert calls == []
    assert existing.read_bytes() == b"existing"


def test_cleanup_and_prune_never_touch_unmatched_files(tmp_path):
    folder = tmp_path / config.BACKUPS_DIRNAME
    folder.mkdir()
    untouched = folder / "keep-me.db"
    untouched.write_bytes(b"do not touch")
    unmatched_temp = folder / "keep-me.db.tmp"
    unmatched_temp.write_bytes(b"do not touch")
    stale = folder / "simple_firearm_logbook-20260101-000000-000000.db.tmp"
    stale.write_bytes(b"temporary")

    launch_backup._remove_stale_temps(str(folder))
    launch_backup._prune(str(folder))

    assert untouched.read_bytes() == b"do not touch"
    assert unmatched_temp.read_bytes() == b"do not touch"
    assert not stale.exists()


def test_stale_temp_held_open_does_not_fail_the_backup(tmp_path):
    path = tmp_path / config.DB_FILENAME
    _prepared(path)
    folder = tmp_path / config.BACKUPS_DIRNAME
    folder.mkdir()
    stale = folder / "simple_firearm_logbook-20260101-000000-000000.db.tmp"
    stale.write_bytes(b"temporary")
    conn = sqlite3.connect(path)

    with open(stale, "rb"):  # an open handle blocks deletion on Windows
        backup = launch_backup.create_launch_backup(conn, str(path), config.SCHEMA_VERSION)

    conn.close()
    assert backup.ok
    assert len(_backup_names(path)) == 1


def test_backup_timeout_aborts_and_leaves_no_final_file(tmp_path, monkeypatch):
    path = tmp_path / config.DB_FILENAME
    _prepared(path)
    conn = sqlite3.connect(path)
    monkeypatch.setattr(launch_backup, "BACKUP_TIME_LIMIT_S", 0)

    result = launch_backup.create_launch_backup(conn, str(path), config.SCHEMA_VERSION)

    conn.close()
    assert result.ok is False
    folder = tmp_path / config.BACKUPS_DIRNAME
    assert not list(folder.glob("*.db"))
    assert not list(folder.glob("*.tmp"))


def test_five_good_backups_survive_a_later_damaged_launch(tmp_path):
    path = tmp_path / config.DB_FILENAME
    _prepared(path)
    _commit_first_backup(path)
    before = _backup_names(path)
    path.write_bytes(b"not SQLite")

    result = startup.prepare_database(FakeApi(), str(path), config.SCHEMA_VERSION)

    assert result.outcome == "ready"
    result.conn.close()
    assert _backup_names(path) == before


def test_failed_backup_before_upgrade_blocks_without_changing_database(tmp_path, monkeypatch):
    path = tmp_path / config.DB_FILENAME
    _prepared(path)
    conn = sqlite3.connect(path)
    conn.execute("ALTER TABLE firearms DROP COLUMN nfa_stamp_date")
    conn.commit()
    conn.close()
    before = path.read_bytes()
    monkeypatch.setattr(
        auto_backup, "create_backup", lambda *args, **kwargs: auto_backup.BackupResult(False, "failed", "full")
    )

    result = startup.prepare_database(FakeApi(), str(path), config.SCHEMA_VERSION)

    assert result.outcome == "upgrade_blocked"
    assert result.conn is None
    assert path.read_bytes() == before


def test_unrepairable_copy_blocks_upgrade(tmp_path, monkeypatch):
    path = tmp_path / config.DB_FILENAME
    _prepared(path)
    photo = tmp_path / "photos" / "one.jpg"
    photo.parent.mkdir()
    photo.write_bytes(b"photo-one")
    conn = sqlite3.connect(path)
    firearm_id = conn.execute("SELECT id FROM firearms").fetchone()[0]
    conn.execute("INSERT INTO photos (firearm_id, filename, seq, is_primary) VALUES (?, 'photos/one.jpg', 1, 1)", (firearm_id,))
    conn.commit()
    conn.close()
    _commit_first_backup(path)
    folder = tmp_path / config.BACKUPS_DIRNAME
    payload = auto_backup._read_list(str(next(folder.glob("SFL_Auto_*.json"))))
    object_path = folder / payload["files"][0]["object"]
    object_path.write_bytes(b"wrong")  # Wrong size, so the upgrade backup's size check sees it.
    conn = sqlite3.connect(path)
    conn.execute("ALTER TABLE firearms DROP COLUMN nfa_stamp_date")
    conn.commit()
    conn.close()
    before = path.read_bytes()
    monkeypatch.setattr(auto_backup, "_copy_object", lambda *_: (_ for _ in ()).throw(OSError("blocked")))

    result = startup.prepare_database(FakeApi(), str(path), config.SCHEMA_VERSION)

    assert result.outcome == "upgrade_blocked"
    assert result.conn is None
    assert path.read_bytes() == before


def test_failed_ordinary_backup_warns_but_opens(tmp_path, monkeypatch):
    path = tmp_path / config.DB_FILENAME
    _prepared(path)
    _commit_first_backup(path)
    conn = sqlite3.connect(path)
    conn.execute("UPDATE firearms SET make='changed'")
    conn.commit()
    conn.close()
    monkeypatch.setattr(
        auto_backup, "create_backup", lambda *args, **kwargs: auto_backup.BackupResult(False, "failed", "full")
    )

    result = startup.prepare_database(FakeApi(), str(path), config.SCHEMA_VERSION)

    assert result.outcome == "ready"
    assert result.notices == (f"Today's backup of your logbook couldn't be saved to {tmp_path / config.BACKUPS_DIRNAME}. Your logbook opened normally.",)
    result.conn.close()


def test_prune_failure_warns_but_opens(tmp_path, monkeypatch):
    path = tmp_path / config.DB_FILENAME
    _prepared(path)
    _commit_first_backup(path)
    conn = sqlite3.connect(path)
    conn.execute("UPDATE firearms SET make='changed'")
    conn.commit()
    conn.close()
    monkeypatch.setattr(
        auto_backup,
        "create_backup",
        lambda *args, **kwargs: auto_backup.BackupResult(True, "saved", "saved", ("denied",)),
    )

    result = startup.prepare_database(FakeApi(), str(path), config.SCHEMA_VERSION)

    assert result.outcome == "ready"
    assert result.notices == (f"Older backups in {tmp_path / config.BACKUPS_DIRNAME} couldn't be cleaned up.",)
    result.conn.close()


def test_schema_would_change_for_each_trigger_and_not_for_prepared_database(tmp_path):
    path = tmp_path / config.DB_FILENAME
    _prepared(path)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    assert db.schema_would_change(conn, config.SCHEMA_VERSION) is False

    conn.execute("DROP TABLE attachments")
    assert db.schema_would_change(conn, config.SCHEMA_VERSION) is True
    conn.close()

    _prepared(path)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("DELETE FROM counters WHERE id=1")
    assert db.schema_would_change(conn, config.SCHEMA_VERSION) is True
    conn.close()

    _prepared(path)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA user_version = 0")
    assert db.schema_would_change(conn, config.SCHEMA_VERSION) is True
    conn.close()

    _prepared(path)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("ALTER TABLE firearms DROP COLUMN nfa_stamp_date")
    assert db.schema_would_change(conn, config.SCHEMA_VERSION) is True
    conn.close()


def test_backup_saves_when_its_move_is_briefly_blocked(tmp_path, monkeypatch):
    path = tmp_path / config.DB_FILENAME
    _prepared(path)
    original_replace = launch_backup.os.replace
    attempts = []

    def held_once(source, destination):
        attempts.append(source)
        if len(attempts) == 1:
            raise PermissionError(13, "file is held open", None, 5)
        return original_replace(source, destination)

    monkeypatch.setattr(launch_backup.os, "replace", held_once)
    conn = sqlite3.connect(path)
    try:
        result = launch_backup.create_launch_backup(conn, str(path), config.SCHEMA_VERSION)
    finally:
        conn.close()

    assert result.ok is True
    assert len(attempts) == 2
    assert len(_backup_names(path)) == 1
