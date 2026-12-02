"""Wiring coverage for automatic backups at launch, close, and API saves."""
import json
import sqlite3
import threading

from sfl import config, db, launcher, startup
from sfl.api import Api
from sfl.services import auto_backup, launch_restore


class FakeApi:
    def __init__(self):
        self.messages = []
        self._conn = None

    def _log(self, message):
        self.messages.append(message)


def _records(path, marker="original"):
    conn = db.open_db(str(path), config.SCHEMA_VERSION)
    conn.execute(
        "INSERT INTO firearms (log_number, make, model, created_at, updated_at) "
        "VALUES ('00001', ?, 'Model', 'now', 'now')", (marker,)
    )
    conn.execute("UPDATE counters SET next_log_number=2 WHERE id=1")
    conn.commit()
    return conn


def _prepared(path):
    conn = _records(path)
    conn.close()


def _automatic_names(folder):
    return [item["name"] for item in auto_backup.list_backups(str(folder))]


def _commit_first_backup(path):
    conn = sqlite3.connect(path)
    try:
        assert auto_backup.create_backup(conn, str(path.parent), config.SCHEMA_VERSION, lambda _: None).ok
    finally:
        conn.close()


def test_1_first_launch_defers_without_notice(tmp_path):
    path = tmp_path / config.DB_FILENAME
    _prepared(path)
    result = startup.prepare_database(FakeApi(), str(path), config.SCHEMA_VERSION)

    assert result.outcome == "ready" and result.notices == () and result.first_backup_pending
    assert not _automatic_names(tmp_path)
    result.conn.close()


def test_2_launch_change_saves_new_automatic_backup(tmp_path):
    path = tmp_path / config.DB_FILENAME
    _prepared(path)
    _commit_first_backup(path)
    conn = sqlite3.connect(path)
    conn.execute("UPDATE firearms SET make='changed'")
    conn.commit()
    conn.close()

    result = startup.prepare_database(FakeApi(), str(path), config.SCHEMA_VERSION)

    assert result.outcome == "ready" and len(_automatic_names(tmp_path)) == 2
    result.conn.close()


def test_3_launch_schema_change_forces_before_upgrade_backup(tmp_path):
    path = tmp_path / config.DB_FILENAME
    _prepared(path)
    _commit_first_backup(path)

    result = startup.prepare_database(FakeApi(), str(path), config.SCHEMA_VERSION, would_change=lambda _: True)

    lists = list((tmp_path / config.BACKUPS_DIRNAME).glob("SFL_Auto_*.json"))
    assert result.outcome == "ready" and len(lists) == 2
    assert any(json.loads(item.read_text(encoding="utf-8"))["kind"] == "before_upgrade" for item in lists)
    result.conn.close()


def test_4_launch_schema_change_failure_blocks_upgrade(tmp_path, monkeypatch):
    path = tmp_path / config.DB_FILENAME
    _prepared(path)
    _commit_first_backup(path)
    monkeypatch.setattr(auto_backup, "create_backup", lambda *args, **kwargs: auto_backup.BackupResult(False, "failed", "full"))

    result = startup.prepare_database(FakeApi(), str(path), config.SCHEMA_VERSION, would_change=lambda _: True)

    assert result.outcome == "upgrade_blocked"


def test_5_launch_ordinary_failure_opens_with_notice(tmp_path, monkeypatch):
    path = tmp_path / config.DB_FILENAME
    _prepared(path)
    _commit_first_backup(path)
    monkeypatch.setattr(auto_backup, "create_backup", lambda *args, **kwargs: auto_backup.BackupResult(False, "failed", "full"))

    conn = sqlite3.connect(path)
    conn.execute("UPDATE firearms SET make='cleanup'")
    conn.commit()
    conn.close()
    result = startup.prepare_database(FakeApi(), str(path), config.SCHEMA_VERSION)

    assert result.outcome == "ready" and "couldn't be saved" in result.notices[0]
    result.conn.close()


def test_6_launch_cleans_legacy_backups_only_after_check(tmp_path, monkeypatch):
    path = tmp_path / config.DB_FILENAME
    _prepared(path)
    _commit_first_backup(path)
    folder = tmp_path / config.BACKUPS_DIRNAME
    legacy = folder / "simple_firearm_logbook-20260101-000000-000000.db"
    temporary = legacy.with_suffix(".db.tmp")
    legacy.write_bytes(b"old")
    temporary.write_bytes(b"old")

    conn = sqlite3.connect(path)
    conn.execute("UPDATE firearms SET make='cleanup'")
    conn.commit()
    conn.close()
    result = startup.prepare_database(FakeApi(), str(path), config.SCHEMA_VERSION)
    result.conn.close()
    assert not legacy.exists() and not temporary.exists()

    legacy.write_bytes(b"old")
    temporary.write_bytes(b"old")
    monkeypatch.setattr(auto_backup, "check_backup_set", lambda *args: auto_backup.BackupResult(False, "failed", "bad"))
    conn = sqlite3.connect(path)
    conn.execute("UPDATE firearms SET make='changed'")
    conn.commit()
    conn.close()
    result = startup.prepare_database(FakeApi(), str(path), config.SCHEMA_VERSION)
    result.conn.close()
    assert legacy.exists() and temporary.exists()


def _damaged_after_automatic_backups(tmp_path):
    path = tmp_path / config.DB_FILENAME
    conn = _records(path, "older")
    assert auto_backup.create_backup(conn, str(tmp_path), config.SCHEMA_VERSION, lambda _: None).ok
    first_name = _automatic_names(tmp_path)[0]
    conn.execute("UPDATE firearms SET make='newer'")
    conn.commit()
    assert auto_backup.create_backup(conn, str(tmp_path), config.SCHEMA_VERSION, lambda _: None).ok
    first_list = tmp_path / config.BACKUPS_DIRNAME / first_name.replace(".db", ".json")
    payload = json.loads(first_list.read_text(encoding="utf-8"))
    payload["created_at"] = "2026-01-01T00:00:00+00:00"
    first_list.write_text(json.dumps(payload), encoding="utf-8")
    conn.close()
    path.write_bytes(b"not sqlite")
    return path


def test_7_repair_uses_newest_checked_automatic_backup(tmp_path):
    path = _damaged_after_automatic_backups(tmp_path)
    api = FakeApi()

    result = startup.prepare_database(api, str(path), config.SCHEMA_VERSION)

    assert result.outcome == "ready" and result.conn.execute("SELECT make FROM firearms").fetchone()[0] == "newer"
    assert any("selected automatic backup" in message for message in api.messages)
    result.conn.close()


def test_8_repair_skips_failed_automatic_backup(tmp_path, monkeypatch):
    path = _damaged_after_automatic_backups(tmp_path)
    newest = _automatic_names(tmp_path)[0]
    original = auto_backup.check_backup_set
    monkeypatch.setattr(auto_backup, "check_backup_set", lambda folder, name, version: auto_backup.BackupResult(False, "failed", "bad") if name == newest else original(folder, name, version))

    result = startup.prepare_database(FakeApi(), str(path), config.SCHEMA_VERSION)

    assert result.outcome == "ready" and result.conn.execute("SELECT make FROM firearms").fetchone()[0] == "older"
    result.conn.close()


def test_9_repair_falls_back_to_legacy_launch_backup(tmp_path):
    path = tmp_path / config.DB_FILENAME
    _prepared(path)
    folder = tmp_path / config.BACKUPS_DIRNAME
    folder.mkdir()
    legacy = folder / "simple_firearm_logbook-20260101-000000-000000.db"
    backup = _records(legacy, "legacy")
    backup.close()
    path.write_bytes(b"not sqlite")

    result = startup.prepare_database(FakeApi(), str(path), config.SCHEMA_VERSION)

    assert result.outcome == "ready" and result.conn.execute("SELECT make FROM firearms").fetchone()[0] == "legacy"
    result.conn.close()


def test_10_valid_record_accepts_matching_automatic_timestamp():
    name = "SFL_Auto_20261201-123456-abcd.db"
    record = {"stage": "prepared", "backup_name": name, "backup_timestamp": "20261201-123456",
              "staged_name": ".sfl_launch_restore_stage-a1b2c3d4.db",
              "kept_name": "simple_firearm_logbook.damaged-20261201-123456-a1b2c3d4.db",
              "kept_journal_name": "simple_firearm_logbook.damaged-20261201-123456-a1b2c3d4.db-journal",
              "kept_temporary_name": ".sfl_launch_restore_keep-a1b2c3d4.db.tmp"}
    assert launch_restore._valid_record(record)
    assert not launch_restore._valid_record({**record, "backup_timestamp": "20261201-123457"})


def test_11_has_changes_detects_record_change(tmp_path):
    path = tmp_path / config.DB_FILENAME
    conn = _records(path)
    try:
        assert auto_backup.create_backup(conn, str(tmp_path), config.SCHEMA_VERSION, lambda _: None).ok
        assert not auto_backup.has_changes(conn, str(tmp_path), lambda _: None)
        conn.execute("UPDATE firearms SET make='changed'")
        conn.commit()
        assert auto_backup.has_changes(conn, str(tmp_path), lambda _: None)
    finally:
        conn.close()


def test_12_has_changes_is_false_without_committed_backup(tmp_path):
    conn = _records(tmp_path / config.DB_FILENAME)
    try:
        assert not auto_backup.has_changes(conn, str(tmp_path), lambda _: None)
    finally:
        conn.close()


class _Window:
    def __init__(self): self.scripts, self.destroyed = [], 0
    def evaluate_js(self, script): self.scripts.append(script)
    def destroy(self): self.destroyed += 1


class _Description:
    schema_version = config.SCHEMA_VERSION


def test_13_close_change_shows_overlay_saves_and_then_allows_close(monkeypatch):
    window, api, saved = _Window(), FakeApi(), []
    monkeypatch.setattr(auto_backup, "has_changes", lambda *args: True)
    monkeypatch.setattr(auto_backup, "create_backup", lambda *args, **kwargs: saved.append(kwargs) or auto_backup.BackupResult(True, "saved", "saved"))
    monkeypatch.setattr(launcher.platform_win, "_save_geometry", lambda *args: None)

    class ImmediateThread:
        def __init__(self, target, **kwargs): self.target = target
        def start(self): self.target()
    monkeypatch.setattr(launcher.threading, "Thread", ImmediateThread)
    closing = launcher._make_close_handler(window, api, "data", _Description())

    assert closing() is False and window.scripts == ['setBackingUpOverlay(true, "Backing up...");'] and window.destroyed == 1
    assert saved and closing() is True


def test_13b_close_handler_never_runs_page_script_on_its_own_thread(monkeypatch):
    """pywebview's evaluate_js waits for the window's thread, which is the one
    running the closing handler, so a call from the handler hangs the close."""
    import threading

    handler_thread = threading.get_ident()
    script_threads, destroyed = [], threading.Event()

    class ThreadWindow:
        def evaluate_js(self, _script): script_threads.append(threading.get_ident())
        def destroy(self): destroyed.set()

    monkeypatch.setattr(auto_backup, "has_changes", lambda *args: True)
    monkeypatch.setattr(auto_backup, "create_backup", lambda *args, **kwargs: auto_backup.BackupResult(True, "saved", "saved"))
    monkeypatch.setattr(launcher.platform_win, "_save_geometry", lambda *args: None)
    closing = launcher._make_close_handler(ThreadWindow(), FakeApi(), "data", _Description())

    assert closing() is False
    assert destroyed.wait(5)
    assert script_threads and handler_thread not in script_threads


def test_14_close_unchanged_allows_close_without_overlay_or_backup(monkeypatch):
    window, api = _Window(), FakeApi()
    monkeypatch.setattr(auto_backup, "has_backup", lambda *args: True)
    monkeypatch.setattr(auto_backup, "has_changes", lambda *args: False)
    monkeypatch.setattr(auto_backup, "create_backup", lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("backup ran")))
    monkeypatch.setattr(launcher.platform_win, "_save_geometry", lambda *args: None)

    assert launcher._make_close_handler(window, api, "data", _Description())() is True
    assert window.scripts == [] and window.destroyed == 0


def test_15_close_failed_backup_still_destroys_and_logs(monkeypatch):
    window, api = _Window(), FakeApi()
    monkeypatch.setattr(auto_backup, "has_changes", lambda *args: True)
    monkeypatch.setattr(auto_backup, "create_backup", lambda *args, **kwargs: auto_backup.BackupResult(False, "failed", "full"))
    monkeypatch.setattr(launcher.platform_win, "_save_geometry", lambda *args: None)

    class ImmediateThread:
        def __init__(self, target, **kwargs): self.target = target
        def start(self): self.target()
    monkeypatch.setattr(launcher.threading, "Thread", ImmediateThread)
    assert launcher._make_close_handler(window, api, "data", _Description())() is False
    assert window.destroyed == 1 and any("Close backup failed" in message for message in api.messages)


def test_16_request_automatic_backup_saves_changed_records(tmp_path, monkeypatch):
    monkeypatch.setattr("sfl.api.paths.app_dir", lambda: str(tmp_path))
    conn = _records(tmp_path / config.DB_FILENAME)
    api = Api()
    api.set_conn(conn)
    try:
        conn.execute("UPDATE firearms SET make='changed'")
        conn.commit()
        assert api.request_automatic_backup()["status"] == "saved"
    finally:
        api.close_conn()


def test_17_update_firearm_waits_for_backup_lock(tmp_path):
    api = Api()
    api.set_conn(_records(tmp_path / config.DB_FILENAME))
    firearm_id = api._conn.execute("SELECT id FROM firearms").fetchone()[0]
    finished = threading.Event()
    try:
        auto_backup.BACKUP_LOCK.acquire()
        worker = threading.Thread(target=lambda: (api.update_firearm(firearm_id, "changed", "Model"), finished.set()))
        worker.start()
        assert not finished.wait(0.2)
        auto_backup.BACKUP_LOCK.release()
        worker.join(5)
        assert finished.is_set()
    finally:
        if auto_backup.BACKUP_LOCK._is_owned():
            auto_backup.BACKUP_LOCK.release()
        api.close_conn()


def test_18_photo_picker_runs_without_backup_lock(tmp_path, monkeypatch):
    api = Api()
    api.set_conn(_records(tmp_path / config.DB_FILENAME))
    acquired = []

    class Picker:
        def create_file_dialog(self, *args, **kwargs):
            def acquire_and_release():
                locked = auto_backup.BACKUP_LOCK.acquire(timeout=1)
                acquired.append(locked)
                if locked:
                    auto_backup.BACKUP_LOCK.release()
            worker = threading.Thread(target=acquire_and_release)
            worker.start()
            worker.join()

    api.set_window(Picker())
    try:
        firearm_id = api._conn.execute("SELECT id FROM firearms").fetchone()[0]
        assert api.add_photos(firearm_id)["cancelled"] and acquired == [True]
    finally:
        api.close_conn()


def test_19_next_backup_cleans_leftover_list_temp_file(tmp_path):
    conn = _records(tmp_path / config.DB_FILENAME)
    try:
        leftover = tmp_path / config.BACKUPS_DIRNAME / auto_backup.LIST_TEMP_DIRNAME / "tmp-leftover"
        leftover.parent.mkdir(parents=True)
        leftover.write_bytes(b"interrupted")
        result = auto_backup.create_backup(conn, str(tmp_path), config.SCHEMA_VERSION, lambda _: None)
        assert result.ok and not leftover.exists()
    finally:
        conn.close()
