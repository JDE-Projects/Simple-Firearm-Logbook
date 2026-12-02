"""Regression coverage for serial access to the shared SQLite connection."""
import threading
import time

import pytest

import simple_firearm_logbook as app
from sfl import config, db, paths
from sfl import launcher
from sfl.services import auto_backup, firearms as firearms_service, restore as restore_service


def _api_with_photos(tmp_path, monkeypatch, count=200):
    monkeypatch.setattr(paths, "app_dir", lambda: str(tmp_path))
    conn = app.open_db(str(tmp_path / "logbook.db"))
    ids = []
    for number in (1, 2):
        cur = conn.execute(
            "INSERT INTO firearms (log_number, make, model, created_at, updated_at) "
            "VALUES (?, ?, ?, '', '')", (f"{number:05d}", "Make", f"Model {number}")
        )
        firearm_id = cur.lastrowid
        ids.append(firearm_id)
        for seq in range(1, count + 1):
            conn.execute(
                "INSERT INTO photos (firearm_id, filename, seq, is_primary) VALUES (?, ?, ?, ?)",
                (firearm_id, f"photos/{number}_{seq}.jpg", seq, seq == 1),
            )
    conn.commit()
    api = app.Api()
    api.set_conn(conn)
    return api, ids


def test_concurrent_list_and_detail_reads_are_correct(tmp_path, monkeypatch):
    api, ids = _api_with_photos(tmp_path, monkeypatch)
    failures = []
    stop = threading.Event()

    def list_reader():
        while not stop.is_set():
            result = api.list_firearms()
            if not result.get("ok") or len(result.get("firearms", ())) != 2:
                failures.append(result)

    def detail_reader():
        while not stop.is_set():
            result = api.get_firearm(ids[0])
            firearm = result.get("firearm", {})
            if not result.get("ok") or firearm.get("id") != ids[0] or len(result.get("photos", ())) != 200:
                failures.append(result)

    threads = [threading.Thread(target=list_reader) for _ in range(3)]
    threads.append(threading.Thread(target=detail_reader))
    for thread in threads:
        thread.start()
    time.sleep(2)
    stop.set()
    for thread in threads:
        thread.join(timeout=5)
        assert not thread.is_alive()
    api.close_conn()
    assert not failures


def _api_with_files(tmp_path, monkeypatch):
    api, firearm_ids = _api_with_photos(tmp_path, monkeypatch, count=1)
    firearm_id = firearm_ids[0]
    photo_filename = f"{config.PHOTOS_DIRNAME}/photo.jpg"
    attachment_filename = f"{config.ATTACHMENTS_DIRNAME}/receipt.pdf"
    (tmp_path / config.PHOTOS_DIRNAME).mkdir(exist_ok=True)
    (tmp_path / config.ATTACHMENTS_DIRNAME).mkdir(exist_ok=True)
    (tmp_path / photo_filename).write_bytes(b"photo")
    (tmp_path / attachment_filename).write_bytes(b"receipt")
    photo_id = api._conn.execute(
        "INSERT INTO photos (firearm_id, filename, seq, is_primary) VALUES (?, ?, 2, 0)",
        (firearm_id, photo_filename),
    ).lastrowid
    attachment_id = api._conn.execute(
        "INSERT INTO attachments (firearm_id, filename, label, seq, size_bytes) "
        "VALUES (?, ?, 'receipt.pdf', 1, 7)",
        (firearm_id, attachment_filename),
    ).lastrowid
    api._conn.commit()
    return api, firearm_id, photo_id, attachment_id


def test_second_call_waits_until_first_consumes_results(tmp_path, monkeypatch):
    api, _ = _api_with_photos(tmp_path, monkeypatch, count=1)
    first_consuming = threading.Event()
    release_first = threading.Event()
    second_consuming = threading.Event()
    failures = []
    original = firearms_service._firearm_row_to_dict
    first_thread = []

    def pause_first_row(row):
        if not first_thread:
            first_thread.append(threading.current_thread())
            first_consuming.set()
            assert release_first.wait(5)
        elif threading.current_thread() is not first_thread[0]:
            second_consuming.set()
        return original(row)

    monkeypatch.setattr(firearms_service, "_firearm_row_to_dict", pause_first_row)

    def read():
        try:
            result = api.list_firearms()
            if not result.get("ok"):
                failures.append(result)
        except Exception as error:  # pragma: no cover - assertion reports the captured error.
            failures.append(error)

    first = threading.Thread(target=read)
    second = threading.Thread(target=read)
    first.start()
    assert first_consuming.wait(5)
    second.start()
    try:
        assert not second_consuming.wait(0.3)
    finally:
        release_first.set()
    first.join(5)
    second.join(5)
    api.close_conn()
    assert not first.is_alive()
    assert not second.is_alive()
    assert not failures
    assert second_consuming.is_set()


def test_read_not_blocked_by_backup_file_copy(tmp_path, monkeypatch):
    api, _, _, _ = _api_with_files(tmp_path, monkeypatch)
    copy_started = threading.Event()
    release_copy = threading.Event()
    backup_result = []
    original = auto_backup._store_new_object

    def block_copy(*args, **kwargs):
        copy_started.set()
        assert release_copy.wait(5)
        return original(*args, **kwargs)

    monkeypatch.setattr(auto_backup, "_store_new_object", block_copy)

    def backup():
        backup_result.append(auto_backup.create_backup(
            api._conn, str(tmp_path), config.SCHEMA_VERSION, lambda _: None, force=True
        ))

    worker = threading.Thread(target=backup)
    worker.start()
    assert copy_started.wait(5)
    started = time.monotonic()
    result = api.list_firearms()
    elapsed = time.monotonic() - started
    release_copy.set()
    worker.join(5)
    api.close_conn()
    assert elapsed < 2
    assert result["ok"], result
    assert not worker.is_alive()
    assert backup_result and backup_result[0].ok


def test_backup_database_steps_use_replacement_lock(tmp_path, monkeypatch):
    api, _, _, _ = _api_with_files(tmp_path, monkeypatch)
    original_lock = db.connection_lock()

    class RecordingLock:
        def __init__(self):
            self._lock = threading.RLock()
            self.acquires = 0

        def acquire(self, *args, **kwargs):
            self.acquires += 1
            return self._lock.acquire(*args, **kwargs)

        def release(self):
            return self._lock.release()

        def __enter__(self):
            self.acquire()
            return self

        def __exit__(self, *_args):
            self.release()

    replacement = RecordingLock()
    db.set_connection_lock(replacement)
    try:
        result = auto_backup.create_backup(
            api._conn, str(tmp_path), config.SCHEMA_VERSION, lambda _: None, force=True
        )
    finally:
        db.set_connection_lock(original_lock)
        api.close_conn()
    assert result.ok, result
    assert replacement.acquires > 0


@pytest.mark.parametrize(
    "action",
    ["export_single_html", "export_full", "save_photo_copy", "save_attachment_copy", "create_backup"],
)
def test_dialog_not_opened_under_connection_lock(tmp_path, monkeypatch, action):
    api, firearm_id, photo_id, attachment_id = _api_with_files(tmp_path, monkeypatch)
    dialog_lock_free = []

    class Window:
        def create_file_dialog(self, *_args, **_kwargs):
            def check_lock():
                lock = db.connection_lock()
                acquired = lock.acquire(blocking=False)
                dialog_lock_free.append(acquired)
                if acquired:
                    lock.release()

            checker = threading.Thread(target=check_lock)
            checker.start()
            checker.join(2)
            assert not checker.is_alive()
            return None

    api.set_window(Window())
    try:
        arguments = {
            "export_single_html": (firearm_id,),
            "export_full": (),
            "save_photo_copy": (photo_id,),
            "save_attachment_copy": (attachment_id,),
            "create_backup": (),
        }
        result = getattr(api, action)(*arguments[action])
    finally:
        api.close_conn()
    assert result.get("cancelled"), result
    assert dialog_lock_free == [True]


def test_restore_swap_holds_connection_lock(tmp_path, monkeypatch):
    api, _ = _api_with_photos(tmp_path, monkeypatch, count=1)
    restore_started = threading.Event()
    release_restore = threading.Event()
    list_finished = threading.Event()
    restore_result = []
    list_result = []
    api._restore_staging = str(tmp_path / "staging")
    monkeypatch.setattr(auto_backup, "create_backup", lambda *args, **kwargs: auto_backup.BackupResult(True, "saved", "ok", name="before"))
    monkeypatch.setattr(auto_backup, "check_backup_set", lambda *args: auto_backup.BackupResult(True, "saved", "ok"))

    def paused_restore(*_args, **_kwargs):
        restore_started.set()
        assert release_restore.wait(5)
        return {"ok": True}

    monkeypatch.setattr(restore_service, "restore_commit", paused_restore)

    def restore():
        restore_result.append(api.restore_commit())

    def read():
        list_result.append(api.list_firearms())
        list_finished.set()

    restore_thread = threading.Thread(target=restore)
    restore_thread.start()
    assert restore_started.wait(5)
    list_thread = threading.Thread(target=read)
    list_thread.start()
    try:
        assert not list_finished.wait(0.3)
    finally:
        release_restore.set()
    restore_thread.join(5)
    list_thread.join(5)
    api.close_conn()
    assert not restore_thread.is_alive()
    assert not list_thread.is_alive()
    assert restore_result == [{"ok": True}]
    assert list_result and list_result[0].get("ok"), list_result


def test_first_backup_worker_reads_conn_under_backup_lock(monkeypatch):
    reads = []

    class Window:
        def evaluate_js(self, *_args):
            return None

    class Api:
        @property
        def _conn(self):
            reads.append(auto_backup.BACKUP_LOCK._is_owned())
            return object()

        @staticmethod
        def _log(_message):
            return None

        @staticmethod
        def add_launch_notice(_message):
            return None

    class Description:
        schema_version = config.SCHEMA_VERSION

    monkeypatch.setattr(
        auto_backup,
        "create_backup",
        lambda *args, **kwargs: auto_backup.BackupResult(False, "failed", "no backup"),
    )
    monkeypatch.setattr(auto_backup, "read_problem", lambda _log: None)
    monkeypatch.setattr(auto_backup, "record_problem", lambda *_args: None)
    launcher._run_first_backup(Window(), Api(), "unused", Description(), {"running": False})
    assert reads
    assert all(reads)
