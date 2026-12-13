import os
import threading

import pytest

from sfl import api as api_module
from sfl import config, db, paths, prefs
from sfl.api import Api
from sfl.services import auto_backup, backup, zip_restore_recovery

QUIET = lambda _: None  # noqa: E731 - a throwaway logger for these tests
OBJECT_NAME = "a" * 64 + ".jpg"


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "_pref_path", lambda: str(tmp_path / "prefs.json"))
    monkeypatch.setattr(paths, "app_dir", lambda: str(tmp_path))
    conn = db.open_db(str(tmp_path / config.DB_FILENAME))
    conn.execute(
        "INSERT INTO firearms (log_number, make, model, created_at, updated_at) VALUES ('1', 'A', 'B', '', '')"
    )
    conn.commit()
    yield conn
    conn.close()


def _save(conn, folder):
    return auto_backup.create_backup(conn, str(folder), config.SCHEMA_VERSION, QUIET, force=True)


def _raise(*_args, **_kwargs):
    raise OSError("stop")


def _owned_names(folder):
    """Every app-owned backup file still on disk, by name."""
    names = []
    for directory in (folder, folder / "files", folder / auto_backup.LIST_TEMP_DIRNAME):
        if directory.is_dir():
            names += [p.name for p in directory.iterdir() if p.is_file()
                      and p.name not in ("manual.zip", "keep.txt")]
    return names


class _Window:
    def __init__(self, result):
        self.result = result
        self.kwargs = None

    def create_file_dialog(self, *args, **kwargs):
        self.kwargs = kwargs
        return self.result


def test_1d_1_failed_backup_records_problem(setup, tmp_path, monkeypatch):
    monkeypatch.setattr(auto_backup.storage.current(), "write_records_backup", _raise)
    assert not _save(setup, tmp_path).ok
    problem = auto_backup.read_problem(QUIET)
    assert problem["message"] == auto_backup.FAILED_BACKUP_MESSAGE
    assert problem["at"]


def test_1d_2_clean_backup_clears_problem(setup, tmp_path):
    auto_backup.record_problem("old", QUIET)
    assert _save(setup, tmp_path).ok
    assert auto_backup.read_problem(QUIET) is None


def test_1d_3_unchanged_keeps_problem(setup, tmp_path):
    assert _save(setup, tmp_path).ok
    auto_backup.record_problem("old", QUIET)
    result = auto_backup.create_backup(setup, str(tmp_path), config.SCHEMA_VERSION, QUIET)
    assert result.status == "skipped_unchanged"
    assert auto_backup.read_problem(QUIET)["message"] == "old"


def test_1d_4_unreadable_list_records_cleanup_problem(setup, tmp_path):
    folder = tmp_path / config.BACKUPS_DIRNAME
    folder.mkdir()
    (folder / "SFL_Auto_20260101-000000-abcd.json").write_text("bad")
    result = _save(setup, tmp_path)
    assert result.warnings
    assert auto_backup.read_problem(QUIET)["message"] == auto_backup.DAMAGED_LIST_CLEANUP_MESSAGE


def test_1d_5_unreadable_recovery_record_is_warning_and_problem(setup, tmp_path):
    (tmp_path / zip_restore_recovery.RECORD_FILENAME).write_text("bad")
    result = _save(setup, tmp_path)
    assert result.ok
    assert any("recovery record" in warning for warning in result.warnings)
    assert auto_backup.read_problem(QUIET)["message"] == auto_backup.CLEANUP_PROBLEM_MESSAGE


def test_1d_6_problem_save_failure_is_logged_and_result_unchanged(setup, tmp_path, monkeypatch):
    monkeypatch.setattr(prefs, "save_prefs", lambda *_: False)
    monkeypatch.setattr(auto_backup.storage.current(), "write_records_backup", _raise)
    logs = []
    result = auto_backup.create_backup(setup, str(tmp_path), config.SCHEMA_VERSION, logs.append, force=True)
    assert not result.ok
    assert result.status == "failed"
    assert any("problem could not be saved" in line for line in logs)


def test_1d_7_manual_backup_remembers_path(setup, tmp_path):
    path = tmp_path / "manual.zip"
    assert backup.create_backup(setup, _Window(str(path)), QUIET)["ok"]
    saved = prefs.load_prefs()
    assert saved["last_manual_backup"]["path"] == str(path)
    assert saved["last_manual_backup"]["created_at"]
    assert saved["last_backup_folder"] == str(tmp_path)


def test_1d_8_cancelled_or_failed_manual_backup_leave_prefs(setup, tmp_path, monkeypatch):
    prefs.save_prefs({"keep": 1})
    assert backup.create_backup(setup, _Window(None), QUIET)["cancelled"]
    monkeypatch.setattr(backup, "_write_backup_zip", lambda *_: {"ok": False})
    assert not backup.create_backup(setup, _Window(str(tmp_path / "x")), QUIET)["ok"]
    assert prefs.load_prefs() == {"keep": 1}


def test_1d_9_manual_dialog_directory(setup, tmp_path, monkeypatch):
    folder = tmp_path / "saved"
    folder.mkdir()
    prefs.save_prefs({"last_backup_folder": str(folder)})
    window = _Window(None)
    backup.create_backup(setup, window, QUIET)
    assert window.kwargs["directory"] == str(folder)

    prefs.save_prefs({"last_backup_folder": str(tmp_path / "gone")})
    monkeypatch.setattr(backup.platform_win, "documents_folder", lambda: "documents")
    window = _Window(None)
    backup.create_backup(setup, window, QUIET)
    assert window.kwargs["directory"] == "documents"


def test_1d_10_manual_prefs_failure_warns_without_path_in_log(setup, tmp_path, monkeypatch):
    monkeypatch.setattr(prefs, "save_prefs", lambda *_: False)
    logs = []
    path = tmp_path / "manual.zip"
    result = backup.create_backup(setup, _Window(str(path)), logs.append)
    assert result["ok"]
    assert result["warning"]
    assert all(str(path) not in line for line in logs)


def test_1d_11_empty_summary(setup, monkeypatch):
    monkeypatch.setattr(api_module.sync_folders, "in_known_sync_folder", lambda _paths: False)
    summary = Api().get_backups_summary()
    assert summary == {
        "manual": None,
        "automatic": {"last_created_at": None, "count": 0, "bytes": 0},
        "problem": None,
        "problems": [],
        "advice": "Save a backup to another drive to keep a safe copy until this is fixed.",
        "in_sync_folder": False,
    }


def test_summary_reports_sync_folder_true(setup, monkeypatch):
    monkeypatch.setattr(api_module.sync_folders, "in_known_sync_folder", lambda _paths: True)

    assert Api().get_backups_summary()["in_sync_folder"] is True


def test_summary_sync_check_checks_app_and_backups(setup, tmp_path, monkeypatch):
    checked = []
    monkeypatch.setattr(api_module.sync_folders, "in_known_sync_folder", lambda folders: checked.extend(folders) or False)

    Api().get_backups_summary()

    assert checked == [os.path.realpath(tmp_path), os.path.realpath(tmp_path / config.BACKUPS_DIRNAME)]


def test_summary_sync_check_error_is_false_and_logged(setup, monkeypatch):
    logged = []
    api = Api()
    monkeypatch.setattr(api_module.sync_folders, "in_known_sync_folder", _raise)
    monkeypatch.setattr(api, "_log", logged.append)

    summary = api.get_backups_summary()

    assert summary.get("ok") is not False
    assert summary["in_sync_folder"] is False
    assert any("Sync folder check failed" in line for line in logged)


@pytest.mark.skipif(os.name != "nt", reason="Windows junctions are required")
def test_summary_follows_backups_junction(setup, tmp_path, monkeypatch):
    import _winapi

    one_drive = tmp_path / "cloud" / "OneDrive"
    target = one_drive / config.BACKUPS_DIRNAME
    target.mkdir(parents=True)
    link = tmp_path / config.BACKUPS_DIRNAME
    try:
        _winapi.CreateJunction(str(target), str(link))
    except OSError as error:
        pytest.skip(f"Could not create test junction: {error}")
    monkeypatch.setenv("OneDrive", str(one_drive))

    assert Api().get_backups_summary()["in_sync_folder"] is True


def test_1d_12_summary_counts_only_owned_files(setup, tmp_path):
    _save(setup, tmp_path)
    _save(setup, tmp_path)
    folder = tmp_path / config.BACKUPS_DIRNAME
    (folder / "simple_firearm_logbook-20260101-000000-000000.db").write_bytes(b"old")
    (folder / "unrelated.txt").write_bytes(b"not counted")
    newest = auto_backup.list_backups(str(tmp_path))[0]["created_at"]

    summary = Api().get_backups_summary()

    owned = sum(p.stat().st_size for p in folder.iterdir() if p.is_file() and p.name != "unrelated.txt")
    owned += sum(p.stat().st_size for p in (folder / "files").iterdir())
    assert summary["automatic"]["count"] == 2
    assert summary["automatic"]["last_created_at"] == newest
    assert summary["automatic"]["bytes"] == owned


def test_1d_13_manual_summary_missing_file(setup, tmp_path):
    prefs.save_prefs({"last_manual_backup": {"path": str(tmp_path / "gone.zip"), "created_at": "now"}})
    assert Api().get_backups_summary()["manual"]["exists"] is False


def test_backup_summary_warning_dismissal_and_delete_clear_check_problems(setup):
    from sfl.services import launch_check

    api = Api()
    launch_check.record_problem("unchecked", QUIET)
    launch_check.record_problem("files_missing", QUIET)
    launch_check.record_problem("repair_failed", QUIET)
    auto_backup.record_problem("backup", QUIET)
    summary = api.get_backups_summary()
    assert [item["kind"] for item in summary["problems"]] == [
        "repair_failed", "files_missing", "unchecked", "backup"
    ]
    assert summary["problem"]["kind"] == "repair_failed"
    assert api.get_backup_warning()["warning"]["advice"] == api.backup_damage_advice()
    assert api.dismiss_backup_warning() == {"ok": True}
    assert api.get_backup_warning() == {"warning": None}
    assert api.delete_all_automatic_backups()["ok"]
    assert launch_check.problems(QUIET) == {"repair_failed": None, "files_missing": None, "unchecked": None}


def test_dismiss_reports_failed_save(setup, monkeypatch):
    from sfl.services import launch_check

    launch_check.record_problem("repair_failed", QUIET)
    monkeypatch.setattr(prefs, "save_prefs", lambda *_args: (_ for _ in ()).throw(OSError("blocked")))

    assert Api().dismiss_backup_warning() == {
        "ok": False,
        "error": "Couldn't hide this warning. It will show again next time the app opens.",
    }
    assert launch_check.read_problem("repair_failed", QUIET)["dismissed"] is False


def test_dismiss_succeeds_and_hides_warning(setup):
    from sfl.services import launch_check

    launch_check.record_problem("repair_failed", QUIET)
    api = Api()

    assert api.dismiss_backup_warning() == {"ok": True}
    assert api.get_backup_warning() == {"warning": None}
    assert [item["kind"] for item in api.get_backups_summary()["problems"]] == ["repair_failed"]


def test_backup_damage_advice_override_appears_in_summary_and_warning(setup):
    from sfl.services import launch_check

    class AdviceApi(Api):
        def backup_damage_advice(self):
            return "Edition-specific advice."

    launch_check.record_problem("repair_failed", QUIET)
    api = AdviceApi()
    assert api.get_backups_summary()["advice"] == "Edition-specific advice."
    assert api.get_backup_warning()["warning"]["advice"] == "Edition-specific advice."


def test_1d_14_api_list_matches_service(setup, tmp_path):
    _save(setup, tmp_path)
    assert Api().list_automatic_backups() == auto_backup.list_backups(str(tmp_path))


def test_1d_15_delete_all_removes_owned_names_only(setup, tmp_path):
    _save(setup, tmp_path)
    folder = tmp_path / config.BACKUPS_DIRNAME
    files = folder / "files"
    list_temporary = folder / auto_backup.LIST_TEMP_DIRNAME
    list_temporary.mkdir(exist_ok=True)
    (folder / "manual.zip").write_bytes(b"x")
    (folder / "keep.txt").write_bytes(b"x")
    (folder / "simple_firearm_logbook-20260101-000000-000000.db").write_bytes(b"x")
    (files / OBJECT_NAME).write_bytes(b"x")
    (list_temporary / "left.tmp").write_bytes(b"x")
    assert _owned_names(folder)

    assert Api().delete_all_automatic_backups()["ok"]

    assert _owned_names(folder) == []
    assert (folder / "manual.zip").exists()
    assert (folder / "keep.txt").exists()
    assert folder.is_dir() and files.is_dir() and list_temporary.is_dir()


def test_1d_16_delete_all_refuses_while_recovery_record_exists(setup, tmp_path):
    _save(setup, tmp_path)
    (tmp_path / zip_restore_recovery.RECORD_FILENAME).write_text("bad")
    before = _owned_names(tmp_path / config.BACKUPS_DIRNAME)

    result = Api().delete_all_automatic_backups()

    assert "restore is still finishing" in result["error"]
    assert _owned_names(tmp_path / config.BACKUPS_DIRNAME) == before


def test_1d_17_api_refuses_staged_restore(setup):
    api = Api()
    api._restore_staging = "stage"
    assert api.delete_all_automatic_backups()["error"] == "Finish or cancel the restore first."


def test_1d_18_failed_stored_file_delete_continues(setup, tmp_path, monkeypatch):
    _save(setup, tmp_path)
    target = tmp_path / config.BACKUPS_DIRNAME / "files" / OBJECT_NAME
    target.write_bytes(b"x")
    original = auto_backup.os.remove

    def remove(path):
        if path == str(target):
            raise OSError("locked")
        original(path)

    monkeypatch.setattr(auto_backup.os, "remove", remove)
    result = Api().delete_all_automatic_backups()

    assert not result["ok"]
    assert result["failed"] == 1
    assert _owned_names(tmp_path / config.BACKUPS_DIRNAME) == [OBJECT_NAME]
    assert auto_backup.read_problem(QUIET)["message"] == auto_backup.DELETE_PROBLEM_MESSAGE


def test_1d_19_failed_records_delete_leaves_no_listed_backup(setup, tmp_path, monkeypatch):
    saved = _save(setup, tmp_path)
    target = tmp_path / config.BACKUPS_DIRNAME / saved.name
    original = auto_backup.os.remove

    def remove(path):
        if path == str(target):
            raise OSError("locked")
        original(path)

    monkeypatch.setattr(auto_backup.os, "remove", remove)
    assert not Api().delete_all_automatic_backups()["ok"]
    assert target.exists()
    assert auto_backup.list_backups(str(tmp_path)) == []


def test_1d_20_delete_waits_for_lock(setup):
    finished = threading.Event()

    def run():
        Api().delete_all_automatic_backups()
        finished.set()

    auto_backup.BACKUP_LOCK.acquire()
    try:
        worker = threading.Thread(target=run)
        worker.start()
        assert not finished.wait(0.2)
    finally:
        auto_backup.BACKUP_LOCK.release()
    worker.join(2)
    assert finished.is_set()


def test_1d_21_take_now_after_delete_saves_a_checked_backup(setup, tmp_path):
    api = Api()
    api.set_conn(setup)
    _save(setup, tmp_path)
    assert api.delete_all_automatic_backups()["ok"]

    assert api.take_automatic_backup_now()["ok"]

    listed = auto_backup.list_backups(str(tmp_path))
    assert len(listed) == 1
    assert auto_backup.check_backup_set(str(tmp_path), listed[0]["name"], config.SCHEMA_VERSION).ok


class _CloseWindow:
    def __init__(self):
        self.scripts = []
        self.destroyed = 0

    def evaluate_js(self, script):
        self.scripts.append(script)

    def destroy(self):
        self.destroyed += 1


class _CloseApi:
    _conn = None

    def __init__(self):
        self.messages = []

    def _log(self, message):
        self.messages.append(message)


class _CloseDescription:
    schema_version = config.SCHEMA_VERSION


class _ImmediateThread:
    def __init__(self, target, **_kwargs):
        self.target = target

    def start(self):
        self.target()


def _close_handler(monkeypatch, tmp_path, window, api, first_backup_state=None):
    from sfl import launcher

    monkeypatch.setattr(launcher.platform_win, "_save_geometry", lambda *args: None)
    monkeypatch.setattr(launcher.threading, "Thread", _ImmediateThread)
    return launcher._make_close_handler(window, api, str(tmp_path), _CloseDescription(), first_backup_state)


def test_1d_22_close_with_no_backup_takes_one_even_when_unchanged(setup, tmp_path, monkeypatch):
    saved = []
    monkeypatch.setattr(auto_backup, "has_changes", lambda *args: False)
    monkeypatch.setattr(auto_backup, "create_backup",
                        lambda *args, **kwargs: saved.append(kwargs) or auto_backup.BackupResult(True, "saved", "saved"))
    window = _CloseWindow()
    assert not auto_backup.has_backup(str(tmp_path), QUIET)

    assert _close_handler(monkeypatch, tmp_path, window, _CloseApi())() is False

    assert saved
    assert window.destroyed == 1


def test_1d_23_close_backup_exception_records_problem_and_closes(setup, tmp_path, monkeypatch):
    monkeypatch.setattr(auto_backup, "create_backup", _raise)
    window, api = _CloseWindow(), _CloseApi()

    assert _close_handler(monkeypatch, tmp_path, window, api)() is False

    assert window.destroyed == 1
    assert any("Close backup failed" in message for message in api.messages)
    assert auto_backup.read_problem(QUIET)["message"] == auto_backup.FAILED_BACKUP_MESSAGE


class _DeferredApi(_CloseApi):
    def __init__(self, conn):
        super().__init__()
        self._conn = conn
        self.notices = []

    def add_launch_notice(self, notice):
        self.notices.append(notice)


def test_1d_25_deferred_first_backup_shows_progress_and_removes_legacy_files(setup, tmp_path):
    from sfl import launcher

    old = tmp_path / config.BACKUPS_DIRNAME / "simple_firearm_logbook-20261201-120000-000000.db"
    old.parent.mkdir()
    db.open_db(str(old)).close()
    window, api = _CloseWindow(), _DeferredApi(setup)
    state = {"running": False, "close_requested": False, "copied": 0, "total": 0}

    launcher._run_first_backup(window, api, str(tmp_path), _CloseDescription(), state)

    assert auto_backup.has_backup(str(tmp_path), QUIET)
    assert not old.exists()
    assert any("Backing up your photos and documents..." in script for script in window.scripts)
    assert window.scripts[-1] == "setBackingUpOverlay(false, null);"
    assert api.notices == []


def test_1d_26_deferred_first_backup_failure_notifies_and_records_once(setup, tmp_path, monkeypatch):
    from sfl import launcher

    records = []
    monkeypatch.setattr(
        auto_backup, "create_backup", lambda *_args, **_kwargs: auto_backup.BackupResult(False, "failed", "no disk")
    )
    monkeypatch.setattr(auto_backup, "record_problem", lambda message, _log: records.append(message))
    monkeypatch.setattr(auto_backup, "read_problem", lambda _log: None)
    window, api = _CloseWindow(), _DeferredApi(setup)

    launcher._run_first_backup(window, api, str(tmp_path), _CloseDescription(), {"running": False})

    assert window.scripts[-1] == "setBackingUpOverlay(false, null);"
    assert len(api.notices) == 1
    assert records == [auto_backup.FAILED_BACKUP_MESSAGE]


def test_1d_27_deferred_progress_is_throttled_and_keeps_final_count():
    from sfl import launcher

    window = _CloseWindow()
    progress = launcher._backup_progress(window, {}, True)
    for copied in range(1, 1001):
        progress(copied, 1000)

    assert len(window.scripts) < 50
    assert "1000 of 1000" in window.scripts[-1]


def test_1d_28_deferred_backup_exception_is_contained(setup, tmp_path, monkeypatch):
    from sfl import launcher

    monkeypatch.setattr(auto_backup, "create_backup", _raise)
    window, api = _CloseWindow(), _DeferredApi(setup)

    launcher._run_first_backup(window, api, str(tmp_path), _CloseDescription(), {"running": False})

    assert any("Launch backup failed" in message for message in api.messages)
    assert window.scripts[-1] == "setBackingUpOverlay(false, null);"
    assert len(api.notices) == 1


def test_1d_35_close_cover_counts_only_the_photo_added_since_the_last_backup(setup, tmp_path, monkeypatch):
    photos = tmp_path / config.PHOTOS_DIRNAME
    photos.mkdir()
    for number in (1, 2, 3):
        (photos / f"1_{number}.jpg").write_bytes(b"\xff\xd8" + bytes([number]) * 100 + b"\xff\xd9")
        setup.execute("INSERT INTO photos (firearm_id, filename, seq, is_primary) VALUES (1, ?, ?, ?)",
                      (f"photos/1_{number}.jpg", number, number == 1))
    setup.commit()
    assert auto_backup.create_backup(setup, str(tmp_path), config.SCHEMA_VERSION, QUIET).ok
    (photos / "1_4.jpg").write_bytes(b"\xff\xd8 added since the last backup \xff\xd9")
    setup.execute("INSERT INTO photos (firearm_id, filename, seq, is_primary) VALUES (1, 'photos/1_4.jpg', 4, 0)")
    setup.commit()
    window, api = _CloseWindow(), _DeferredApi(setup)

    assert _close_handler(monkeypatch, tmp_path, window, api)() is False

    assert window.scripts == ['setBackingUpOverlay(true, "Backing up...");',
                              'setBackingUpOverlay(true, "Backing up... 1 of 1");']
    assert window.destroyed == 1
    assert len(auto_backup.list_backups(str(tmp_path))) == 2


def test_1d_29_close_waits_for_first_backup_then_closes_without_another(setup, tmp_path, monkeypatch):
    window, api = _CloseWindow(), _CloseApi()
    state = {"running": True, "total": 4, "copied": 2}
    monkeypatch.setattr(auto_backup, "has_backup", lambda *_args: True)
    monkeypatch.setattr(auto_backup, "has_changes", lambda *_args: False)
    create = []
    monkeypatch.setattr(auto_backup, "create_backup", lambda *_args, **_kwargs: create.append(True))
    handler = _close_handler(monkeypatch, tmp_path, window, api, state)

    assert handler() is False
    assert "Finishing the backup, then closing... 2 of 4" in window.scripts[-1]
    state["running"] = False
    state["resume_close"]()

    assert create == []
    assert window.destroyed == 1


def test_1d_30_close_after_failed_first_backup_takes_its_own_backup(setup, tmp_path, monkeypatch):
    window, api = _CloseWindow(), _CloseApi()
    state = {"running": True, "total": 0, "copied": 0}
    monkeypatch.setattr(auto_backup, "has_backup", lambda *_args: False)
    create = []

    def fake_create(*_args, **_kwargs):
        create.append(True)
        return auto_backup.BackupResult(True, "saved", "saved")

    monkeypatch.setattr(auto_backup, "create_backup", fake_create)
    handler = _close_handler(monkeypatch, tmp_path, window, api, state)

    assert handler() is False
    assert window.scripts[-1] == 'setBackingUpOverlay(true, "Finishing the backup, then closing...");'
    state["running"] = False
    state["resume_close"]()

    assert create == [True]
    assert window.destroyed == 1


def test_1d_31_second_close_click_while_waiting_adds_nothing(setup, tmp_path, monkeypatch):
    window, api = _CloseWindow(), _CloseApi()
    state = {"running": True, "total": 0, "copied": 0}
    handler = _close_handler(monkeypatch, tmp_path, window, api, state)

    assert handler() is False
    assert handler() is False

    assert len(window.scripts) == 1
    assert window.destroyed == 0


def test_1d_32_close_requested_as_first_backup_ends_keeps_cover_and_closes(setup, tmp_path, monkeypatch):
    from sfl import launcher

    monkeypatch.setattr(auto_backup, "create_backup",
                        lambda *_args, **_kwargs: auto_backup.BackupResult(True, "skipped_unchanged", "unchanged"))
    window, api = _CloseWindow(), _DeferredApi(setup)
    resumed = []
    state = {"running": True, "close_requested": True, "copied": 0, "total": 0,
             "resume_close": lambda: resumed.append(True)}

    launcher._run_first_backup(window, api, str(tmp_path), _CloseDescription(), state)

    assert resumed == [True]
    assert state["running"] is False
    assert "setBackingUpOverlay(false, null);" not in window.scripts


class _RecordingThread:
    started = []

    def __init__(self, target=None, args=(), **_kwargs):
        self.target, self.args = target, args

    def start(self):
        _RecordingThread.started.append(self.args[-1].get("running"))


class _LoadedApi:
    def __init__(self):
        self.flushed = 0

    def flush_debug_warnings(self):
        self.flushed += 1


def test_1d_33_result_without_pending_field_starts_no_first_backup(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from sfl import launcher

    _RecordingThread.started = []
    monkeypatch.setattr(launcher.threading, "Thread", _RecordingThread)
    api = _LoadedApi()
    prepared = SimpleNamespace(outcome="ready", conn=None, notices=())

    launcher._make_page_loaded_handler(_CloseWindow(), api, str(tmp_path), _CloseDescription(), prepared, {})()

    assert api.flushed == 1
    assert _RecordingThread.started == [True]


def test_1d_34_pending_first_backup_starts_once_marked_running(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from sfl import launcher

    _RecordingThread.started = []
    monkeypatch.setattr(launcher.threading, "Thread", _RecordingThread)
    api = _LoadedApi()
    state = {"running": False}
    handler = launcher._make_page_loaded_handler(
        _CloseWindow(), api, str(tmp_path), _CloseDescription(), SimpleNamespace(first_backup_pending=True), state
    )

    handler()
    handler()

    assert api.flushed == 2
    assert _RecordingThread.started == [True]


def test_1d_24_delete_all_scan_failure_is_reported(setup, tmp_path, monkeypatch):
    _save(setup, tmp_path)
    real_listdir = os.listdir
    folder = str(tmp_path / config.BACKUPS_DIRNAME)

    def listdir(path):
        if path == folder:
            raise OSError("no access")
        return real_listdir(path)

    monkeypatch.setattr(auto_backup.os, "listdir", listdir)
    result = Api().delete_all_automatic_backups()

    assert not result["ok"]
    assert result["error"] == auto_backup.DELETE_ERROR
    assert auto_backup.read_problem(QUIET)["message"] == auto_backup.DELETE_PROBLEM_MESSAGE
